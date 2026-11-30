"""量化监控：反网格跟单策略。

触发：被监控账号在某合约上的「首笔开仓」成交（同合约同方向已有一轮在跑则忽略后续信号）。
      我方【同方向】开 1 轮：多单跟多单、空单跟空单（与「反向跟单」方向相反）。

一轮的生命周期（与回测引擎 backtest_engine._anti_grid 语义一致，sign：多 +1、空 -1）：
  * 首单价 base = 我方首单的真实成交均价（成交回报未到时退回委托价估计）
  * 加仓：最新价相对 base 每朝有利方向再走 step_ticks 跳加 1 批（累计：base ± step×1, step×2, ...）
  * 止损：最新价朝不利方向到达「持仓均价 - sign × stop_ticks 跳」，全部平仓；加仓后均价移动，止损价随之移动
  * 收盘：未止损则在 11:30、15:00、23:00 全部平仓（CLOSE_TIMES）。每轮开仓时就算好自己的截止时刻，
    之后比较「现在 >= 截止时刻」，不依赖恰好落在某一分钟，错过也会在下个轮询补平
  * 平仓一律用涨跌停模拟的市价单；本轮结束后（止损 / 收盘）不再重开，直到对方下一笔新的首笔开仓
  * 停止跟单只是不再开新轮；已有持仓仍由监控线程继续管理（止损 / 收盘）直至平掉
  * 引擎暂停（账号断连等）期间不加仓，止损和收盘平仓仍会尝试

安全原则（涉及真实资金）：
  * 只通过主会话下单，价格只用主会话最新价 last_price；拿不到行情就本周期不动作，绝不猜价格。
  * 加仓 / 平仓的手数都按我方【实际持仓 / 实际成交】计，绝不多平。
  * 只管理本策略自己下的仓位（按每一轮记录的成交手数），不碰其他策略或手工持仓。
  * 本模块不依赖 vnpy，只依赖传入的 ctp 对象（ctp_service 或测试用的假对象）。
"""
import math
import threading
import time

# 收盘全部平仓的时点（本地时间 HH:MM）。夜盘 23:00 在当晚内，11:30、15:00 在白天
CLOSE_TIMES = ("11:30", "15:00", "23:00")

STEP_TICKS_MIN, STEP_TICKS_MAX = 1, 1000
STOP_TICKS_MIN, STOP_TICKS_MAX = 1, 1000
VOLUME_MIN, VOLUME_MAX = 1, 10000

POLL_SECONDS = 1.0          # 监控线程轮询最新价的间隔
# 同一轮连续加仓失败（资金不足 / 柜台拒单 / 未成交）多少次后，暂停本轮后续加仓。
# 不暂停的话价格停在触发价之上时每个轮询周期都会再发一次必败的委托（刷屏、刷柜台风控）；
# 暂停只影响加仓，止损和收盘平仓不受影响
ADD_FAIL_LIMIT = 3
# 两次加仓尝试之间的最小间隔（秒）：失败后不要每秒重试
ADD_RETRY_SECONDS = 5.0
SIGNAL_MAX_AGE = 60.0       # 开新轮的信号时限（秒，从对方成交算起）：超过则视为历史回放 / 过期信号，不开轮
ORDER_WAIT_SECONDS = 5.0    # 等待一笔单子成交的最长时间（市价单应当立刻成交）
CANCEL_WAIT_SECONDS = 5.0   # 超时撤单后，等委托真正结束（不再活跃）的最长时间

PHASE_OPENING = "opening"   # 首单已发出，等待成交
PHASE_LIVE = "live"         # 持仓管理中
PHASE_DONE = "done"         # 已结束

ACTION_TEXT = {
    "open_long": "买多开仓", "open_short": "卖空开仓",
    "close_long": "卖出平多", "close_short": "买入平空",
}


