"""反网格跟单策略 + 策略开关的单元测试：python -m pytest tests/test_anti_grid.py -q

用假的 ctp_service，不依赖真实 CTP。直接驱动 AntiGrid._tick()，不依赖监控线程的真实时间。"""
import os
import sys
import time
import types
import datetime

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
from backend.core import anti_grid as ag  # noqa: E402
from backend.core import copy_trading as ct  # noqa: E402

VT = "rb2610.SHFE"


class FakeContract:
    def __init__(self, min_volume=1, max_volume=500, pricetick=1.0):
        self.min_volume = min_volume
        self.max_volume = max_volume
        self.pricetick = pricetick


class FakeCtp:
    def __init__(self):
        self.monitor_ok = True
        self.trade_ok = True
        self.contract = FakeContract()
        self.last = 4000.0                   # 最新价（None = 没行情）
        self.positions = {}                  # (vt, side) -> (volume, frozen)
        self.sent = []
        self.orders = {}
        self.cancelled = []
        self.fill = True                     # 下单是否立刻成交
        self.fill_price = None               # 真实成交价（None = 等于委托价）
        self.fills = {}                      # vt_orderid -> (成交均价, 手数)

    def my_fill_avg(self, ids):
        vol = sum(self.fills.get(i, (0, 0))[1] for i in ids)
        if vol <= 0:
            return None, 0
        return sum(self.fills[i][0] * self.fills[i][1] for i in ids if i in self.fills) / vol, vol

    def monitor_connected(self): return self.monitor_ok
    def is_connected(self): return self.trade_ok
    def monitor_ready(self): return (True, "") if self.monitor_ok else (False, "请先登录被监控账号")
    def my_ready(self): return (True, "") if self.trade_ok else (False, "当前交易账号未连接，无法跟单")
    def my_balance(self): return 1e5
    def monitor_balance(self): return 1e5
    def my_contract(self, vt): return self.contract
    def my_position_volume(self, vt, side): return self.positions.get((vt, side), (0, 0))[0]

    def my_available_close(self, vt, side):
        v, f = self.positions.get((vt, side), (0, 0))
        return max(v - f, 0)

    def last_price(self, vt):
        return (self.last, "") if self.last else (None, "行情尚未到达")

    def follow_price(self, vt, action, mode):
        if not self.last:
            return None, "行情尚未到达"
        if mode == "market":
            return (self.last + 100 if action in ("open_long", "close_short") else self.last - 100), ""
        return self.last, ""

    def send_limit_order(self, vt, action, price, volume):
        self.sent.append((vt, action, price, volume))
        oid = f"CTP.{len(self.sent)}"
        traded = volume if self.fill else 0
        self.orders[oid] = {"vt_orderid": oid, "active": not self.fill, "traded": traded,
                            "price": price, "status": "全部成交" if self.fill else "未成交"}
        side = "多" if action.endswith("long") else "空"
        if self.fill:
            self.fills[oid] = (self.fill_price if self.fill_price is not None else price, volume)
            v, f = self.positions.get((vt, side), (0, 0))
            self.positions[(vt, side)] = (v + volume, f) if action.startswith("open") else (max(v - volume, 0), f)
        return {"success": True, "message": "委托已提交", "vt_orderids": [oid]}

    def my_order(self, oid): return self.orders.get(oid)

    def my_cancel(self, oid):
        self.cancelled.append(oid)
        o = self.orders.get(oid)
        if o and o["active"]:
            o["active"] = False
            o["status"] = "已撤销"
        return True


@pytest.fixture(autouse=True)
def _isolate(monkeypatch, tmp_path):
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))


@pytest.fixture
def fake(monkeypatch):
    f = FakeCtp()
    for name in ("monitor_connected", "is_connected", "monitor_ready", "my_ready", "my_balance", "monitor_balance", "my_contract",
                 "my_position_volume", "my_available_close", "follow_price", "last_price",
                 "send_limit_order", "my_order", "my_cancel", "my_fill_avg"):
        monkeypatch.setattr(ct.ctp_service, name, getattr(f, name), raising=False)
    monkeypatch.setattr(ag, "ORDER_WAIT_SECONDS", 0.3)
    monkeypatch.setattr(ag, "CANCEL_WAIT_SECONDS", 0.3)
    # 记录本用例里创建的 AntiGrid，收尾时停掉它们的监控线程：停止跟单后线程会为持仓继续运行（产品设计），
    # 不停掉的话会泄漏到后面的用例里，继续向别的用例的假柜台下单、污染它们的断言
    created = []
    orig_init = ag.AntiGrid.__init__

    def tracking_init(self, *a, **kw):
        orig_init(self, *a, **kw)
        created.append(self)

    monkeypatch.setattr(ag.AntiGrid, "__init__", tracking_init)
    yield f
    for g in created:
        g._stop_evt.set()
        if g._thread and g._thread.is_alive():
            g._thread.join(3)


