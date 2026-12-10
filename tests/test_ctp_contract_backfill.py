"""合约表不全时的按需补查（整体合约查询被柜台流控丢了一部分的场景）。不连接任何前置，C++ 接口全部用假实现。

场景（实测）：登录后整体合约查询个别条目没应答，45 秒兜底放行后合约表里缺 au2702；
此后历史委托 / 成交回放、实时回报、持仓应答遇到 au2702 都会 KeyError，被静默丢弃，
监控账号的当日成交就丢了，空仓检查也会把「有持仓」误判成「空仓」。"""
import threading
import time

import pytest

from backend.core import ctp_service as cs


@pytest.fixture(scope="module")
def gw_cls():
    return cs._build_gateway_class()


@pytest.fixture
def g_module(gw_cls):
    from vnpy_ctp.gateway import ctp_gateway as g
    saved = dict(g.symbol_contract_map)
    g.symbol_contract_map.clear()
    yield g
    g.symbol_contract_map.clear()
    g.symbol_contract_map.update(saved)


@pytest.fixture(autouse=True)
def _fast(monkeypatch):
    monkeypatch.setattr(cs, "_CONTRACT_QUERY_WAIT", 0.5)
    monkeypatch.setattr(cs, "_CONTRACT_QUERY_TRIES", 3)
    monkeypatch.setattr(cs, "_CONTRACT_QUERY_INTERVAL", 0.05)


class FakeEvents:
    def put(self, *_a, **_k):
        pass


def make_api(gw_cls, g_module, known=("au2702",), reply=True, rc=0):
    """造一个不连前置的 TdApi。reqQryInstrument 被替换：reply=True 时单查 InstrumentID 就应答并登记合约。"""
    logs = []

    class GW:
        gateway_name = "CTP"
        position_synced = False
        today_stats = None

        def write_log(self, msg):
            logs.append(msg)

        def on_order(self, o):
            self.orders.append(o)

        def on_trade(self, t):
            self.trades.append(t)

        def on_contract(self, c):
            pass

        def on_position(self, p):
            pass

        def on_account(self, a):
            pass

        orders = []
        trades = []

    gw = GW()
    gw.orders, gw.trades = [], []
    api = gw_cls(FakeEvents(), "CTP").td_api.__class__(gw)
    api.contract_inited = True
    sent = []

    def fake_req(params, rid):
        sent.append((params, rid))
        if rc != 0:
            return rc
        sym = params.get("InstrumentID")
        if reply and sym in known:
            def respond():
                api.onRspQryInstrument(_inst(g_module, sym), {"ErrorID": 0}, rid, True)
            threading.Thread(target=respond, daemon=True).start()
        elif reply:
            threading.Thread(target=lambda: api.onRspQryInstrument(None, {"ErrorID": 0}, rid, True),
                             daemon=True).start()
        return 0

    api.reqQryInstrument = fake_req
    api.sent = sent
    api.logs = logs
    api.gw = gw
    return api


def _inst(g, sym):
    return {
        "InstrumentID": sym, "ExchangeID": "SHFE", "InstrumentName": sym, "ProductClass": g.THOST_FTDC_PC_Futures,
        "VolumeMultiple": 1000, "PriceTick": 0.02, "MinLimitOrderVolume": 1, "MaxLimitOrderVolume": 500,
        "ProductID": "au",
    }


def test_ensure_contracts_queries_only_missing(gw_cls, g_module):
    api = make_api(gw_cls, g_module)
    left = api.ensure_contracts(api._q_gen, {"au2702"})
    assert left == set()
    assert "au2702" in g_module.symbol_contract_map
    assert api.sent[0][0] == {"InstrumentID": "au2702"}

    api.sent.clear()
    assert api.ensure_contracts(api._q_gen, {"au2702"}) == set()
    assert api.sent == []       # 已经有了就不再查


def test_ensure_contracts_unknown_symbol_not_retried_forever(gw_cls, g_module):
    """柜台明确应答「没有这个合约」：只查一次，返回仍缺失，不把 12 次重试都耗光。"""
    api = make_api(gw_cls, g_module, known=())
    left = api.ensure_contracts(api._q_gen, {"zz9999"})
    assert left == {"zz9999"}
    assert len(api.sent) == 1


