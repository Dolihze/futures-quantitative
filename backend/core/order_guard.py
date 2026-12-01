"""开仓自带止损 / 止盈（下单交易页的「设置」里开启）。

做法：下开仓单时附带 stop_loss_ticks / take_profit_ticks（跳数），这里登记一个「保护任务」：

* 开仓委托成交多少手，就保护多少手；成交均价取该委托的真实成交均价（不是限价）。
* 止损价 = 成交均价 ∓ 止损跳数 × 最小变动价位；止盈价 = 成交均价 ± 止盈跳数 × 最小变动价位
  （多单止损在下方、止盈在上方；空单相反）。
* 监控线程每 POLL_SECONDS 秒看一次最新价：触及止损 / 止盈价，就用涨跌停模拟的市价单把任务内的手数平掉，
  然后任务结束。取不到行情时本周期不动作，绝不猜价格；平仓下单失败会在下个周期重试。
* 只平任务自己记账的手数，且不超过账户实际可平手数，不会动别的仓位。
* 开仓委托被撤销 / 部分成交后撤单：按已成交手数继续保护；一手都没成交则任务直接结束。
* 手动把仓位平掉（持仓为 0）时任务自动结束，不会反向开仓。

任务只存在内存里：后端重启或账号重新登录后失效（和反手任务一致）。界面上有提示。
"""
import threading
import time

POLL_SECONDS = 1.0

_lock = threading.Lock()
_tasks = {}            # task_id -> 任务 dict
_thread = None
_stop_evt = None
_seq = 0


def _ctp():
    from backend.core import ctp_service
    return ctp_service


def _log(text):
    try:
        print(f"[止损止盈] {text}")
    except Exception:  # noqa: BLE001  控制台编码问题不能影响业务
        pass


def _task_dict(t):
    return {k: t[k] for k in ("task_id", "vt_symbol", "symbol", "side", "volume", "avg_price", "stop_price",
                              "profit_price", "state", "message", "created")}


def register(vt_symbol, symbol, action, vt_orderids, pricetick, stop_ticks, profit_ticks):
    """登记一个保护任务。action 必须是 open_long / open_short；跳数为 0 / None 表示不设该项。
    返回任务 dict；两项都没设返回 None。"""
    global _seq
    stop_ticks = int(stop_ticks or 0)
    profit_ticks = int(profit_ticks or 0)
    if (stop_ticks <= 0 and profit_ticks <= 0) or not vt_orderids:
        return None
    with _lock:
        _seq += 1
        task = {
            "task_id": f"G{int(time.time() * 1000)}{_seq}",
            "vt_symbol": vt_symbol, "symbol": symbol,
            "side": "多" if action == "open_long" else "空",
            "order_ids": list(vt_orderids),
            "pricetick": pricetick or 0,
            "stop_ticks": max(stop_ticks, 0), "profit_ticks": max(profit_ticks, 0),
            "volume": 0, "avg_price": None, "stop_price": None, "profit_price": None,
            "state": "waiting",      # waiting 等开仓成交 / armed 已生效监控中 / done 已结束
            "message": "等待开仓成交", "created": time.strftime("%H:%M:%S"),
            "created_ts": time.time(), "closing": False,
        }
        _tasks[task["task_id"]] = task
    _ensure_thread()
    _log(f"{symbol} {task['side']}单 开仓后自动保护：止损 {stop_ticks} 跳 / 止盈 {profit_ticks} 跳")
    return _task_dict(task)


def list_tasks():
    with _lock:
        items = sorted(_tasks.values(), key=lambda t: t["task_id"], reverse=True)
        return [_task_dict(t) for t in items]


def clear():
    """账号退出 / 重新登录：任务对应的是旧会话，全部作废。"""
    with _lock:
        _tasks.clear()


def _ensure_thread():
    global _thread, _stop_evt
    with _lock:
        if _thread and _thread.is_alive():
            return
        _stop_evt = threading.Event()
        _thread = threading.Thread(target=_monitor, args=(_stop_evt,), daemon=True, name="order-guard")
        _thread.start()


def _round(price, tick):
    """规整到最小变动价位的整数倍，并去掉浮点误差。"""
    if not tick or tick <= 0:
        return price
    n = round(price / tick)
    s = f"{tick:.10f}".rstrip("0").rstrip(".")
    decimals = len(s.split(".")[1]) if "." in s else 0
    return round(n * tick, decimals)