def sig(tid="T1", symbol="rb2610", offset="开", direction="多", volume=2, price=4000.0):
    return {"tid": tid, "vt_symbol": f"{symbol}.SHFE", "symbol": symbol, "offset": offset,
            "direction": direction, "price": price, "volume": volume,
            "recv": time.time(), "trade_ts": time.time()}


def test_stale_open_signal_is_dropped_by_anti_grid(fake):
    """登录后回放的历史成交（成交时间很早）不能开反网格轮次；新鲜信号照常开。"""
    g, logs, recs = make_grid(fake)
    old = sig(tid="OLD")
    old["trade_ts"] = time.time() - 3600
    g.on_signal(old, "open_long")
    assert fake.sent == []
    assert g.status() == []
    assert any("超过时限" in r.get("message", "") for r in recs)

    g.on_signal(sig(tid="NEW"), "open_long")
    assert len(fake.sent) == 1


def make_grid(fake):
    logs, recs = [], []
    g = ag.AntiGrid(ct.ctp_service, lambda m, level="info": logs.append((level, m)),
                    lambda **kw: recs.append(kw) or kw)
    g.params = dict(ag.DEFAULTS)
    g.accepting = True       # 等同引擎 start() 之后；不起监控线程，测试里手动调用 _tick() 驱动
    return g, logs, recs




# ----------------------------------------------------------------------------
# 纯函数
# ----------------------------------------------------------------------------

def test_stop_price_and_trigger():
    assert ag.stop_price(4000, 1, 1, 50) == 3950      # 多：均价下方
    assert ag.stop_price(4000, 1, -1, 50) == 4050     # 空：均价上方
    assert ag.add_trigger(4000, 1, 1, 30, 1) == 4030
    assert ag.add_trigger(4000, 1, 1, 30, 2) == 4060
    assert ag.add_trigger(4000, 0.2, -1, 30, 1) == pytest.approx(3994.0)


def _ts(s):
    return time.mktime(time.strptime(s, "%Y-%m-%d %H:%M:%S"))


def test_next_close_deadline_picks_next_session_end():
    # 开仓时刻 -> 对应的收盘截止时刻
    cases = {
        "2026-11-30 09:05:00": "2026-11-30 11:30:00",
        "2026-11-30 11:30:00": "2026-11-30 15:00:00",     # 恰好在 11:30 之后取下一个
        "2026-11-30 13:35:00": "2026-11-30 15:00:00",
        "2026-11-30 15:01:00": "2026-11-30 23:00:00",     # 15:00 之后只能等夜盘 23:00，不会拿已过去的 15:00
        "2026-11-30 21:05:00": "2026-11-30 23:00:00",
        "2026-11-30 23:30:00": "2026-12-01 11:30:00",     # 跨日
    }
    for opened, expect in cases.items():
        assert ag.next_close_deadline(_ts(opened)) == _ts(expect), opened


def test_close_deadline_is_stateful_not_minute_window(fake):
    """错过 11:30 那一分钟（监控线程被卡住）也必须补平：判断的是『现在 >= 截止时刻』。"""
    g, _, _ = make_grid(fake)
    g.on_signal(sig(), "open_long")
    r = list(g.rounds.values())[0]
    r.close_deadline = time.time() - 600                   # 截止时刻已过去 10 分钟
    g._tick()
    assert fake.sent[-1][1] == "close_long" and g.status() == []


def test_validate_params():
    assert ag.validate_params({})[0] == {"volume": 1, "step_ticks": 30, "stop_ticks": 50, "symbol_whitelist": []}
    assert ag.validate_params({"symbol_whitelist": "RB, ag"})[0]["symbol_whitelist"] == ["ag", "rb"]
    for bad in ({"volume": 0}, {"volume": 1.5}, {"step_ticks": 0}, {"stop_ticks": -1},
                {"step_ticks": "abc"}, {"stop_ticks": float("nan")}, {"volume": 10001}):
        assert ag.validate_params(bad)[1], bad