# 本策略自己的参数（存在 config["strategies"]["anti_grid"] 里，和开关 enabled 放在一起）
DEFAULTS = {
    "volume": 1,              # 每批手数（首单与每次加仓相同）
    "step_ticks": 30,         # 价格相对首单价每朝有利方向走多少跳加 1 批
    "stop_ticks": 50,         # 持仓均价朝不利方向走多少跳全部止损
    "symbol_whitelist": [],   # 本策略的品种白名单（合约代码前缀字母），空 = 全部
}


def normalize_whitelist(wl):
    if isinstance(wl, str):
        wl = wl.replace("，", ",").replace(" ", ",").split(",")
    return sorted({str(x).strip().lower() for x in (wl or []) if str(x).strip()})


def validate_params(raw):
    """校验反网格自己的参数。返回 (params, error)。不信任前端。"""
    out = {}
    raw = raw or {}

    def integer(key, lo, hi, label):
        v = raw.get(key, DEFAULTS[key])
        try:
            v = float(v)
        except (TypeError, ValueError):
            raise ValueError(f"{label}必须是数字")
        if not math.isfinite(v) or v != int(v) or v < lo or v > hi:
            raise ValueError(f"{label}必须是 {lo}~{hi} 的整数")
        return int(v)

    try:
        out["volume"] = integer("volume", VOLUME_MIN, VOLUME_MAX, "反网格每批手数")
        out["step_ticks"] = integer("step_ticks", STEP_TICKS_MIN, STEP_TICKS_MAX, "反网格加仓间隔（跳）")
        out["stop_ticks"] = integer("stop_ticks", STOP_TICKS_MIN, STOP_TICKS_MAX, "反网格止损（跳）")
        out["symbol_whitelist"] = normalize_whitelist(raw.get("symbol_whitelist", DEFAULTS["symbol_whitelist"]))
    except ValueError as e:
        return None, str(e)
    return out, ""


def stop_price(avg, tick, sign, stop_ticks):
    """止损价 = 持仓均价 - sign × 止损跳数 × 最小变动价位。多头在均价下方，空头在上方。"""
    return avg - sign * stop_ticks * tick


def add_trigger(base, tick, sign, step_ticks, level):
    """第 level 次加仓的触发价（level 从 1 开始）：首单价朝有利方向 step × level 跳。"""
    return base + sign * step_ticks * level * tick


def next_close_deadline(now_ts):
    """从 now_ts（时间戳）起，下一个收盘平仓的绝对时刻（时间戳）。

    每一轮在开仓时就确定自己的截止时刻，之后只比较「现在 >= 截止时刻」：
    即使监控线程被下单等待卡住、或错过了那一分钟，下一次轮询仍会补平，不会漏掉收盘平仓。
    开仓时刻恰好在某个收盘时点之后，就取之后最近的一个（15:01 开的单对应 23:00，23:30 开的单对应次日 11:30）。"""
    base = time.localtime(now_ts)
    best = None
    for day_offset in (0, 1):
        for hhmm in CLOSE_TIMES:
            h, m = int(hhmm[:2]), int(hhmm[3:])
            t = time.mktime((base.tm_year, base.tm_mon, base.tm_mday + day_offset, h, m, 0, 0, 0, -1))
            if t > now_ts and (best is None or t < best):
                best = t
    return best