def test_ensure_contracts_retries_on_flow_control(gw_cls, g_module):
    api = make_api(gw_cls, g_module, rc=-2)
    left = api.ensure_contracts(api._q_gen, {"au2702"})
    assert left == {"au2702"}
    assert len(api.sent) == 3   # _CONTRACT_QUERY_TRIES


def test_ensure_contracts_stops_when_batch_invalidated(gw_cls, g_module):
    api = make_api(gw_cls, g_module, rc=-2)
    gen = api._q_gen
    api.invalidate_queries()
    assert api.ensure_contracts(gen, {"au2702"}) == {"au2702"}
    assert api.sent == []       # 会话已作废：绝不能再碰 C++ 接口


def test_single_query_reply_does_not_finish_bulk_load(gw_cls, g_module):
    """按需单查的应答（last）不能触发整体合约加载的收尾（_finish_instruments 只能由整体查询触发一次）。"""
    api = make_api(gw_cls, g_module)
    api._fut_finished = False
    api._q_sent_all = True
    api._q_pending.clear()
    finished = []
    api._finish_instruments = lambda: finished.append(1)
    api.ensure_contracts(api._q_gen, {"au2702"})
    assert finished == []


def test_missing_symbols(gw_cls, g_module):
    api = make_api(gw_cls, g_module)
    g_module.symbol_contract_map["rb2701"] = object()
    rows = [{"InstrumentID": "rb2701"}, {"InstrumentID": "au2702"}, {"InstrumentID": "au2702"}, {}]
    assert api.missing_symbols(rows) == {"au2702"}


def _order(sym, ref="1"):
    return {"InstrumentID": sym, "FrontID": 1, "SessionID": 2, "OrderRef": ref, "OrderStatus": "0",
            "OrderSubmitStatus": "3", "InsertDate": "20261210", "InsertTime": "10:00:00", "OrderPriceType": "2",
            "TimeCondition": "3", "VolumeCondition": "1", "Direction": "0", "CombOffsetFlag": "0",
            "LimitPrice": 1.0, "VolumeTotalOriginal": 1, "VolumeTraded": 1, "OrderSysID": "S" + ref,
            "StatusMsg": ""}


def test_realtime_order_with_unknown_contract_is_deferred_then_replayed(gw_cls, g_module):
    """实时委托回报遇到合约表里没有的合约：不丢，补查到合约后再处理。"""
    api = make_api(gw_cls, g_module)
    handled = []

    import vnpy_ctp.gateway.ctp_gateway as gmod
    orig = gmod.CtpTdApi.onRtnOrder
    gmod.CtpTdApi.onRtnOrder = lambda self, data: handled.append(data["InstrumentID"])
    try:
        api.onRtnOrder(_order("au2702"))
        deadline = time.time() + 3
        while not handled and time.time() < deadline:
            time.sleep(0.05)
    finally:
        gmod.CtpTdApi.onRtnOrder = orig
    assert handled == ["au2702"]
    assert "au2702" in g_module.symbol_contract_map


def test_realtime_order_dropped_with_log_when_contract_never_found(gw_cls, g_module):
    api = make_api(gw_cls, g_module, known=())
    handled = []
    import vnpy_ctp.gateway.ctp_gateway as gmod
    orig = gmod.CtpTdApi.onRtnOrder
    gmod.CtpTdApi.onRtnOrder = lambda self, data: handled.append(data)
    try:
        api.onRtnOrder(_order("zz9999"))
        deadline = time.time() + 3
        while not any("补查失败" in m for m in api.logs) and time.time() < deadline:
            time.sleep(0.05)
    finally:
        gmod.CtpTdApi.onRtnOrder = orig
    assert handled == []
    assert any("补查失败" in m for m in api.logs)


def test_known_contract_goes_straight_to_vnpy_handler(gw_cls, g_module):
    """合约已在表里：不走暂存，不发任何查询。"""
    api = make_api(gw_cls, g_module)
    g_module.symbol_contract_map["rb2701"] = object()
    import vnpy_ctp.gateway.ctp_gateway as gmod
    seen = []
    orig = gmod.CtpTdApi.onRtnOrder
    gmod.CtpTdApi.onRtnOrder = lambda self, data: seen.append(data["InstrumentID"])
    try:
        api.onRtnOrder(_order("rb2701"))
    finally:
        gmod.CtpTdApi.onRtnOrder = orig
    assert seen == ["rb2701"]
    assert api.sent == []