# ----------------------------------------------------------------------------
# 开仓
# ----------------------------------------------------------------------------

def test_follows_same_direction_not_reverse(fake):
    g, _, _ = make_grid(fake)
    g.on_signal(sig(direction="多"), "open_long")
    assert fake.sent == [(VT, "open_long", 4000.0, 1)]          # 对方开多 -> 我也开多
    g2, _, _ = make_grid(fake)
    fake.sent.clear()
    g2.on_signal(sig(tid="T2", direction="空"), "open_short")
    assert fake.sent == [(VT, "open_short", 4000.0, 1)]


def test_only_first_open_starts_round_later_signals_ignored(fake):
    g, _, _ = make_grid(fake)
    g.on_signal(sig(tid="A"), "open_long")
    g.on_signal(sig(tid="B"), "open_long")                  # 对方加仓：不理
    g.on_signal(sig(tid="C", offset="平", direction="空"), "close_long")   # 对方平仓：不理
    assert len(fake.sent) == 1


def test_volume_uses_own_setting_not_source_volume(fake):
    g, _, _ = make_grid(fake)
    g.params["volume"] = 3
    g.on_signal(sig(volume=10), "open_long")
    assert fake.sent[0][3] == 3


def test_skips_when_no_quote_and_never_guesses(fake):
    fake.last = None
    g, _, recs = make_grid(fake)
    g.on_signal(sig(), "open_long")
    assert fake.sent == []
    assert recs[-1]["status"] == "已跳过"


def test_whitelist_respected(fake):
    g, _, _ = make_grid(fake)
    g.params["symbol_whitelist"] = ["ag"]                        # 反网格自己的白名单
    g.on_signal(sig(symbol="rb2610"), "open_long")
    assert fake.sent == []
    g.on_signal(sig(tid="T2", symbol="ag2612"), "open_long")
    assert len(fake.sent) == 1


def test_unfilled_first_order_cancelled_no_round(fake):
    fake.fill = False
    g, _, recs = make_grid(fake)
    g.on_signal(sig(), "open_long")
    assert fake.cancelled == ["CTP.1"]
    assert g.status() == []
    # 之后对方再开仓还能重新触发一轮
    fake.fill = True
    g.on_signal(sig(tid="T2"), "open_long")
    assert len(g.status()) == 1


# ----------------------------------------------------------------------------
# 加仓
# ----------------------------------------------------------------------------

def test_adds_every_30_ticks_in_favourable_direction_long(fake):
    g, _, _ = make_grid(fake)
    g.on_signal(sig(), "open_long")                         # base = 4000
    fake.last = 4029
    g._tick()
    assert len(fake.sent) == 1                                   # 未到 30 跳
    fake.last = 4030
    g._tick()
    assert fake.sent[-1][:2] == (VT, "open_long") and len(fake.sent) == 2
    fake.last = 4059
    g._tick()
    assert len(fake.sent) == 2                                   # 第二级在 +60 跳
    fake.last = 4060
    g._tick()
    assert len(fake.sent) == 3
    assert g.status()[0]["volume"] == 3 and g.status()[0]["level"] == 2


def test_adds_for_short_when_price_falls(fake):
    g, _, _ = make_grid(fake)
    g.on_signal(sig(direction="空"), "open_short")
    fake.last = 4000 - 30
    g._tick()
    assert fake.sent[-1][:2] == (VT, "open_short")
    fake.last = 4000 + 10                                        # 不利方向不加仓
    n = len(fake.sent)
    g._tick()
    assert len(fake.sent) == n


def test_jump_across_multiple_levels_adds_each_level(fake):
    g, _, _ = make_grid(fake)
    g.on_signal(sig(), "open_long")
    fake.last = 4095                                             # 一口气走过 +30、+60、+90 三级
    g._tick()
    assert g.status()[0]["level"] == 3 and g.status()[0]["volume"] == 4


def test_failed_add_does_not_advance_level(fake):
    g, _, _ = make_grid(fake)
    g.on_signal(sig(), "open_long")
    fake.fill = False
    fake.last = 4030
    g._tick()
    assert g.status()[0]["level"] == 0 and g.status()[0]["volume"] == 1


# ----------------------------------------------------------------------------
# 止损
# ----------------------------------------------------------------------------