class Round:
    """一轮反网格：同一合约、同一方向。"""

    def __init__(self, vt_symbol, symbol, sign, step_ticks, stop_ticks, volume, tick):
        self.vt_symbol = vt_symbol
        self.symbol = symbol
        self.sign = sign                  # 多 +1、空 -1
        self.step_ticks = step_ticks
        self.stop_ticks = stop_ticks
        self.volume = volume              # 每批手数
        self.tick = tick
        self.phase = PHASE_OPENING
        self.base = None                  # 首单价
        self.entries = []                 # [(价格, 手数)]，仅含我方已成交的部分
        self.level = 0                    # 已加仓次数（不含首单）
        self.closing = False              # 正在平仓，避免重复发单
        self.add_fails = 0                # 连续加仓失败次数（成功一次清零）
        self.add_paused = False           # 连续失败达上限：本轮不再加仓（止损 / 收盘照常）
        self.last_add_try = 0.0           # 上次尝试加仓的时间，用于失败后退避
        self.created = time.time()
        self.close_deadline = next_close_deadline(self.created)   # 到这一刻仍未止损就全部平仓

    @property
    def side_text(self):
        return "多" if self.sign > 0 else "空"

    @property
    def open_action(self):
        return "open_long" if self.sign > 0 else "open_short"

    @property
    def close_action(self):
        return "close_long" if self.sign > 0 else "close_short"

    def held(self):
        return sum(v for _, v in self.entries)

    def avg(self):
        total = self.held()
        if total <= 0:
            return None
        return sum(p * v for p, v in self.entries) / total

    def stop(self):
        avg = self.avg()
        if avg is None:
            return None
        return stop_price(avg, self.tick, self.sign, self.stop_ticks)