def test_replay_skips_missing_contract_without_keyerror(gw_cls, g_module):
    api = make_api(gw_cls, g_module)
    g_module.symbol_contract_map["rb2701"] = object()
    seen = []
    api._replay([{"InstrumentID": "rb2701"}, {"InstrumentID": "au2702"}], lambda d: seen.append(d["InstrumentID"]))
    assert seen == ["rb2701"]


def test_position_with_missing_contract_keeps_unsynced(gw_cls, g_module):
    """持仓应答里有合约表缺失的合约：不能标记「已同步」（否则空仓检查会把有持仓当空仓放行）。"""
    api = make_api(gw_cls, g_module, known=())
    pos = {"InstrumentID": "au2702", "PosiDirection": "2", "YdPosition": 0, "TodayPosition": 1, "Position": 1,
           "PositionProfit": 0, "PositionCost": 0, "ShortFrozen": 0, "LongFrozen": 0}
    api.onRspQryInvestorPosition(pos, {"ErrorID": 0}, 1, True)
    assert api.gateway.position_synced is False


def test_position_all_known_marks_synced(gw_cls, g_module):
    api = make_api(gw_cls, g_module)
    api.onRspQryInvestorPosition(None, {"ErrorID": 0}, 1, True)
    assert api.gateway.position_synced is True


def test_backfilling_reflects_deferred_state(gw_cls, g_module, monkeypatch):
    """有暂存回报在补查合约时，monitor_ready 要返回「加载中」，补查结束后恢复。"""
    api = make_api(gw_cls, g_module)

    class Eng:
        def get_gateway(self, _name):
            return type("G", (), {"td_api": api})()

    class S:
        engine = Eng()

    assert cs._backfilling(S()) is False
    with api._deferred_lock:
        api._deferred_running = True
    assert cs._backfilling(S()) is True
    with api._deferred_lock:
        api._deferred_running = False
    assert cs._backfilling(S()) is False


def test_redo_queries_resends_unanswered(gw_cls, g_module, monkeypatch):
    """兜底放行后：对没应答的整体查询低频重发，应答到了就停。"""
    monkeypatch.setattr(cs, "_QUERY_REDO_INTERVAL", 0.05)
    monkeypatch.setattr(cs, "_QUERY_REDO_ROUNDS", 3)
    api = make_api(gw_cls, g_module, reply=False)
    params = {"ExchangeID": "CZCE"}
    api._redo_queries(api._q_gen, [params])
    assert len(api.sent) >= 1
    assert all(p == params for p, _ in api.sent)
    assert len(api.sent) <= 3


# ---- 资金查询被柜台拒收时记录返回码（排查登录后权益迟迟不到的问题）----

def _account_api(gw_cls, g_module, rcs):
    api = make_api(gw_cls, g_module)
    calls = []
    codes = list(rcs)

    def fake(params, rid):
        calls.append(rid)
        return codes.pop(0) if codes else 0

    api.reqQryTradingAccount = fake
    api.calls = calls
    return api


def test_query_account_sends_once_and_never_retries(gw_cls, g_module):
    """与 vnpy 原版一致：每次调用只发一条，被拒收也不重试、不等待。"""
    api = _account_api(gw_cls, g_module, [-2])
    api.query_account()
    assert len(api.calls) == 1


def test_query_account_logs_reject_code(gw_cls, g_module):
    api = _account_api(gw_cls, g_module, [-3])
    api.query_account()
    assert any("返回码 -3" in m for m in api.logs)


def test_query_account_success_logs_nothing(gw_cls, g_module):
    api = _account_api(gw_cls, g_module, [0])
    api.query_account()
    assert api.logs == []


def test_query_account_reject_log_is_rate_limited(gw_cls, g_module, monkeypatch):
    """同一返回码在限频间隔内只记一条，不同返回码各记一条。"""
    monkeypatch.setattr(cs, "_ACCOUNT_REJECT_LOG_INTERVAL", 60)
    api = _account_api(gw_cls, g_module, [-2, -2, -2, -3])
    for _ in range(4):
        api.query_account()
    assert len(api.calls) == 4
    assert sum("返回码 -2" in m for m in api.logs) == 1
    assert sum("返回码 -3" in m for m in api.logs) == 1
