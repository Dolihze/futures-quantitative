"""量化监控：反网格跟单策略。

触发：被监控账号在某合约上的「首笔开仓」成交（同合约同方向已有一轮在跑则忽略后续信号）。
      我方【同方向】开 1 轮：多单跟多单、空单跟空单（与「反向跟单」方向相反）。

一轮的生命周期（与回测引擎 backtest_engine._anti_grid 语义一致，sign：多 +1、空 -1）：
  * 首单价 base = 我方首单的真实成交均价（成交回报未到时退回委托价估计）
  * 加仓：最新价相对 base 每朝有利方向再走 step_ticks 跳加 1 批（累计：base ± step×1, step×2, ...）
  * 止损：最新价朝不利方向到达「持仓均价 - sign × stop_ticks 跳」，全部平仓；加仓后均价移动，止损价随之移动
  * 收盘：未止损则在 11:30、15:00 和该品种的夜盘收盘时点全部平仓（多数品种 23:00，有色 01:00，贵金属 / 原油 02:30，
    没有夜盘的品种没有这一项，国债下午 15:15；取自品种时段表 trading_sessions.close_times，查不到才用 CLOSE_TIMES）。
    每轮开仓时就算好自己的截止时刻，之后比较「现在 >= 截止时刻」，不依赖恰好落在某一分钟，错过也会在下个轮询补平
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

# 收盘全部平仓的默认时点（本地时间 HH:MM）：查不到品种时段表时的兜底。夜盘 23:00 在当晚内，11:30、15:00 在白天。
# 正常情况下按品种取（见 close_times_of），各品种夜盘收盘时间不同
CLOSE_TIMES = ("11:30", "15:00", "23:00")

STEP_TICKS_MIN, STEP_TICKS_MAX = 1, 1000
STOP_TICKS_MIN, STOP_TICKS_MAX = 1, 1000
VOLUME_MIN, VOLUME_MAX = 1, 10000

POLL_SECONDS = 1.0          # 监控线程轮询最新价的间隔
# 对账时账户持仓连续为空多少个轮询周期才认定「已被手动平掉」（防止持仓回报短暂缺失时误结束本轮）
RECONCILE_EMPTY_TICKS = 2
RECONCILE_GRACE_SECONDS = 3.0   # 本轮刚有成交登记后的对账宽限期（持仓回报可能稍晚于成交回报）
# 外部平仓的时间下限 = 本轮首次开仓成交的登记时间 - 这个余量。CTP 成交时间只精确到秒（带中国时区），
# 本机时钟与交易所也可能有偏差：余量太小会漏掉紧跟首单的外部平仓，太大只会把「首单前几秒的外部平仓」误计入
EXT_CLOSE_TS_SLACK = 5.0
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


def close_times_of(symbol=None):
    """该品种每天的收盘平仓时点 [(时, 分)]。不传品种、或品种时段表查不到 / 出错，退回默认的 CLOSE_TIMES。

    时点取自 trading_sessions.close_times：夜盘收盘按品种（23:00 / 01:00 / 02:30），没有夜盘的品种没有夜盘这一项，
    国债下午 15:15。夜盘收盘跨零点（01:00 / 02:30）时落在凌晨，排在一天的最前面。"""
    if symbol:
        try:
            from backend.core import trading_sessions   # 延迟导入：本模块不依赖行情库 / 数据库，测试里也不必初始化它
            times = trading_sessions.close_times(symbol)
            if times:
                return times
        except Exception:   # 时段表读不了不能让实盘平仓失灵：兜底用默认时点
            pass
    return [(int(s[:2]), int(s[3:])) for s in CLOSE_TIMES]


def next_close_deadline(now_ts, symbol=None):
    """从 now_ts（时间戳）起，下一个收盘平仓的绝对时刻（时间戳）。symbol 决定用哪个品种的收盘时点。

    每一轮在开仓时就确定自己的截止时刻，之后只比较「现在 >= 截止时刻」：
    即使监控线程被下单等待卡住、或错过了那一分钟，下一次轮询仍会补平，不会漏掉收盘平仓。
    开仓时刻恰好在某个收盘时点之后，就取之后最近的一个（15:01 开的单对应夜盘收盘，夜盘收盘之后开的单对应次日 11:30）。
    夜盘收盘跨零点（有色 01:00、贵金属 / 原油 02:30）时，21:05 开的单截止在次日凌晨：
    候选时刻按「今天、明天」两天展开，取其中晚于现在的最早一个，所以凌晨 00:30 开的单会取当天的 01:00 / 02:30。"""
    base = time.localtime(now_ts)
    best = None
    for day_offset in (0, 1):
        for h, m in close_times_of(symbol):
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
        self.close_deadline = next_close_deadline(self.created, symbol)   # 到这一刻仍未止损就全部平仓（按品种的夜盘收盘时间）
        self.empty_ticks = 0              # 连续几次对账发现账户无持仓（见 AntiGrid._reconcile）
        self.last_fill_ts = 0.0           # 最近一次登记成交（开仓 / 平仓部分成交）的时间，对账要避开这段时间
        # ---- 成交台账：区分「本策略自己的成交」与「外部成交（手动 / 其他策略）」----
        self.order_ids = set()            # 本轮自己下的全部委托号（开仓 + 加仓 + 平仓），用来排除自己的平仓成交
        self.first_fill_ts = None         # 本轮首次开仓成交登记的时间：只有它之后的外部平仓才可能平到本轮的仓
        self.ext_closed_seen = set()      # 已计入的外部平仓成交号（vt_tradeid），防止重复扣减
        self.ext_closed = 0               # 已确认被外部平掉并从记账里扣除的手数（仅用于展示 / 日志）

        self.restored = False             # 是否是软件重启后从数据库恢复出来的（界面标注用）

    # ---- 持久化（见 round_store.py）：只存重启后接管仓位所必需的字段 ----
    def to_dict(self):
        return {
            "symbol": self.symbol, "step_ticks": self.step_ticks, "stop_ticks": self.stop_ticks,
            "volume": self.volume, "tick": self.tick, "base": self.base, "level": self.level,
            "entries": [[p, v] for p, v in self.entries],
            "created": self.created, "close_deadline": self.close_deadline,
            "first_fill_ts": self.first_fill_ts, "add_paused": self.add_paused,
            "order_ids": sorted(self.order_ids), "ext_closed_seen": sorted(self.ext_closed_seen),
            "ext_closed": self.ext_closed,
        }

    @classmethod
    def from_dict(cls, vt_symbol, sign, d):
        r = cls(vt_symbol, d["symbol"], int(sign), int(d["step_ticks"]), int(d["stop_ticks"]),
                int(d["volume"]), float(d["tick"]))
        r.phase = PHASE_LIVE
        r.base = d.get("base")
        r.level = int(d.get("level") or 0)
        r.entries = [(float(p), int(v)) for p, v in d.get("entries") or []]
        r.created = float(d.get("created") or time.time())
        r.close_deadline = float(d.get("close_deadline") or next_close_deadline(r.created, r.symbol))
        r.first_fill_ts = d.get("first_fill_ts")
        r.add_paused = bool(d.get("add_paused"))
        r.order_ids = set(d.get("order_ids") or [])
        r.ext_closed_seen = set(d.get("ext_closed_seen") or [])
        r.ext_closed = int(d.get("ext_closed") or 0)
        r.restored = True
        return r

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

    def __init__(self, ctp, log, new_record, paused=None, store=None):
        self.ctp = ctp                    # 提供 my_contract / follow_price / last_price / send_limit_order / my_order ...
        self.log = log                    # log(msg, level)
        self.new_record = new_record      # 写跟单记录
        self.paused = paused or (lambda: "")   # 引擎当前的暂停原因（非空 = 暂停），暂停时不再新开 / 加仓
        # 轮次持久化（round_store 模块，或测试用的假对象）。None = 不落库（纯内存，旧行为）
        self.store = store
        self.restoring = False            # 正在从数据库恢复：期间不处理新信号，避免和接管 / 对账打架
        self._persist_failed = set()      # 落库失败、已提醒过用户的轮次 (vt_symbol, sign)，用于提醒去重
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

    # ------------------------------------------------------------------ 持久化 / 重启恢复
    def _account(self):
        """当前交易账号 (broker, username)；没有返回 None。落库 / 恢复都按它隔离。"""
        try:
            return self.ctp.current_user()
        except Exception:  # noqa: BLE001
            return None

    def _persist(self, r):
        """把轮次当前状态写库；轮次已结束则删除记录。数据库出错只打印，绝不影响下单 / 止损。"""
        if self.store is None:
            return
        acc = self._account()
        if not acc:
            return
        action = "写入"
        try:
            with self._lock:
                phase = r.phase
                payload = r.to_dict() if phase == PHASE_LIVE and r.held() > 0 else None
            if phase == PHASE_DONE or (phase == PHASE_LIVE and payload is None):
                action = "删除"
                ok = self.store.remove(acc[0], acc[1], r.vt_symbol, r.sign)      # 已结束 / 已无持仓：删记录
            elif payload is not None:
                ok = self.store.save(acc[0], acc[1], r.vt_symbol, r.sign, payload)
            else:
                return          # PHASE_OPENING（首单还没成交）不落库：没有仓位就没有东西需要接管
        except Exception as e:  # noqa: BLE001
            print(f"[Copy] 反网格轮次落库异常: {type(e).__name__}: {e}")
            ok = False
        self._report_persist(r, action, ok)

    def _report_persist(self, r, action, ok):
        """落库结果上报：失败时在运行日志里提醒用户（否则重启后这笔仓位无人管理，而用户毫不知情）。

        同一轮次连续失败只提醒一次，恢复正常后再失败会重新提醒，避免数据库持续故障时每个周期都刷屏。"""
        key = (r.vt_symbol, r.sign)
        with self._lock:
            failed = self._persist_failed
            if ok:
                failed.discard(key)
                return
            if key in failed:
                return
            failed.add(key)
        self.log(f"{r.symbol} 反网格{r.side_text}单：轮次记录{action}数据库失败，"
                 f"此期间若软件重启，该仓位将无法自动恢复止损 / 收盘平仓，请留意并检查磁盘空间 / 数据目录权限", "error")

    def restore(self):
        """软件重启后，从数据库恢复上次未结束的轮次并接管（自动，不需要人工确认）。返回恢复的轮次数。

        必须在【交易账号已登录、合约与当日成交都加载完】之后调用（见 CopyEngine.restore_rounds）。

        恢复流程（涉及真实仓位，每一步都偏保守）：
          1. 只恢复【同一个交易账号】的记录；账号不同的记录原样保留，不碰。
          2. 已过收盘平仓时点的轮次（例如昨晚的单今天才重启）：直接把账户里对应的仓位平掉，
             数量取 min(记账手数, 账户可平手数)，不会多平别人的仓位；之后结束本轮并删库。
          3. 其余轮次：先和账户对账（外部平仓台账 + 持仓下限），再接管；
             账户里已经没有仓位的，结束本轮并删库，不接管。
          4. 恢复的轮次只做止损 / 收盘平仓，不再加仓（本轮 add_paused=True）：重启期间行情已变，
             原来的加仓级别不再可靠，而且账户状态未必和记账一致。
          5. 监控线程拉起，之后和正常轮次一样管理。"""
        if self.store is None:
            return 0
        acc = self._account()
        if not acc:
            return 0
        saved = self.store.load(acc[0], acc[1])
        if not saved:
            return 0
        restored = []
        with self._lock:
            self.restoring = True
        try:
            now = time.time()
            for item in saved:
                key = (item["vt_symbol"], item["sign"])
                with self._lock:
                    live = self.rounds.get(key)
                    if live and live.phase != PHASE_DONE:
                        continue            # 本次运行里这个合约方向已经有一轮了（极少见），以内存为准
                try:
                    r = Round.from_dict(item["vt_symbol"], item["sign"], item["data"])
                except (KeyError, TypeError, ValueError) as e:
                    self.log(f"反网格恢复：{item['vt_symbol']} 的记录已损坏，已忽略（{e}）", "error")
                    self.store.remove(acc[0], acc[1], item["vt_symbol"], item["sign"])
                    continue
                if r.held() <= 0:
                    self.store.remove(acc[0], acc[1], item["vt_symbol"], item["sign"])
                    continue
                with self._lock:
                    self.rounds[key] = r
                self.log(f"反网格恢复：{r.symbol} {r.side_text}单 记账 {r.held()} 手，均价 {r.avg():g}"
                         f"（上次运行遗留，开始核对账户）", "warn")

                if now >= r.close_deadline:
                    # 已过收盘平仓时点：按规则必须平掉。_close_all 会按账户可平手数取小，失败则下个轮询周期继续重试
                    self.log(f"反网格恢复：{r.symbol} {r.side_text}单已过收盘平仓时点，直接平仓", "warn")
                    r.add_paused = True
                    self._close_all(r, "重启恢复·收盘平仓")
                    self._persist(r)
                    if r.phase != PHASE_DONE:
                        restored.append(r)      # 没平完（取不到价格 / 可平不足等）：留给监控线程继续重试
                    continue

                # 未到收盘时点：先对账再接管。外部平仓台账需要首次开仓时间，恢复出来的就有
                if self._apply_external_closes(r):
                    self._persist(r)
                    continue
                if self._check_gone(r):
                    self._persist(r)
                    continue
                r.add_paused = True              # 恢复的轮次只止损 / 收盘，不再加仓
                self._persist(r)
                restored.append(r)
        finally:
            with self._lock:
                self.restoring = False
        if restored:
            self._ensure_monitor()
            for r in restored:
                self.log(f"反网格已接管 {r.symbol} {r.side_text}单 {r.held()} 手（均价 {r.avg():g}，"
                         f"止损价 {r.stop():g}）：只做止损 / 收盘平仓，不再加仓", "warn")
        return len(restored)

    def _check_gone(self, r):
        """恢复时的一次性核对：账户里该合约该方向已经完全没有仓位 -> 记账作废，结束本轮。返回是否已结束。

        恢复时不做防抖：此时合约与当日成交都已加载完，持仓是准的；并且只在 real == 0 时才判定
        （0 < real < 记账的情况交给 _reconcile 的持仓下限逻辑和外部平仓台账，在接管后的监控周期里处理）。"""
        try:
            if not self.ctp.is_connected():
                return False
            real = self.ctp.my_position_volume(r.vt_symbol, r.side_text)
        except Exception:  # noqa: BLE001
            return False
        if real > 0:
            return False
        with self._lock:
            held = r.held()
            r.entries = []
            r.phase = PHASE_DONE
        self.log(f"反网格恢复：{r.symbol} {r.side_text}单账户里已无持仓（停机期间已被平掉），"
                 f"记账 {held} 手作废，不接管", "warn")
        self.new_record(symbol=r.symbol, src_action="-", action=r.close_action, volume=held,
                        status="已结束", message="[反网格] 重启恢复：账户已无持仓，记账作废")
        return True

    def _ensure_monitor(self):
        """确保监控线程在跑（恢复的轮次需要它做止损 / 收盘；不需要 accepting，只管理已有持仓）。"""
        with self._lock:
            if self._thread and self._thread.is_alive():
                return
            self._stop_evt = threading.Event()
        self._thread = threading.Thread(target=self._monitor, args=(self._stop_evt,),
                                        daemon=True, name="anti-grid")
        self._thread.start()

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
                "level": r.level, "add_paused": r.add_paused, "restored": r.restored,
            } for r in self.rounds.values() if r.phase != PHASE_DONE]

    # ------------------------------------------------------------------ 信号入口
    def on_signal(self, sig, src_action):
        """处理被监控账号的一笔成交。只有「首笔开仓」会启动一轮，其余信号一律忽略（后续自管）。"""
        if not src_action.startswith("open"):
            return
        sign = 1 if src_action == "open_long" else -1
        key = (sig["vt_symbol"], sign)
        with self._lock:
            if not self.accepting or self.restoring:
                return                      # 恢复进行中：先让旧轮次对账 / 接管完，再处理新信号，避免新旧同方向轮次冲突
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
        self._persist(r)                    # 首单成交、轮次进入持仓管理：落库，重启后才能接管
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
        with self._lock:
            r.order_ids.update(ids)         # 先登记再等成交：自己的委托号任何时候都不能被当成外部成交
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
            r.last_fill_ts = time.time()
            if r.first_fill_ts is None:
                r.first_fill_ts = time.time()
            if first:
                r.base = fill
            else:
                r.level += 1
        self._persist(r)                    # 加仓后记账手数 / 均价 / 委托号变了：立刻落库（首单时 phase 还是 OPENING，会跳过）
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
                self._persist(r)
                return
            price, perr = self.ctp.follow_price(r.vt_symbol, r.close_action, "market")
            if price is None:
                # 取不到平仓价：不结束本轮，下个轮询周期再试（止损 / 收盘都是必须完成的动作）
                self.log(f"{r.symbol} 反网格{reason}平仓取不到价格：{perr}，将重试", "error")
                return
            res = self.ctp.send_limit_order(r.vt_symbol, r.close_action, price, vol)
            ids = res.get("vt_orderids") or []
            with self._lock:
                r.order_ids.update(ids)     # 自己的平仓单也要登记，否则会被当成外部平仓重复扣减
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
                r.last_fill_ts = time.time()
            self._persist(r)                # 平完删记录；只平了一部分则更新剩余记账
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
            # 先和账户真实持仓对账：手动平掉 / 减仓后，不能再按记账手数继续加仓、止损。
            # 对账认为本轮已结束、或读到空仓但还在防抖确认中（r.empty_ticks > 0）时，本周期都不对这一轮做任何动作
            # 先看成交台账（外部平仓），再用持仓下限兜底
            if self._apply_external_closes(r) or self._reconcile(r) or r.empty_ticks > 0:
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

    def _apply_external_closes(self, r):
        """成交台账：识别「外部平仓」（手动在别的终端平仓、或其他策略平仓），从本轮记账里扣掉。返回 True 表示本轮已结束。

        CTP 的持仓是按（合约，方向）汇总的，没法给某几手仓位打标记；但每一笔【成交】都有委托号。
        本轮自己下的委托号都登记在 r.order_ids 里，所以：

            同合约、平本轮这个方向、成交时间晚于本轮首次开仓、且委托号不在本策略任何轮次登记的委托里
            = 外部平仓。

        外部平仓平掉的手数无法分辨是平的哪几手，最保守地先扣【本轮】记账（其他轮次不动）：
        记账偏小只会少平，不会多平别人的仓位；扣到 0 就结束本轮，不再加仓 / 止损。

        与 _reconcile（持仓下限）的分工：本函数直接看成交，所以即使账户里还混着别的策略 / 手工的同方向仓位
        （持仓数量仍然够覆盖记账）也能发现；_reconcile 作为兜底，覆盖「成交回报缺失 / 重启后丢台账」的情况。

        已计入的成交号记在 r.ext_closed_seen 里，不会重复扣。"""
        with self._lock:
            if r.phase != PHASE_LIVE or r.closing or r.first_fill_ts is None:
                return False
            if r.held() <= 0:
                return False
            mine = set()
            for o in self.rounds.values():     # 同合约同方向各轮次自己的委托号都要排除（平仓成交也是自己的）
                if o.vt_symbol == r.vt_symbol and o.side_text == r.side_text:
                    mine |= o.order_ids
            since = r.first_fill_ts - EXT_CLOSE_TS_SLACK
        try:
            trades = self.ctp.my_close_trades(r.vt_symbol, r.side_text, since, mine)
        except Exception:  # noqa: BLE001  查不到就当作「不知道」，不扣减
            return False
        if not trades:                         # None（未连接）或没有外部平仓
            return False

        fresh = [t for t in trades if t["vt_tradeid"] not in r.ext_closed_seen]
        if not fresh:
            return False
        with self._lock:
            if r.phase != PHASE_LIVE or r.closing:
                return False
            before = r.held()
            total = 0
            for t in fresh:
                r.ext_closed_seen.add(t["vt_tradeid"])
                total += int(t["volume"])
            cut = min(total, before)
            if cut <= 0:
                return False
            r.entries = _shrink(r.entries, cut)
            r.ext_closed += cut
            left = r.held()
            if left <= 0:
                r.phase = PHASE_DONE
            r.last_fill_ts = time.time()       # 刚发生成交：给持仓回报一小段宽限期，_reconcile 暂不介入
        self._persist(r)                       # 记账手数 / 已计入成交号变了：落库（结束则删记录）
        if left <= 0:
            self.log(f"{r.symbol} 反网格{r.side_text}单：检测到外部平仓 {total} 手（非本策略下的单），"
                     f"本轮 {before} 手记账已清零，本轮结束，不再加仓 / 止损", "warn")
            self.new_record(symbol=r.symbol, src_action="-", action=r.close_action, volume=before,
                            status="已结束", message=f"[反网格] 检测到外部平仓 {total} 手（手动 / 其他来源），本轮结束")
            return True
        self.log(f"{r.symbol} 反网格{r.side_text}单：检测到外部平仓 {total} 手（非本策略下的单），"
                 f"本轮记账由 {before} 手下调为 {left} 手继续管理", "warn")
        return False

    def _reconcile(self, r):
        """把本轮记账手数与账户真实持仓对账。返回 True 表示本轮已结束（调用方不要再对它做任何动作）。

        账户里同合约同方向的持仓是【混合】的：除了本策略各轮次，还可能有反向跟单、手工开的仓位。
        所以不能用「该方向持仓是否为 0」或「持仓是否等于记账手数」判断，只能用一个**下限**：

            本策略在该合约该方向的全部记账手数之和 = booked
            账户真实持仓 real >= booked  -> 无法判断（别的策略 / 手工仓位可能顶替了差额），保持不动
            账户真实持仓 real <  booked  -> 至少有 booked - real 手一定已被平掉（手动或别处），
                                            这部分记账是虚的，必须从记账里扣掉

        扣减时，这 booked - real 手最保守地全部算在【本轮自己】头上（其他轮次的记账保持不动）：
        多扣只会让止损平得少、少平的部分账户里本来就没有；绝不会多平别人的仓位。
        本轮被扣到 0 就结束，不再加仓 / 止损。

        防误判：
          * 账户未连接时不对账（此时持仓查询返回 0，不能当成已平仓）；
          * 「real < booked」必须连续出现 RECONCILE_EMPTY_TICKS 次才算数，防止持仓回报短暂缺失；
          * 刚有成交登记后 RECONCILE_GRACE_SECONDS 秒内不对账（持仓回报可能晚于成交回报）；
          * 本轮正在下单 / 平仓时不对账，避免和成交回报的登记打架。"""
        with self._lock:
            if r.phase != PHASE_LIVE or r.closing:
                return False
            held = r.held()
            if held <= 0:
                return False
            # 刚成交后持仓回报可能稍晚于成交回报，给一小段宽限期，期间不对账
            if time.time() - r.last_fill_ts < RECONCILE_GRACE_SECONDS:
                return False
            # 本策略在同合约同方向的全部记账（含正在平仓 / 下单中的轮次，保守按占用计）
            booked = sum(o.held() for o in self.rounds.values()
                         if o.vt_symbol == r.vt_symbol and o.side_text == r.side_text and o.phase != PHASE_DONE)
        try:
            if not self.ctp.is_connected():
                r.empty_ticks = 0
                return False
            real = self.ctp.my_position_volume(r.vt_symbol, r.side_text)
        except Exception:  # noqa: BLE001  查询异常按「不知道」处理，不能当成已平仓
            r.empty_ticks = 0
            return False

        if real >= booked:
            r.empty_ticks = 0               # 持仓足够覆盖记账：可能混有别的策略 / 手工仓位，无法判断，不动
            return False

        r.empty_ticks += 1
        if r.empty_ticks < RECONCILE_EMPTY_TICKS:
            return False                    # 防抖：再确认一次，本周期调用方也会跳过这一轮的动作
        r.empty_ticks = 0

        deficit = booked - real             # 至少这么多手已不在账户里
        with self._lock:
            if r.phase != PHASE_LIVE or r.closing:
                return False
            held = r.held()
            cut = min(deficit, held)
            if cut <= 0:
                return False
            r.entries = _shrink(r.entries, cut)
            left = r.held()
            if left <= 0:
                r.phase = PHASE_DONE
        self._persist(r)
        if left <= 0:
            self.log(f"{r.symbol} 反网格{r.side_text}单：账户持仓（{real} 手）已少于反网格记账（{booked} 手），"
                     f"判定本轮 {held} 手已被手动平掉，本轮结束，不再加仓 / 止损", "warn")
            self.new_record(symbol=r.symbol, src_action="-", action=r.close_action, volume=held,
                            status="已结束", message="[反网格] 账户持仓不足记账手数（手动平仓），本轮结束")
            return True
        self.log(f"{r.symbol} 反网格{r.side_text}单：账户持仓（{real} 手）少于反网格记账（{booked} 手），"
                 f"判定已被手动减仓 {cut} 手，本轮记账由 {held} 手下调为 {left} 手继续管理", "warn")
        return False

    def _add_failed(self, r):
        """加仓失败（资金不足 / 拒单 / 未成交）：累计次数，达到上限就暂停本轮加仓，只记一条日志。"""
        with self._lock:
            r.add_fails += 1
            if r.add_fails < ADD_FAIL_LIMIT or r.add_paused:
                return
            r.add_paused = True
        self._persist(r)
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