def test_stop_loss_long_closes_all(fake):
    g, _, _ = make_grid(fake)
    g.on_signal(sig(), "open_long")                         # 均价 4000，止损 3950
    fake.last = 3951
    g._tick()
    assert len(fake.sent) == 1
    fake.last = 3950
    g._tick()
    assert fake.sent[-1][1] == "close_long" and fake.sent[-1][3] == 1
    assert g.status() == []                                      # 本轮结束


def test_stop_loss_short(fake):
    g, _, _ = make_grid(fake)
    g.on_signal(sig(direction="空"), "open_short")
    fake.last = 4050
    g._tick()
    assert fake.sent[-1][1] == "close_short"


def test_stop_price_moves_with_average_after_add(fake):
    g, _, _ = make_grid(fake)
    g.on_signal(sig(), "open_long")
    fake.last = 4030
    g._tick()                                                    # 加仓后均价 4015，止损价 3965
    assert g.status()[0]["stop"] == pytest.approx(3965)
    fake.last = 3966
    g._tick()
    assert fake.sent[-1][1] != "close_long"
    fake.last = 3965
    g._tick()
    assert fake.sent[-1][1] == "close_long" and fake.sent[-1][3] == 2


def test_no_reopen_after_stop_until_new_source_open(fake):
    g, _, _ = make_grid(fake)
    g.on_signal(sig(tid="A"), "open_long")
    fake.last = 3940
    g._tick()
    n = len(fake.sent)
    fake.last = 4100
    g._tick()
    assert len(fake.sent) == n                                   # 止损后不会自己重开 / 加仓
    fake.last = 4000
    g.on_signal(sig(tid="B"), "open_long")                  # 对方新的开仓才开新一轮
    assert len(fake.sent) == n + 1


def test_no_quote_means_no_action(fake):
    g, _, _ = make_grid(fake)
    g.on_signal(sig(), "open_long")
    fake.last = None
    n = len(fake.sent)
    g._tick()
    assert len(fake.sent) == n


# ----------------------------------------------------------------------------
# 收盘平仓
# ----------------------------------------------------------------------------

@pytest.mark.parametrize("opened,expect_close", [
    ("2026-11-30 09:05:00", "2026-11-30 11:30:00"),
    ("2026-11-30 13:35:00", "2026-11-30 15:00:00"),
    ("2026-11-30 21:05:00", "2026-11-30 23:00:00"),
])
def test_close_at_each_session_end(fake, monkeypatch, opened, expect_close):
    """三个收盘时点各自触发全部平仓（用开仓时刻 + 当前时间模拟）。"""
    monkeypatch.setattr(ag.time, "time", lambda: _ts(opened))
    g, _, _ = make_grid(fake)
    g.on_signal(sig(), "open_long")
    fake.last = 4030
    g._tick()                                                    # 持 2 手，还没到收盘
    assert fake.sent[-1][1] == "open_long"
    r = list(g.rounds.values())[0]
    assert r.close_deadline == _ts(expect_close)
    monkeypatch.setattr(ag.time, "time", lambda: _ts(expect_close) + 2)
    g._tick()
    assert fake.sent[-1][1] == "close_long" and fake.sent[-1][3] == 2
    assert g.status() == []


def test_close_never_exceeds_available(fake):
    g, _, _ = make_grid(fake)
    g.on_signal(sig(), "open_long")
    fake.positions[(VT, "多")] = (1, 1)                           # 被冻结，可平 0
    list(g.rounds.values())[0].close_deadline = time.time() - 1
    n = len(fake.sent)
    g._tick()
    assert len(fake.sent) == n                                   # 绝不多平


def test_close_retries_when_price_missing(fake):
    g, _, _ = make_grid(fake)
    g.on_signal(sig(), "open_long")
    fake.last = None
    r = list(g.rounds.values())[0]
    g._close_all(r, "收盘平仓")
    assert r.phase == ag.PHASE_LIVE                              # 没平成：不能认为结束，下周期重试


# ----------------------------------------------------------------------------
# 评审问题的回归：停止保护 / 撤单竞态 / 暂停 / 真实成交价
# ----------------------------------------------------------------------------

def test_stop_keeps_managing_open_positions(fake):
    """停止跟单只是不再开新轮；已有持仓仍须能止损、收盘平仓，且重启不丢轮次。"""
    g, _, _ = make_grid(fake)
    g.start(g.params)
    g.on_signal(sig(), "open_long")
    g.stop()
    assert not g._stop_evt.is_set()                              # 监控线程保持运行
    g.on_signal(sig(tid="N"), "open_long")                  # 停止后的新信号不再开轮
    assert len(fake.sent) == 1
    fake.last = 3940                                             # 仍会触发止损
    g._tick()
    assert fake.sent[-1][1] == "close_long"
    g._stop_evt.set()