class AntiGrid:
    """反网格策略管理器。线程模型：on_signal 在引擎工作线程调用，监控线程独立轮询。"""

    name = "anti_grid"
    label = "反网格跟单"

    def __init__(self, ctp, log, new_record, paused=None):
        self.ctp = ctp                    # 提供 my_contract / follow_price / last_price / send_limit_order / my_order ...
        self.log = log                    # log(msg, level)
        self.new_record = new_record      # 写跟单记录
        self.paused = paused or (lambda: "")   # 引擎当前的暂停原因（非空 = 暂停），暂停时不再新开 / 加仓
        self._lock = threading.RLock()
        self.rounds = {}                  # (vt_symbol, sign) -> Round
        self._thread = None
        self._stop_evt = threading.Event()
        self.accepting = False            # 是否接收新信号（开新轮）；停止后只管理已有持仓，不再开新轮
        self.params = dict(DEFAULTS)      # 本策略自己的参数（见 DEFAULTS）

    # ------------------------------------------------------------------ 生命周期
    def start(self, params):
        with self._lock:
            self.params = dict(params)
            # 已有未结束的持仓轮次不能丢：它们仍需要止损 / 收盘平仓。只清掉已结束的
            self.rounds = {k: r for k, r in self.rounds.items() if r.phase != PHASE_DONE}
            self.accepting = True
            if self._thread and self._thread.is_alive():
                return                      # 监控线程还活着（上次停止后仍在管理持仓）：继续用它
            self._stop_evt = threading.Event()
        self._thread = threading.Thread(target=self._monitor, args=(self._stop_evt,),
                                        daemon=True, name="anti-grid")
        self._thread.start()

    def stop(self):
        """停止跟单：不再接收新信号（不开新轮），但【监控线程继续运行】直到所有已有持仓被止损 / 收盘平掉。

        否则用户点「停止」会让持仓失去止损保护。监控线程在没有未结束轮次后自行退出。"""
        with self._lock:
            self.accepting = False
            alive = [r for r in self.rounds.values() if r.phase != PHASE_DONE and r.held() > 0]
        for r in alive:
            self.log(f"反网格已停止接收新信号，{r.symbol} {r.side_text}单 {r.held()} 手仍在持仓，"
                     f"将继续按止损 / 收盘规则管理直至平仓", "warn")
        if not alive:
            self._stop_evt.set()

    def update_params(self, params):
        with self._lock:
            self.params = dict(params)      # 仅对之后新开的轮次生效；已在跑的轮次保持自己的参数

    def occupied(self, vt_symbol, side_text):
        """反网格当前占用的某合约某方向（'多' / '空'）持仓手数。

        多个策略共用同一个交易账户：其他策略（如反向跟单）计算「可平手数」时必须扣除这部分，
        否则会把反网格的仓位平掉，让它失去止损 / 收盘平仓的管理对象。"""
        with self._lock:
            return sum(r.held() for r in self.rounds.values()
                       if r.vt_symbol == vt_symbol and r.side_text == side_text and r.phase != PHASE_DONE)

    def others_usable(self, vt_symbol, side_text):
        """扣掉反网格占用后，其他策略对某合约某方向可用的 (持仓手数, 可平手数)。

        账户的持仓和反网格的占用必须在同一把锁下读取：反网格正在平仓（closing）时，它占用的手数
        既可能还在持仓里、也可能已经被平掉，分开读会拿到不一致的两个数，把别的策略的仓位误扣或误放行。
        正在平仓的轮次保守地仍按占用计，平仓结束后持仓和占用会一起变小。"""
        with self._lock:
            used = sum(r.held() for r in self.rounds.values()
                       if r.vt_symbol == vt_symbol and r.side_text == side_text and r.phase != PHASE_DONE)
            held = self.ctp.my_position_volume(vt_symbol, side_text)
            avail = self.ctp.my_available_close(vt_symbol, side_text)
        return max(held - used, 0), max(avail - used, 0)

    def status(self):
        with self._lock:
            return [{
                "symbol": r.symbol, "side": r.side_text, "phase": r.phase,
                "volume": r.held(), "base": r.base, "avg": r.avg(), "stop": r.stop(),
                "level": r.level, "add_paused": r.add_paused,
            } for r in self.rounds.values() if r.phase != PHASE_DONE]

    # ------------------------------------------------------------------ 信号入口
    def on_signal(self, sig, src_action):
        """处理被监控账号的一笔成交。只有「首笔开仓」会启动一轮，其余信号一律忽略（后续自管）。"""
        if not src_action.startswith("open"):
            return
        sign = 1 if src_action == "open_long" else -1
        key = (sig["vt_symbol"], sign)
        with self._lock:
            if not self.accepting:
                return
            r = self.rounds.get(key)
            if r and r.phase != PHASE_DONE:
                return                      # 该合约该方向已有一轮在跑，对方后续加仓不理会
        # 信号时限：对方成交时刻（没有就用收到回报的时刻）距今太久，多半是登录 / 重连后回放的历史成交，不能当新信号开轮
        ref_ts = sig.get("trade_ts") or sig.get("recv")
        if ref_ts:
            delay = time.time() - ref_ts
            if delay > SIGNAL_MAX_AGE:
                self._skip(sig, sign, f"信号延迟 {delay:.1f}s 超过时限 {SIGNAL_MAX_AGE:g}s，已丢弃")
                return
        self._open_round(sig, sign, key)

    def _open_round(self, sig, sign, key):
        p = dict(self.params)
        ctp = self.ctp
        contract = ctp.my_contract(sig["vt_symbol"])
        if not contract:
            self._skip(sig, sign, "当前交易账号查不到该合约（未就绪或不可交易）")
            return
        tick = float(contract.pricetick or 0)
        if not math.isfinite(tick) or tick <= 0:
            self._skip(sig, sign, "合约最小变动价位无效")
            return
        wl = p.get("symbol_whitelist") or []
        if wl and _product_of(sig["symbol"]) not in wl:
            self._skip(sig, sign, "不在品种白名单内")
            return

        vol = int(p["volume"])
        if contract.max_volume and vol > contract.max_volume:
            vol = int(contract.max_volume)
        if vol < max(1, int(contract.min_volume or 1)):
            self._skip(sig, sign, "低于合约最小手数")
            return

        action = "open_long" if sign > 0 else "open_short"
        # 首单用对手价限价（买用卖一价、卖用买一价）以尽快成交；拿不到行情就放弃，不猜价格
        price, perr = ctp.follow_price(sig["vt_symbol"], action, "counter")
        if price is None:
            self._skip(sig, sign, f"取不到下单价格：{perr}")
            return

        r = Round(sig["vt_symbol"], sig["symbol"], sign, p["step_ticks"], p["stop_ticks"], vol, tick)
        with self._lock:
            self.rounds[key] = r
        ok = self._place_open(r, price, vol, first=True, src=sig)
        if not ok:
            with self._lock:
                r.phase = PHASE_DONE
            return
        with self._lock:
            r.phase = PHASE_LIVE
        self.log(f"{r.symbol} 反网格{r.side_text}单已开：首单价 {r.base:g}，"
                 f"每 {r.step_ticks} 跳加 {r.volume} 手，均价不利 {r.stop_ticks} 跳止损（止损价 {r.stop():g}）", "warn")

    # ------------------------------------------------------------------ 下单辅助
    def _skip(self, sig, sign, message):
        action = "open_long" if sign > 0 else "open_short"
        self.new_record(symbol=sig["symbol"], src_action=f"{sig['offset']}{sig['direction']}",
                        src_volume=sig["volume"], src_price=sig["price"], action=action,
                        status="已跳过", message=f"[反网格] {message}")
        self.log(f"{sig['symbol']} 反网格：{message}", "warn")

    def _wait_filled(self, vt_orderids):
        """等这些委托不再活跃，返回 (已成交手数, 成交均价或 None)。"""
        def snapshot():
            return [o for o in (self.ctp.my_order(i) for i in vt_orderids) if o]

        def all_done(orders):
            return bool(orders) and all(not o["active"] for o in orders)

        end = time.time() + ORDER_WAIT_SECONDS
        orders = snapshot()
        while time.time() < end and not all_done(orders):
            time.sleep(0.1)
            orders = snapshot()
        if not all_done(orders):
            # 超时仍未结束：撤单。撤单是异步的，撤单请求发出到柜台确认之间委托仍可能成交，
            # 所以必须等委托真的不再活跃再读成交量，否则会漏记这段时间里的成交，留下没人管的仓位
            for i in vt_orderids:
                self.ctp.my_cancel(i)
            end2 = time.time() + CANCEL_WAIT_SECONDS
            while time.time() < end2:
                time.sleep(0.1)
                orders = snapshot()
                if all_done(orders):
                    break
        traded = sum(o.get("traded", 0) for o in orders)
        avg = None
        if traded > 0:
            # 优先用真实成交均价；取不到（成交回报还没到）才退回委托价作估计
            fill_avg, fill_vol = self.ctp.my_fill_avg(vt_orderids)
            if fill_avg and fill_vol >= traded:
                avg = fill_avg
            else:
                total = sum(o.get("traded", 0) * (o.get("price") or 0) for o in orders)
                avg = total / traded if total > 0 else None
        return traded, avg, all_done(orders)

    def _place_open(self, r, price, vol, first, src=None):
        """下一笔开仓单并登记实际成交。返回是否有成交。"""
        res = self.ctp.send_limit_order(r.vt_symbol, r.open_action, price, vol)
        ids = res.get("vt_orderids") or []
        label = "首单" if first else f"第 {r.level + 1} 次加仓"
        rec_kw = dict(symbol=r.symbol, action=r.open_action, volume=vol, price=price, vt_orderids=ids)
        if src:
            rec_kw.update(src_action=f"{src['offset']}{src['direction']}",
                          src_volume=src["volume"], src_price=src["price"])
        else:
            rec_kw.update(src_action="-")
        if not res.get("success"):
            self.new_record(status="失败", message=f"[反网格{label}] {res.get('message', '下单失败')}", **rec_kw)
            self.log(f"{r.symbol} 反网格{label} {ACTION_TEXT[r.open_action]} {vol} 手 @ {price:g} 失败：{res.get('message')}", "error")
            return False
        traded, avg, settled = self._wait_filled(ids)
        if traded <= 0:
            if not settled:
                # 撤单后委托仍未确认结束：不能断定「没成交」，否则可能漏记之后才成交的部分。
                # 把本轮标记为需人工核对，并让本轮继续被监控，避免留下无人管理的仓位
                self.new_record(status="失败", message=f"[反网格{label}] 委托状态未能确认，请核对持仓", **rec_kw)
                self.log(f"{r.symbol} 反网格{label}委托状态未能确认，请手动核对持仓", "error")
                return False
            self.new_record(status="已撤单", message=f"[反网格{label}] 未成交，已撤单", **rec_kw)
            self.log(f"{r.symbol} 反网格{label}未成交，已撤单", "warn")
            return False
        fill = avg or price
        with self._lock:
            r.entries.append((fill, int(traded)))
            if first:
                r.base = fill
            else:
                r.level += 1
        status = "已成交" if traded >= vol else "部分成交"
        self.new_record(status=status, traded=traded,
                        message=f"[反网格{label}] 成交 {traded:g}/{vol} 手 @ {fill:g}", **rec_kw)
        self.log(f"{r.symbol} 反网格{label} {ACTION_TEXT[r.open_action]} {traded:g} 手 @ {fill:g}", "info")
        return True

    def _close_all(self, r, reason):
        """全部平掉本轮持仓（只平本轮自己成交的手数，且不超过实际可平）。"""
        with self._lock:
            if r.closing or r.phase == PHASE_DONE:
                return
            r.closing = True
        try:
            want = r.held()
            avail = self.ctp.my_available_close(r.vt_symbol, r.side_text)
            vol = min(want, avail)
            if vol <= 0:
                self.log(f"{r.symbol} 反网格{reason}：可平手数为 0（本轮持仓 {want} 手），本轮结束", "warn")
                with self._lock:
                    r.phase = PHASE_DONE
                return
            price, perr = self.ctp.follow_price(r.vt_symbol, r.close_action, "market")
            if price is None:
                # 取不到平仓价：不结束本轮，下个轮询周期再试（止损 / 收盘都是必须完成的动作）
                self.log(f"{r.symbol} 反网格{reason}平仓取不到价格：{perr}，将重试", "error")
                return
            res = self.ctp.send_limit_order(r.vt_symbol, r.close_action, price, vol)
            ids = res.get("vt_orderids") or []
            rec_kw = dict(symbol=r.symbol, src_action="-", action=r.close_action, volume=vol,
                          price=price, vt_orderids=ids)
            if not res.get("success"):
                self.new_record(status="失败", message=f"[反网格{reason}] {res.get('message', '下单失败')}", **rec_kw)
                self.log(f"{r.symbol} 反网格{reason} {ACTION_TEXT[r.close_action]} {vol} 手失败：{res.get('message')}，将重试", "error")
                return
            traded, _, _ = self._wait_filled(ids)
            with self._lock:
                remain = max(want - int(traded), 0)
                if remain <= 0:
                    r.entries = []
                    r.phase = PHASE_DONE
                else:
                    # 部分成交：按比例扣掉已平的，保留剩余继续下一周期处理
                    r.entries = _shrink(r.entries, int(traded))
            status = "已成交" if traded >= vol else "部分成交"
            self.new_record(status=status, traded=traded,
                            message=f"[反网格{reason}] 平仓成交 {traded:g}/{vol} 手", **rec_kw)
            self.log(f"{r.symbol} 反网格{reason}：{ACTION_TEXT[r.close_action]} {traded:g}/{vol} 手"
                     f"{'，本轮结束' if r.phase == PHASE_DONE else '，仍有剩余将继续平'}", "warn")
        finally:
            with self._lock:
                r.closing = False

    # ------------------------------------------------------------------ 监控线程
    def _monitor(self, stop_evt):
        while not stop_evt.wait(POLL_SECONDS):
            try:
                self._tick()
            except Exception as e:  # noqa: BLE001  一轮出错不能让监控线程退出，否则止损失效
                import traceback
                self.log(f"反网格监控异常：{type(e).__name__}: {e}", "error")
                print(traceback.format_exc())
            # 已停止接收新信号、且所有持仓都已了结：监控线程完成使命，退出
            with self._lock:
                idle = (not self.accepting) and not any(r.phase != PHASE_DONE for r in self.rounds.values())
            if idle:
                return

    def _tick(self):
        with self._lock:
            rounds = [r for r in self.rounds.values() if r.phase == PHASE_LIVE]
        if not rounds:
            return
        paused = self.paused()
        now = time.time()
        for r in rounds:
            if r.phase != PHASE_LIVE:
                continue
            # 收盘平仓：只比较「现在是否已过本轮的截止时刻」，不依赖恰好落在某一分钟内
            if now >= r.close_deadline:
                self._close_all(r, "收盘平仓")
                continue
            last = self._last_price(r.vt_symbol)
            if last is None:
                continue                    # 没有行情：本周期不动作，绝不猜价格
            stop = r.stop()
            if stop is not None and ((r.sign > 0 and last <= stop) or (r.sign < 0 and last >= stop)):
                self.log(f"{r.symbol} 反网格触及止损：最新价 {last:g}，止损价 {stop:g}", "warn")
                self._close_all(r, "止损")
                continue
            # 暂停期间（账号断连等）只允许止损 / 收盘这类减风险动作，不再加仓
            if not paused:
                self._maybe_add(r, last)

    def _add_failed(self, r):
        """加仓失败（资金不足 / 拒单 / 未成交）：累计次数，达到上限就暂停本轮加仓，只记一条日志。"""
        with self._lock:
            r.add_fails += 1
            if r.add_fails < ADD_FAIL_LIMIT or r.add_paused:
                return
            r.add_paused = True
        self.log(f"{r.symbol} 反网格连续 {ADD_FAIL_LIMIT} 次加仓失败，已暂停本轮后续加仓"
                 f"（当前持仓 {r.held()} 手仍按止损 / 收盘规则管理，如因资金不足请补充资金后手动处理）", "error")

    def _last_price(self, vt_symbol):
        price, _ = self.ctp.last_price(vt_symbol)
        if price is None or not math.isfinite(price) or price <= 0:
            return None
        return price

    def _maybe_add(self, r, last):
        """价格到达下一级加仓价就加仓；一次走过多级则连续补齐（每轮询周期最多补齐到最新价所在级）。"""
        while True:
            trigger = add_trigger(r.base, r.tick, r.sign, r.step_ticks, r.level + 1)
            reached = last >= trigger if r.sign > 0 else last <= trigger
            if not reached or r.phase != PHASE_LIVE or r.closing or r.add_paused:
                return
            # 上一次尝试失败后退避：价格停在触发价之上时，不能每个轮询周期都再发一笔必败的委托
            if r.add_fails and time.time() - r.last_add_try < ADD_RETRY_SECONDS:
                return
            price, perr = self.ctp.follow_price(r.vt_symbol, r.open_action, "counter")
            if price is None:
                self.log(f"{r.symbol} 反网格加仓取不到价格：{perr}，下个周期再试", "warn")
                return
            before = r.level
            r.last_add_try = time.time()
            if not self._place_open(r, price, r.volume, first=False):
                self._add_failed(r)
                return                       # 没成交就不再连加，下个周期按最新价重新判断
            if r.level == before:
                return
            r.add_fails = 0
            # 加仓后均价移动、止损价随之移动：立刻按最新价复核是否已经触及新的止损价
            stop = r.stop()
            if stop is not None and ((r.sign > 0 and last <= stop) or (r.sign < 0 and last >= stop)):
                self._close_all(r, "止损")
                return


def _shrink(entries, closed):
    """从最早的开仓批次起扣掉已平仓手数，返回剩余 entries。"""
    out, left = [], closed
    for price, vol in entries:
        if left >= vol:
            left -= vol
            continue
        out.append((price, vol - left))
        left = 0
    return out


def _product_of(symbol):
    letters = []
    for ch in symbol:
        if ch.isalpha():
            letters.append(ch)
        else:
            break
    return "".join(letters).lower()