def _arm(t, volume, avg):
    """开仓有成交（或成交变多）：按真实成交均价重新算止损 / 止盈价。调用方需持有 _lock。"""
    sign = 1 if t["side"] == "多" else -1
    tick = t["pricetick"] or 0
    t["volume"] = volume
    t["avg_price"] = _round(avg, tick)
    t["stop_price"] = _round(avg - sign * t["stop_ticks"] * tick, tick) if t["stop_ticks"] and tick else None
    t["profit_price"] = _round(avg + sign * t["profit_ticks"] * tick, tick) if t["profit_ticks"] and tick else None
    t["state"] = "armed"
    parts = []
    if t["stop_price"] is not None:
        parts.append(f"止损价 {t['stop_price']:g}")
    if t["profit_price"] is not None:
        parts.append(f"止盈价 {t['profit_price']:g}")
    t["message"] = f"已成交 {volume} 手 @ {t['avg_price']:g}，" + "，".join(parts)


def _finish(t, message):
    t["state"] = "done"
    t["message"] = message


def _tick_once():
    ctp = _ctp()
    with _lock:
        tasks = [t for t in _tasks.values() if t["state"] != "done"]
    for t in tasks:
        try:
            _step(ctp, t)
        except Exception as e:  # noqa: BLE001  一个任务出错不能让监控线程退出，否则所有保护失效
            import traceback
            _log(f"{t['symbol']} 监控异常：{type(e).__name__}: {e}")
            print(traceback.format_exc())


def _step(ctp, t):
    if t["closing"]:
        return

    # 1) 同步开仓委托的成交情况
    avg, vol = ctp.my_fill_avg(t["order_ids"])
    snaps = [ctp.my_order(oid) for oid in t["order_ids"]]
    active = any(o and o["active"] for o in snaps)
    with _lock:
        if vol and (vol != t["volume"] or t["avg_price"] is None):
            _arm(t, int(vol), avg)
        if t["state"] == "waiting":
            if not active and not vol:
                if any(snaps) or time.time() - t["created_ts"] > 5:
                    _finish(t, "开仓委托未成交（已撤销 / 被拒），未设置止损止盈")
            return
        if t["volume"] <= 0:
            return

    # 2) 仓位被手动平掉：持仓为 0 且开仓委托已结束，就结束
    side = t["side"]
    held = ctp.my_position_volume(t["vt_symbol"], side)
    if held <= 0 and not active:
        with _lock:
            _finish(t, "持仓已不存在（可能已手动平仓），保护结束")
        return

    # 3) 看最新价
    last, _ = ctp.last_price(t["vt_symbol"])
    if not last:
        return                      # 没有行情：本周期不动作，绝不猜价格
    sign = 1 if side == "多" else -1
    reason = None
    if t["stop_price"] is not None and sign * (last - t["stop_price"]) <= 0:
        reason = "止损"
    elif t["profit_price"] is not None and sign * (last - t["profit_price"]) >= 0:
        reason = "止盈"
    if not reason:
        return

    _log(f"{t['symbol']} {side}单触及{reason}：最新价 {last:g}，"
         f"止损价 {t['stop_price']}，止盈价 {t['profit_price']}")
    _close(ctp, t, reason)


def _close(ctp, t, reason):
    with _lock:
        if t["closing"] or t["state"] == "done":
            return
        t["closing"] = True
    try:
        # 开仓委托还挂着的话先撤掉剩余部分，避免平仓后又继续开仓
        for oid in t["order_ids"]:
            ctp.my_cancel(oid)
        action = "close_long" if t["side"] == "多" else "close_short"
        want = int(t["volume"])
        avail = int(ctp.my_available_close(t["vt_symbol"], t["side"]))
        vol = min(want, avail)
        if vol <= 0:
            with _lock:
                _finish(t, f"触及{reason}，但可平手数为 0（可能被挂单占用或已手动平仓）")
            return
        price, perr = ctp.follow_price(t["vt_symbol"], action, "market")
        if price is None:
            _log(f"{t['symbol']} {reason}平仓取不到价格：{perr}，将重试")
            return
        res = ctp.send_limit_order(t["vt_symbol"], action, price, vol)
        if not res.get("success"):
            _log(f"{t['symbol']} {reason}平仓 {vol} 手失败：{res.get('message')}，将重试")
            with _lock:
                t["message"] = f"触及{reason}，平仓失败：{res.get('message')}，将重试"
            return
        with _lock:
            _finish(t, f"已触发{reason}，平仓 {vol} 手委托已提交 @ {price:g}")
        _log(f"{t['symbol']} 已触发{reason}，平仓 {vol} 手 @ {price:g}")
    finally:
        with _lock:
            t["closing"] = False


def _monitor(stop_evt):
    global _thread
    while not stop_evt.wait(POLL_SECONDS):
        try:
            _tick_once()
        except Exception as e:  # noqa: BLE001
            _log(f"监控异常：{type(e).__name__}: {e}")
        with _lock:
            if not any(t["state"] != "done" for t in _tasks.values()):
                # 判定和清空线程引用在同一把锁里：之后登记的新任务会看到 _thread 为空并重新拉起线程
                _thread = None
                return