def test_stop_without_positions_stops_thread(fake):
    g, _, _ = make_grid(fake)
    g.start(g.params)
    g.stop()
    assert g._stop_evt.is_set()


def test_restart_keeps_unfinished_rounds(fake):
    g, _, _ = make_grid(fake)
    g.start(g.params)
    g.on_signal(sig(), "open_long")
    g.stop()
    g.start(g.params)                                            # 持仓还在，重启不能把它清掉
    assert len(g.status()) == 1
    g._stop_evt.set()


def test_cancel_race_late_fill_is_recorded(fake, monkeypatch):
    """首单超时撤单后，撤单确认前其实又成交了：必须等委托真正结束再读成交量，不能漏记。"""
    monkeypatch.setattr(ag, "ORDER_WAIT_SECONDS", 0.2)
    monkeypatch.setattr(ag, "CANCEL_WAIT_SECONDS", 2.0)

    def send(vt, action, price, volume):
        fake.sent.append((vt, action, price, volume))
        fake.orders["CTP.R"] = {"vt_orderid": "CTP.R", "active": True, "traded": 0, "price": price, "status": "未成交"}
        return {"success": True, "message": "ok", "vt_orderids": ["CTP.R"]}

    def cancel(oid):
        fake.cancelled.append(oid)
        # 撤单请求发出后，委托在柜台确认撤销前先成交了
        fake.orders[oid].update(active=False, traded=1, status="全部成交")
        return True
    monkeypatch.setattr(ct.ctp_service, "send_limit_order", send)
    monkeypatch.setattr(ct.ctp_service, "my_cancel", cancel)
    g, _, _ = make_grid(fake)
    g.on_signal(sig(), "open_long")
    assert len(g.status()) == 1 and g.status()[0]["volume"] == 1   # 晚到的成交被记入，有人管理


def test_unsettled_order_is_not_treated_as_unfilled(fake, monkeypatch):
    """撤单后委托仍未结束：不能断定没成交，要报警让人核对，而不是静默当作没开仓。"""
    monkeypatch.setattr(ag, "ORDER_WAIT_SECONDS", 0.1)
    monkeypatch.setattr(ag, "CANCEL_WAIT_SECONDS", 0.2)

    def send(vt, action, price, volume):
        fake.orders["CTP.U"] = {"vt_orderid": "CTP.U", "active": True, "traded": 0, "price": price, "status": "未成交"}
        return {"success": True, "message": "ok", "vt_orderids": ["CTP.U"]}
    monkeypatch.setattr(ct.ctp_service, "send_limit_order", send)
    monkeypatch.setattr(ct.ctp_service, "my_cancel", lambda oid: True)   # 撤单一直没确认
    g, logs, recs = make_grid(fake)
    g.on_signal(sig(), "open_long")
    assert any("未能确认" in m for _, m in logs)
    assert recs[-1]["status"] == "失败"


def test_paused_blocks_add_but_not_stop(fake):
    g, _, _ = make_grid(fake)
    g.paused = lambda: "被监控账号连接已断开"
    g.on_signal(sig(), "open_long")
    fake.last = 4030
    n = len(fake.sent)
    g._tick()
    assert len(fake.sent) == n                                   # 暂停：不加仓
    fake.last = 3940
    g._tick()
    assert fake.sent[-1][1] == "close_long"                      # 但止损仍然执行


def test_uses_real_fill_price_for_base_and_stop(fake):
    """成交价比委托价更优时，首单价 / 均价 / 止损价都应以真实成交为准。"""
    fake.fill_price = 3998.0                                     # 委托 4000，实际 3998 成交
    g, _, _ = make_grid(fake)
    g.on_signal(sig(), "open_long")
    st = g.status()[0]
    assert st["base"] == 3998.0 and st["avg"] == 3998.0 and st["stop"] == 3948.0
    fake.last = 3998 + 30                                        # 加仓触发价基于真实首单价
    g._tick()
    assert g.status()[0]["level"] == 1


# ----------------------------------------------------------------------------
# 策略开关（引擎层）
# ----------------------------------------------------------------------------

def src_trade(tid="T1", symbol="rb2610", offset="开", direction="多", volume=2, price=4000.0):
    return types.SimpleNamespace(
        vt_tradeid=tid, tradeid=tid, vt_orderid="SRC.1", vt_symbol=f"{symbol}.SHFE", symbol=symbol,
        offset=types.SimpleNamespace(value=offset), direction=types.SimpleNamespace(value=direction),
        price=price, volume=volume, datetime=datetime.datetime.now())


def engine(fake, reverse=True, anti_grid=False, rev=None, grid=None):
    """按新的「每策略独立配置」结构启动引擎。rev / grid 是各策略自己的参数。"""
    e = ct.CopyEngine()
    cfg = {"strategies": {
        "reverse": {"enabled": reverse, "size_mode": "multiple", "multiplier": 1, **(rev or {})},
        "anti_grid": {"enabled": anti_grid, **(grid or {})},
    }}
    res = e.start(cfg)
    assert res["success"], res
    return e


def feed(e, **kw):
    e.on_source_trade(None, src_trade(**kw))
    end = time.time() + 3
    while time.time() < end:
        if e._q.empty():
            time.sleep(0.2)
            return
        time.sleep(0.02)


def enabled_of(cfg):
    return {sid: s["enabled"] for sid, s in cfg["strategies"].items()}


def test_default_config_reverse_on_anti_grid_off():
    cfg, err = ct.validate_config({})
    assert not err
    assert enabled_of(cfg) == {"reverse": True, "anti_grid": False}


def test_default_config_not_shared_between_calls():
    a = ct.default_config()
    a["strategies"]["reverse"]["enabled"] = False
    a["strategies"]["reverse"]["symbol_whitelist"].append("rb")
    b = ct.default_config()
    assert b["strategies"]["reverse"]["enabled"] is True
    assert b["strategies"]["reverse"]["symbol_whitelist"] == []
    assert ct.DEFAULT_CONFIG["strategies"]["reverse"]["enabled"] is True


def test_validate_strategies():
    assert ct.validate_config({"strategies": "x"})[1]
    assert ct.validate_config({"strategies": {"reverse": "yes"}})[1]
    assert ct.validate_config({"strategies": {"reverse": {"enabled": "yes"}}})[1]
    assert "反网格" in ct.validate_config({"strategies": {"anti_grid": {"volume": 0}}})[1]   # 报错带上是哪个策略
    cfg, err = ct.validate_config({"strategies": {"anti_grid": {"enabled": True}, "unknown": {"enabled": True}}})
    assert not err and enabled_of(cfg) == {"reverse": True, "anti_grid": True}   # 未知策略丢弃，缺省补默认
    assert "unknown" not in cfg["strategies"]


def test_each_strategy_validated_with_its_own_rules():
    """反向跟单的参数不会影响反网格校验，反之亦然（互不共用）。"""
    cfg, err = ct.validate_config({"strategies": {
        "reverse": {"multiplier": 2.5, "follow_timeout": 90},
        "anti_grid": {"volume": 3, "step_ticks": 20, "stop_ticks": 40}}})
    assert not err
    assert cfg["strategies"]["reverse"]["multiplier"] == 2.5
    assert cfg["strategies"]["anti_grid"]["volume"] == 3
    assert "multiplier" not in cfg["strategies"]["anti_grid"]          # 反网格里没有反向跟单的参数
    assert "step_ticks" not in cfg["strategies"]["reverse"]            # 反向跟单里也没有反网格的参数
    # 反网格非法值不会被反向跟单的范围规则放过（反向时限 30~300，与反网格无关）
    assert ct.validate_config({"strategies": {"anti_grid": {"step_ticks": 0}}})[1]


def test_start_requires_one_strategy(fake):
    e = ct.CopyEngine()
    res = e.start({"strategies": {"reverse": {"enabled": False}, "anti_grid": {"enabled": False}}})
    assert not res["success"] and "至少开启一个策略" in res["message"]


def test_only_reverse_on(fake):
    e = engine(fake, reverse=True, anti_grid=False)
    feed(e)
    assert [s[1] for s in fake.sent] == ["open_short"]
    e.stop()


def test_only_anti_grid_on(fake):
    e = engine(fake, reverse=False, anti_grid=True)
    feed(e)
    assert [s[1] for s in fake.sent] == ["open_long"]            # 同方向，不会出现反向单
    e.stop()


def test_both_on_each_places_its_own_order(fake):
    e = engine(fake, reverse=True, anti_grid=True)
    feed(e)
    assert sorted(s[1] for s in fake.sent) == ["open_long", "open_short"]
    e.stop()


def test_each_strategy_uses_its_own_volume_and_whitelist(fake):
    """反向跟单固定 2 手、白名单 rb；反网格固定 3 手、白名单 ag：各用各的，互不影响。"""
    e = engine(fake, reverse=True, anti_grid=True,
               rev={"size_mode": "fixed", "fixed_volume": 2, "symbol_whitelist": "rb"},
               grid={"volume": 3, "symbol_whitelist": "ag"})
    feed(e, tid="A", symbol="rb2610")                            # 只有反向跟单的白名单包含 rb
    assert [(s[1], s[3]) for s in fake.sent] == [("open_short", 2)]
    fake.sent.clear()
    feed(e, tid="B", symbol="ag2612")                            # 只有反网格的白名单包含 ag
    assert [(s[1], s[3]) for s in fake.sent] == [("open_long", 3)]
    e.stop()


def test_reverse_close_does_not_eat_anti_grid_position(fake):
    """两策略同开：对方平仓时，反向跟单只能平自己的仓位，不能把反网格那 1 手平掉。"""
    e = engine(fake, reverse=True, anti_grid=True)
    feed(e, tid="O1", offset="开", direction="多", volume=1)      # 反向开空 1 手；反网格开多 1 手
    time.sleep(0.8)
    assert fake.positions[(VT, "多")][0] == 1 and fake.positions[(VT, "空")][0] == 1
    n = len(fake.sent)
    # 对方买入平空 -> 反向跟单的动作是卖出平多；我方多单全是反网格的，必须不动
    feed(e, tid="C1", offset="平", direction="多", volume=1)
    assert len(fake.sent) == n
    assert fake.positions[(VT, "多")][0] == 1
    e.stop()


def test_strategy_switch_cannot_change_while_running(fake):
    e = engine(fake, reverse=True, anti_grid=False)
    res = e.update_config({"strategies": {"reverse": {"enabled": True}, "anti_grid": {"enabled": True}}})
    assert not res["success"] and "停止" in res["message"]
    # 各策略自己的参数运行中仍可改
    assert e.update_config({"strategies": {"reverse": {"enabled": True, "multiplier": 2}}})["success"]
    assert e.config["strategies"]["reverse"]["multiplier"] == 2
    e.stop()


def test_anti_grid_params_update_while_running_apply_to_new_rounds(fake):
    e = engine(fake, reverse=False, anti_grid=True, grid={"volume": 1})
    feed(e, tid="A", symbol="rb2610")
    assert fake.sent[-1][3] == 1
    assert e.update_config({"strategies": {"reverse": {"enabled": False},
                                           "anti_grid": {"enabled": True, "volume": 4}}})["success"]
    feed(e, tid="B", symbol="ag2612")                            # 新开的一轮用新参数
    assert fake.sent[-1][3] == 4
    e.stop()


def test_strategies_persist_across_restart(fake):
    e = engine(fake, reverse=False, anti_grid=True,
               rev={"multiplier": 3, "symbol_whitelist": "rb"},
               grid={"volume": 2, "step_ticks": 20, "stop_ticks": 40, "symbol_whitelist": "ag,cu"})
    e.stop()
    e2 = ct.CopyEngine()
    e2.load_saved_config()
    assert enabled_of(e2.config) == {"reverse": False, "anti_grid": True}
    g = e2.config["strategies"]["anti_grid"]
    assert (g["volume"], g["step_ticks"], g["stop_ticks"]) == (2, 20, 40)
    assert g["symbol_whitelist"] == ["ag", "cu"]
    r = e2.config["strategies"]["reverse"]
    assert r["multiplier"] == 3 and r["symbol_whitelist"] == ["rb"]       # 两份白名单各自保存


def test_old_config_file_without_strategies_keeps_reverse_on(fake, tmp_path):
    """升级兼容：旧版本保存的扁平配置，升级后迁移到反向跟单，仍是反向跟单开、反网格关。"""
    os_path = ct.config_path()
    os.makedirs(os.path.dirname(os_path), exist_ok=True)
    with open(os_path, "w", encoding="utf-8") as f:
        f.write('{"multiplier": 2, "size_mode": "multiple", "symbol_whitelist": ["rb"]}')
    cfg = ct.load_config()
    assert enabled_of(cfg) == {"reverse": True, "anti_grid": False}
    assert cfg["strategies"]["reverse"]["multiplier"] == 2
    assert cfg["strategies"]["reverse"]["symbol_whitelist"] == ["rb"]
    assert cfg["strategies"]["anti_grid"]["symbol_whitelist"] == []       # 旧白名单只归反向跟单


def test_transitional_bool_strategies_config_is_migrated(fake):
    """上一个过渡版本保存的 {strategies: {id: bool}} 也能读：开关保留，参数用默认。"""
    cfg, err = ct.validate_config({"strategies": {"reverse": False, "anti_grid": True}, "multiplier": 2})
    assert not err
    assert enabled_of(cfg) == {"reverse": False, "anti_grid": True}


def test_status_exposes_strategies(fake):
    e = engine(fake, reverse=False, anti_grid=True)
    st = e.status()
    assert {s["id"]: s["enabled"] for s in st["strategies"]} == {"reverse": False, "anti_grid": True}
    assert "volume" in st["config"]["strategies"]["anti_grid"]
    e.stop()

# ----------------------------------------------------------------------------
# 资金不足：限次重试后暂停加仓 / 停止跟单只停开新轮、持仓继续由止损 / 收盘管理
# ----------------------------------------------------------------------------


def test_add_failures_pause_adding_after_limit(fake, monkeypatch):
    """加仓连续失败（如资金不足被拒）达到上限后，本轮不再发加仓单，只记一条日志；止损仍可用。"""
    monkeypatch.setattr(ag, "ADD_RETRY_SECONDS", 0)          # 测试里不等退避间隔
    g, logs, _ = make_grid(fake)
    g.on_signal(sig(), "open_long")
    sent_before = len(fake.sent)
    fake.fill = False                                         # 之后的加仓单都不成交（等同被拒 / 撤单）
    fake.last = 4000 + 30                                     # 到达第 1 次加仓触发价
    for _ in range(ag.ADD_FAIL_LIMIT + 5):
        g._tick()
    adds = [s for s in fake.sent[sent_before:] if s[1] == "open_long"]
    assert len(adds) == ag.ADD_FAIL_LIMIT                     # 只尝试了上限次数，之后不再发单
    assert sum("已暂停本轮后续加仓" in m for _, m in logs) == 1
    assert g.status()[0]["add_paused"] is True
    fake.fill = True
    fake.last = 3900                                          # 暂停加仓不影响止损
    g._tick()
    assert fake.sent[-1][1] == "close_long"


def test_add_retry_is_backed_off(fake, monkeypatch):
    """失败后在退避间隔内不重复发单（避免每秒刷一笔必败委托）。"""
    monkeypatch.setattr(ag, "ADD_RETRY_SECONDS", 60)
    g, _, _ = make_grid(fake)
    g.on_signal(sig(), "open_long")
    sent_before = len(fake.sent)
    fake.fill = False
    fake.last = 4030
    for _ in range(5):
        g._tick()
    assert len([s for s in fake.sent[sent_before:] if s[1] == "open_long"]) == 1


def test_stop_only_stops_new_rounds_and_keeps_managing(fake):
    """停止跟单：不再开新轮、也不平仓；已有持仓仍按止损管理，平仓后监控线程自行退出。"""
    g, _, _ = make_grid(fake)
    g.start(g.params)
    g.on_signal(sig(), "open_long")
    sent = len(fake.sent)
    g.stop()
    assert len(fake.sent) == sent                       # 停止本身不下任何单（不平仓）
    assert len(g.status()) == 1 and g.status()[0]["volume"] > 0
    assert not g._stop_evt.is_set()                     # 监控线程继续运行
    g.on_signal(sig(tid="N"), "open_long")              # 停止后的新信号不再开轮
    assert len(fake.sent) == sent
    fake.last = 3900                                    # 触及止损：照常平仓，轮次结束
    g._tick()
    assert fake.sent[-1][1] == "close_long"
    assert g.status() == []
    g._stop_evt.set()


def test_stop_route_needs_no_password(fake, monkeypatch):
    """停止接口不再要求密码，直接调用引擎的普通停止。"""
    from backend.app import app
    calls = []
    monkeypatch.setattr(ct.engine, "stop", lambda reason="用户停止":
                        calls.append(reason) or {"success": True, "message": "跟单已停止"})
    r = app.test_client().post("/api/monitor/stop", json={}).get_json()
    assert r["success"] is True and calls == ["用户停止"]
