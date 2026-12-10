"""量化监控跟单引擎的单元测试：python -m pytest tests/test_copy_trading.py -q

用 FakeCtp 替换 ctp_service，不依赖真实 CTP / 网络，覆盖：
手数计算、开平分类、配置校验、品种白名单 / 信号延迟、平仓防多平、去重、基线过滤、下单与撤单。"""
import os
import sys
import threading
import time
import types
import datetime

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
from backend.core import copy_trading as ct  # noqa: E402


# ----------------------------------------------------------------------------
# 假的 ctp_service
# ----------------------------------------------------------------------------

class FakeContract:
    def __init__(self, min_volume=1, max_volume=500, pricetick=1.0):
        self.min_volume = min_volume
        self.max_volume = max_volume
        self.pricetick = pricetick


class FakeCtp:
    def __init__(self):
        self.monitor_ok = True
        self.trade_ok = True
        self.data_ready = True           # 监控账号权益 / 合约 / 当日历史成交是否加载完
        self.position_synced = True      # 交易账号持仓是否已从柜台返回（没返回时不能确认空仓）
        self.my_bal = 100000.0
        self.src_bal = 100000.0
        self.contract = FakeContract()
        self.positions = {}              # (vt_symbol, side) -> (volume, frozen)
        self.price = (3500.0, "")
        self.sent = []                   # send_limit_order 调用记录
        self.send_result = None          # 覆盖返回值
        self.orders = {}                 # vt_orderid -> dict
        self.cancelled = []
        self.close_pnl = 123.45          # my_close_pnl 的返回值（None = 算不出来；Exception 实例 = 抛出）
        self.pnl_asked = []              # my_close_pnl 被问过的委托号列表

    # 连接状态
    def monitor_connected(self): return self.monitor_ok
    def is_connected(self): return self.trade_ok
    def monitor_ready(self):
        if not self.monitor_ok:
            return False, "请先登录被监控账号"
        return (True, "") if self.data_ready else (False, "被监控账号信息尚未加载完成，请稍后重试")
    def my_ready(self): return (True, "") if self.trade_ok else (False, "当前交易账号未连接，无法跟单")
    def my_open_positions(self):
        if not self.position_synced:
            return None, "当前交易账号持仓数据加载中，请稍候再试"
        return [{"symbol": vt.split(".")[0], "direction": side, "volume": v}
                for (vt, side), (v, _f) in self.positions.items() if v], ""
    def my_balance(self): return self.my_bal
    def monitor_balance(self): return self.src_bal
    def my_contract(self, vt): return self.contract

    def my_position_volume(self, vt, side): return self.positions.get((vt, side), (0, 0))[0]
    def my_available_close(self, vt, side):
        v, f = self.positions.get((vt, side), (0, 0))
        return max(v - f, 0)
    def follow_price(self, vt, action, mode): return self.price

    def send_limit_order(self, vt, action, price, volume):
        self.sent.append((vt, action, price, volume))
        if self.send_result is not None:
            return self.send_result
        oid = f"CTP.{len(self.sent)}"
        self.orders[oid] = {"vt_orderid": oid, "active": False, "traded": volume, "status": "全部成交"}
        return {"success": True, "message": "委托已提交", "vt_orderids": [oid], "orders": []}

    def my_close_pnl(self, oids):
        self.pnl_asked.append(list(oids))
        if isinstance(self.close_pnl, Exception):
            raise self.close_pnl
        return self.close_pnl

    def my_order(self, oid): return self.orders.get(oid)
    def my_cancel(self, oid):
        self.cancelled.append(oid)
        o = self.orders.get(oid)
        if o and o["active"]:
            o["active"] = False
            o["status"] = "已撤销"
        return True


@pytest.fixture(autouse=True)
def _isolate_config_dir(monkeypatch, tmp_path):
    """start() / update_config() 会把配置写到本地：一律指向临时目录，绝不碰真实的 %LOCALAPPDATA%。"""
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))


@pytest.fixture
def fake(monkeypatch):
    f = FakeCtp()
    for name in ("monitor_connected", "is_connected", "monitor_ready", "my_ready", "my_open_positions",
                 "my_balance", "monitor_balance", "my_contract",
                 "my_position_volume", "my_available_close", "follow_price",
                 "send_limit_order", "my_order", "my_cancel", "my_close_pnl"):
        monkeypatch.setattr(ct.ctp_service, name, getattr(f, name))
    return f


def make_engine(fake, **overrides):
    e = ct.CopyEngine()
    params = {"size_mode": "multiple", "multiplier": 1}
    params.update(overrides)              # overrides 都是反向跟单自己的参数
    # 启动要求交易账号空仓。很多用例要「启动后我方已持有仓位」才能测平仓：
    # 启动那一刻先把预置持仓挪开，启动成功再放回去（相当于启动后才开出的仓位）
    preset, fake.positions = fake.positions, {}
    try:
        res = e.start({"strategies": {"reverse": params}})
    finally:
        fake.positions = preset
    assert res["success"], res
    return e


def trade(tid="T1", symbol="rb2610", offset="开", direction="多", volume=2, price=3500.0, ts=None):
    off = types.SimpleNamespace(value=offset)
    dr = types.SimpleNamespace(value=direction)
    return types.SimpleNamespace(
        vt_tradeid=tid, tradeid=tid, vt_orderid="SRC.1", vt_symbol=f"{symbol}.SHFE", symbol=symbol,
        offset=off, direction=dr, price=price, volume=volume,
        datetime=ts if ts is not None else datetime.datetime.now())


def wait_processed(e, timeout=5.0):
    """等队列里的信号被工作线程【处理完】（不只是被取走）。

    以前用「队列空了就睡 0.15 秒」：队列空只代表信号被取走，_handle 可能还在跑（要写库、下单），
    机器稍慢就会在记录还没生成时往下断言，表现为整套偶发 IndexError。_q.join() 等的是 task_done，是确定的。"""
    done = threading.Event()
    threading.Thread(target=lambda: (e._q.join(), done.set()), daemon=True).start()
    done.wait(timeout)


def feed(e, **kw):
    """送入一笔源成交并等工作线程处理完。"""
    e.on_source_trade(None, trade(**kw))
    wait_processed(e)


# ----------------------------------------------------------------------------
# 纯函数
# ----------------------------------------------------------------------------

def test_classify():
    assert ct.classify("开", "多") == "open_long"
    assert ct.classify("开", "空") == "open_short"
    assert ct.classify("平", "多") == "close_short"      # 买入平仓 = 平空
    assert ct.classify("平今", "空") == "close_long"     # 卖出平仓 = 平多
    assert ct.classify("平昨", "空") == "close_long"
    assert ct.classify("", "多") is None
    assert ct.classify("未知", "多") is None


def test_reverse_action_mapping():
    assert ct.REVERSE_ACTION == {
        "open_long": "open_short", "open_short": "open_long",
        "close_long": "close_short", "close_short": "close_long",
    }


def test_reverse_open_price():
    # 对方开多@4000 -> 我开空，上方 2 跳
    assert ct.reverse_open_price("open_long", 4000, 1, 2) == (4002, "")
    # 对方开空@4000 -> 我开多，下方 2 跳
    assert ct.reverse_open_price("open_short", 4000, 1, 2) == (3998, "")
    # 小数最小变动价位，且无浮点尾巴
    assert ct.reverse_open_price("open_long", 7187.4, 0.2, 2) == (7187.8, "")
    assert ct.reverse_open_price("open_short", 7187.4, 0.2, 2) == (7187.0, "")
    # 0 跳 = 就在对方成交价
    assert ct.reverse_open_price("open_long", 4000, 1, 0) == (4000, "")
    # 非法输入
    assert ct.reverse_open_price("open_long", 4000, 0, 2)[0] is None
    assert ct.reverse_open_price("open_long", 0, 1, 2)[0] is None
    assert ct.reverse_open_price("open_short", 1, 1, 5)[0] is None      # 价格被减到 <= 0


def test_compute_volume_modes():
    cfg = ct.default_config()["strategies"]["reverse"]
    cfg.update(size_mode="fixed", fixed_volume=3)
    assert ct.compute_volume(cfg, 10)[0] == 3

    cfg.update(size_mode="multiple", multiplier=0.5)
    assert ct.compute_volume(cfg, 4)[0] == 2


def test_compute_volume_remainder_accumulates():
    cfg = ct.default_config()["strategies"]["reverse"]
    cfg.update(size_mode="multiple", multiplier=0.4)
    rem, total = 0.0, 0
    for _ in range(5):                      # 5 笔 × 1 手 × 0.4 = 2.0 手
        v, rem, _ = ct.compute_volume(cfg, 1, rem)
        total += v
    assert total == 2                       # 余量累积，没有被系统性丢掉


def rev_cfg(**kw):
    """构造只含反向跟单参数的新结构配置。"""
    return {"strategies": {"reverse": kw}}


def rev_of(cfg):
    return cfg["strategies"]["reverse"]


def test_validate_config():
    assert ct.validate_config({})[1] == ""
    assert ct.validate_config(rev_cfg(size_mode="x"))[1]
    assert ct.validate_config(rev_cfg(size_mode="ratio"))[1]          # 资金比例模式已移除
    assert ct.validate_config(rev_cfg(multiplier=0))[1]
    assert ct.validate_config(rev_cfg(multiplier=-1))[1]
    assert ct.validate_config(rev_cfg(multiplier=float("nan")))[1]
    assert ct.validate_config(rev_cfg(multiplier="abc"))[1]
    assert ct.validate_config(rev_cfg(fixed_volume=1.5))[1]
    # 开仓偏移跳数：0~100 的整数，默认 2
    assert rev_of(ct.validate_config({})[0])["price_offset_ticks"] == 2
    for ok in (0, 1, 2, 100, "3"):
        assert ct.validate_config(rev_cfg(price_offset_ticks=ok))[1] == ""
    for bad in (-1, 101, 1.5, "abc", float("nan")):
        assert ct.validate_config(rev_cfg(price_offset_ticks=bad))[1], bad
    assert "price_mode" not in rev_of(ct.validate_config(rev_cfg(price_mode="last"))[0])    # 旧字段被忽略
    # 开仓时限已取消（开仓单一直挂着，信号有效期是固定常量）：旧配置里的 follow_timeout 不报错、也不保留
    assert "follow_timeout" not in rev_of(ct.validate_config({})[0])
    for v in (30, 60, 300, 0, -1, "abc"):
        cfg2, err2 = ct.validate_config(rev_cfg(follow_timeout=v))
        assert err2 == "" and "follow_timeout" not in rev_of(cfg2), v
    cfg, _ = ct.validate_config(rev_cfg(symbol_whitelist="RB, ag，  cu"))
    assert rev_of(cfg)["symbol_whitelist"] == ["ag", "cu", "rb"]
    assert "simulate" not in rev_of(ct.validate_config(rev_cfg(simulate=True))[0])   # 模拟模式已移除，旧字段被忽略


def test_legacy_flat_config_migrates_into_reverse():
    """升级兼容：旧版扁平配置里的参数原本只属于反向跟单，迁移后落在 strategies.reverse，反向开。"""
    cfg, err = ct.validate_config({"multiplier": 2, "size_mode": "fixed", "fixed_volume": 3,
                                   "price_offset_ticks": 5, "follow_timeout": 120, "symbol_whitelist": "rb,ag"})
    assert not err
    r = rev_of(cfg)
    assert (r["multiplier"], r["size_mode"], r["fixed_volume"]) == (2, "fixed", 3)
    assert (r["price_offset_ticks"], r["symbol_whitelist"]) == (5, ["ag", "rb"])
    assert "follow_timeout" not in r                      # 旧版的开仓时限迁移时丢弃
    assert r["enabled"] is True
    assert set(cfg["strategies"]) == {"reverse"}


def test_removed_anti_grid_strategy_config_is_dropped():
    """反网格策略已移除：旧版本保存的配置里还带着 anti_grid（对象形式或过渡版本的 bool 形式），读取时静默丢弃，
    不报错、不影响反向跟单的配置。"""
    cfg, err = ct.validate_config({"strategies": {
        "reverse": {"multiplier": 2.5}, "anti_grid": {"enabled": True, "volume": 3, "step_ticks": 20}}})
    assert not err
    assert set(cfg["strategies"]) == {"reverse"}
    assert rev_of(cfg)["multiplier"] == 2.5
    cfg, err = ct.validate_config({"strategies": {"reverse": False, "anti_grid": True}})   # 过渡版本的 {id: bool}
    assert not err and set(cfg["strategies"]) == {"reverse"} and rev_of(cfg)["enabled"] is False
    cfg, err = ct.validate_config({"strategies": {"anti_grid": {"enabled": True}}})        # 只剩反网格：反向跟单补默认
    assert not err and rev_of(cfg)["enabled"] is True


def test_normalize_whitelist():
    assert ct.normalize_whitelist("RB, ag，  cu") == ["ag", "cu", "rb"]
    assert ct.normalize_whitelist(["RB", " ag ", "", "rb"]) == ["ag", "rb"]
    assert ct.normalize_whitelist(None) == [] and ct.normalize_whitelist("") == []


# ---- 策略框架：默认值 / 校验 / 开关 ----

def test_default_config_reverse_on():
    cfg, err = ct.validate_config({})
    assert not err
    assert {sid: s["enabled"] for sid, s in cfg["strategies"].items()} == {"reverse": True}


def test_default_config_not_shared_between_calls():
    a = ct.default_config()
    a["strategies"]["reverse"]["enabled"] = False
    a["strategies"]["reverse"]["symbol_whitelist"].append("rb")
    b = ct.default_config()
    assert b["strategies"]["reverse"]["enabled"] is True
    assert b["strategies"]["reverse"]["symbol_whitelist"] == []
    assert ct.DEFAULT_CONFIG["strategies"]["reverse"]["enabled"] is True


def test_validate_strategies_format():
    assert ct.validate_config({"strategies": "x"})[1]
    assert ct.validate_config({"strategies": {"reverse": "yes"}})[1]
    assert ct.validate_config({"strategies": {"reverse": {"enabled": "yes"}}})[1]
    assert "条件跟单" in ct.validate_config({"strategies": {"reverse": {"multiplier": 0}}})[1]   # 报错带上是哪个策略
    cfg, err = ct.validate_config({"strategies": {"unknown": {"enabled": True}}})
    assert not err and set(cfg["strategies"]) == {"reverse"}        # 未知策略丢弃，缺省补默认


def test_start_requires_one_strategy(fake):
    e = ct.CopyEngine()
    res = e.start({"strategies": {"reverse": {"enabled": False}}})
    assert not res["success"] and "至少开启一个策略" in res["message"]
    assert not e.running


def test_strategy_switch_cannot_change_while_running(fake):
    e = make_engine(fake)
    res = e.update_config({"strategies": {"reverse": {"enabled": False}}})
    assert not res["success"] and "停止" in res["message"]
    # 策略自己的参数运行中仍可改
    assert e.update_config({"strategies": {"reverse": {"enabled": True, "multiplier": 2}}})["success"]
    assert e.config["strategies"]["reverse"]["multiplier"] == 2
    e.stop()


def test_status_exposes_strategies_and_has_no_anti_grid(fake):
    e = make_engine(fake)
    st = e.status()
    assert {s["id"]: s["enabled"] for s in st["strategies"]} == {"reverse": True}
    assert "multiplier" in st["config"]["strategies"]["reverse"]
    assert "anti_grid_rounds" not in st                              # 反网格已移除，状态里不再有这个字段
    e.stop()


def test_reverse_close_caps_at_available_position(fake):
    """反向跟单平仓只平我方实际可平的手数：持空 3 手、其中 1 手被挂单冻结，固定要平 5 手 -> 实际只平 2 手。
    （反网格移除后不再有「被别的策略占用」的持仓，可平手数就是账户里的可平手数。）"""
    fake.positions[("rb2610.SHFE", "空")] = (3, 1)
    e = make_engine(fake, size_mode="fixed", fixed_volume=5)
    feed(e, tid="C1", offset="平", direction="空", volume=1)    # 对方卖出平多 -> 我买入平空（close_short）
    e.stop()
    assert fake.sent == [("rb2610.SHFE", "close_short", 3500.0, 2)]


# ----------------------------------------------------------------------------
# 启动条件
# ----------------------------------------------------------------------------

def test_start_requires_monitor_login(fake):
    fake.monitor_ok = False
    assert not ct.CopyEngine().start({})["success"]


def test_start_requires_trade_account(fake):
    fake.trade_ok = False
    assert not ct.CopyEngine().start({})["success"]


def test_start_refused_until_monitor_data_loaded(fake):
    """监控账号权益 / 合约 / 当日成交没加载完时不能启动；加载完后同一个引擎可以正常启动。"""
    fake.data_ready = False
    e = ct.CopyEngine()
    cfg = {"strategies": {"reverse": {"size_mode": "multiple", "multiplier": 1}}}
    res = e.start(cfg)
    assert not res["success"] and "尚未加载完成" in res["message"]
    assert not e.running
    st = e.status()
    assert st["start_ready"] is False and "尚未加载完成" in st["start_block_reason"]
    assert st["data_ready"] is False and "尚未加载完成" in st["data_block_reason"]

    fake.data_ready = True
    assert e.status()["start_ready"] is True
    assert e.start(cfg)["success"]
    e.stop()


def test_start_refused_when_trade_account_has_open_positions(fake):
    """交易账号还有未平仓位：拒绝启动并提示先手动处理；平掉后可以启动。"""
    fake.positions[("rb2610.SHFE", "多")] = (2, 0)
    fake.positions[("ag2612.SHFE", "空")] = (1, 0)
    e = ct.CopyEngine()
    cfg = {"strategies": {"reverse": {"size_mode": "multiple", "multiplier": 1}}}
    res = e.start(cfg)
    assert not res["success"] and not e.running
    assert "未平仓" in res["message"] and "rb2610 多2手" in res["message"] and "手动平仓" in res["message"]
    st = e.status()
    assert st["start_ready"] is False and "未平仓" in st["start_block_reason"]
    # 有未平仓持仓不影响前端按钮可点（data_ready），只在点击启动时被拒绝
    assert st["data_ready"] is True and st["data_block_reason"] == ""

    fake.positions.clear()
    assert e.status()["start_ready"] is True
    assert e.start(cfg)["success"]
    e.stop()


def test_start_refused_until_trade_positions_loaded(fake):
    """持仓还没从柜台返回时无法确认是否空仓，不能当成空仓放行。"""
    fake.position_synced = False
    e = ct.CopyEngine()
    res = e.start({})
    assert not res["success"] and "持仓数据加载中" in res["message"]
    fake.position_synced = True
    assert e.start({})["success"]
    e.stop()


def test_flat_check_ignores_zero_volume_positions(fake):
    """已平完的持仓（手数 0）不算未平仓。"""
    fake.positions[("rb2610.SHFE", "多")] = (0, 0)
    assert ct.CopyEngine._flat_check() == (True, "")


# ----------------------------------------------------------------------------
# 信号流
# ----------------------------------------------------------------------------

def test_source_open_long_is_reversed_to_open_short_above(fake):
    e = make_engine(fake)
    feed(e, offset="开", direction="多", volume=2, price=4000.0)
    assert fake.sent == [("rb2610.SHFE", "open_short", 4002.0, 2)]      # 对方成交价上方 2 跳
    assert wait_final(e)["status"] == ct.ST_FILLED                      # 追踪线程在后台收尾，要等它
    e.stop()


def test_source_open_short_is_reversed_to_open_long_below(fake):
    e = make_engine(fake)
    feed(e, offset="开", direction="空", volume=2, price=4000.0)
    assert fake.sent == [("rb2610.SHFE", "open_long", 3998.0, 2)]       # 对方成交价下方 2 跳
    e.stop()


def test_open_offset_ticks_configurable_and_uses_pricetick(fake):
    fake.contract = FakeContract(pricetick=0.2)
    e = make_engine(fake, price_offset_ticks=3)
    feed(e, offset="开", direction="多", volume=1, price=7187.4)
    assert fake.sent == [("rb2610.SHFE", "open_short", 7188.0, 1)]
    e.stop()


def test_forward_action_mapping():
    assert ct.FORWARD_ACTION == {a: a for a in ("open_long", "open_short", "close_long", "close_short")}


def test_follow_mode_validation_and_default():
    assert rev_of(ct.validate_config({})[0])["follow_mode"] == "reverse"          # 默认反向，兼容旧配置
    assert rev_of(ct.validate_config(rev_cfg(follow_mode="forward"))[0])["follow_mode"] == "forward"
    assert ct.validate_config(rev_cfg(follow_mode="bad"))[1]


def test_forward_open_follows_same_direction_with_same_offset_rule(fake):
    e = make_engine(fake, follow_mode="forward")
    feed(e, tid="F1", offset="开", direction="多", volume=2, price=4000.0)
    feed(e, tid="F2", offset="开", direction="空", volume=1, price=4000.0)
    # 对方开多 -> 我开多（成交价下方 2 跳）；对方开空 -> 我开空（成交价上方 2 跳）
    assert fake.sent == [("rb2610.SHFE", "open_long", 3998.0, 2), ("rb2610.SHFE", "open_short", 4002.0, 1)]
    assert all(r["message"].startswith(ct.FORWARD_TAG) for r in e.get_records())
    e.stop()


def test_forward_close_follows_same_direction(fake):
    fake.positions[("rb2610.SHFE", "多")] = (2, 0)
    e = make_engine(fake, follow_mode="forward")
    feed(e, tid="F1", offset="平", direction="空", volume=2)     # 对方卖出平多 -> 我也卖出平多
    assert fake.sent == [("rb2610.SHFE", "close_long", 3500.0, 2)]
    e.stop()


def test_forward_market_open_uses_market_price(fake):
    e = make_engine(fake, follow_mode="forward", order_type="market")
    feed(e, tid="F1", offset="开", direction="多", volume=1, price=4000.0)
    assert fake.sent == [("rb2610.SHFE", "open_long", 3500.0, 1)]       # 价格来自 follow_price（FakeCtp 固定 3500）
    e.stop()


def test_forward_source_close_cancels_my_unfilled_open_order(fake):
    """正向：对方开多 -> 我挂开多没成交；对方平多 -> 撤我那笔开多。"""
    ids = install_pending_send(fake)
    e = make_engine(fake, follow_mode="forward")
    feed(e, tid="O1", offset="开", direction="多", volume=1)
    assert fake.sent[0][1] == "open_long"
    feed(e, tid="C1", offset="平", direction="空", volume=1)
    assert fake.cancelled == ids
    e.stop()


def test_nothing_before_start_and_nothing_when_stopped(fake):
    e = ct.CopyEngine()
    e.on_source_trade(None, trade())              # 未启动
    assert e._q.empty()
    e = make_engine(fake)
    e.stop()
    e.on_source_trade(None, trade(tid="T9"))      # 已停止
    assert e._q.empty()


def test_dedupe_same_trade_only_once(fake):
    e = make_engine(fake)
    feed(e, tid="DUP")
    feed(e, tid="DUP")
    assert len(fake.sent) == 1
    e.stop()


def test_baseline_ignores_trades_received_before_start(fake):
    e = make_engine(fake)
    e.baseline_ts = time.time() + 100             # 模拟：信号收到时早于基线
    feed(e, tid="OLD")
    assert fake.sent == []
    assert e.get_records() == []
    e.stop()


def test_close_never_exceeds_my_position(fake):
    e = make_engine(fake)
    # 对方卖出平多 -> 我买入平空。我方没有空单：必须跳过，不能变成反向开仓
    feed(e, tid="C1", offset="平", direction="空", volume=3)
    assert fake.sent == []
    assert e.get_records()[0]["status"] == ct.ST_SKIPPED

    # 我方只持有 1 手空：源平 3 手，只能平 1 手
    fake.positions[("rb2610.SHFE", "空")] = (1, 0)
    feed(e, tid="C2", offset="平", direction="空", volume=3)
    assert fake.sent == [("rb2610.SHFE", "close_short", 3500.0, 1)]
    e.stop()


def wait_final(e, timeout=5.0):
    """等最新一条记录从「已委托」变成最终状态（_track 在后台线程里收尾并写回）。"""
    end = time.time() + timeout
    while time.time() < end:
        r = e.get_records()[0]
        if r["status"] != ct.ST_SUBMITTED:
            return r
        time.sleep(0.05)
    return e.get_records()[0]


def test_close_record_gets_close_pnl_and_it_is_persisted(fake):
    from backend.core import record_store
    fake.positions[("rb2610.SHFE", "多")] = (2, 0)
    e = make_engine(fake)
    feed(e, tid="P1", offset="平", direction="多", volume=2)
    r = wait_final(e)
    assert r["status"] == ct.ST_FILLED and r["close_pnl"] == 123.45
    assert fake.pnl_asked == [r["vt_orderids"]]                    # 按这笔记录自己的委托号去算
    (saved,) = record_store.recent(1)
    assert saved["close_pnl"] == 123.45                            # 重启后历史记录里也有
    e.stop()


def test_open_record_has_no_close_pnl_and_is_not_asked(fake):
    e = make_engine(fake)
    feed(e, tid="P2", offset="开", direction="多", volume=1)
    r = wait_final(e)
    assert r["status"] == ct.ST_FILLED and r["close_pnl"] is None
    assert fake.pnl_asked == []                                    # 开仓不算平仓盈亏，连问都不问
    e.stop()


def test_close_pnl_waits_for_late_trade_report(fake, monkeypatch):
    """委托状态已全成、但成交回报还没入库：前两次算不出（None），第三次才有值 —— 必须重试，不能记成 -。

    状态在盈亏算出来之前就已对外可见（界面上先看到「已成交」，稍后补上盈亏），所以这里等 close_pnl 有值。"""
    calls = []

    def late(oids):
        calls.append(1)
        return None if len(calls) < 3 else 88.0
    fake.my_close_pnl = late
    monkeypatch.setattr(ct.ctp_service, "my_close_pnl", late)
    fake.positions[("rb2610.SHFE", "多")] = (2, 0)
    e = make_engine(fake)
    feed(e, tid="P6", offset="平", direction="多", volume=1)
    end = time.time() + 5
    while time.time() < end and e.get_records()[0]["close_pnl"] is None:
        time.sleep(0.05)
    r = e.get_records()[0]
    assert r["status"] == ct.ST_FILLED and r["close_pnl"] == 88.0 and len(calls) == 3
    e.stop()


def test_close_pnl_unknown_stays_none(fake):
    """昨仓平仓没有开仓价、算不出来：保持 None（界面显示 -），不能瞎填 0。"""
    fake.close_pnl = None
    fake.positions[("rb2610.SHFE", "多")] = (2, 0)
    e = make_engine(fake)
    feed(e, tid="P3", offset="平", direction="多", volume=1)
    r = wait_final(e)
    assert r["status"] == ct.ST_FILLED and r["close_pnl"] is None
    e.stop()


def test_close_pnl_error_does_not_break_record_finalization(fake):
    fake.close_pnl = RuntimeError("boom")
    fake.positions[("rb2610.SHFE", "多")] = (2, 0)
    e = make_engine(fake)
    feed(e, tid="P4", offset="平", direction="多", volume=1)
    r = wait_final(e)
    assert r["status"] == ct.ST_FILLED and r["close_pnl"] is None  # 记录照常收尾
    assert any("平仓盈亏估算失败" in l["msg"] for l in e.get_logs())
    e.stop()


def test_unfilled_close_has_no_close_pnl(fake):
    """平仓单一手都没成交：没有盈亏可言。"""
    def stuck_send(vt, action, price, volume):
        fake.sent.append((vt, action, price, volume))
        fake.orders["CTP.Z"] = {"vt_orderid": "CTP.Z", "active": False, "traded": 0, "status": "已撤销"}
        return {"success": True, "message": "委托已提交", "vt_orderids": ["CTP.Z"]}
    fake.send_limit_order = stuck_send
    ct.ctp_service.send_limit_order = stuck_send
    fake.positions[("rb2610.SHFE", "多")] = (2, 0)
    e = make_engine(fake)
    feed(e, tid="P5", offset="平", direction="多", volume=1)
    r = wait_final(e)
    assert r["traded"] == 0 and r["close_pnl"] is None and fake.pnl_asked == []
    e.stop()


def test_source_close_short_is_reversed_to_close_long(fake):
    fake.positions[("rb2610.SHFE", "多")] = (2, 0)
    e = make_engine(fake)
    feed(e, tid="C3", offset="平", direction="多", volume=2)       # 对方买入平空 -> 我卖出平多
    assert fake.sent == [("rb2610.SHFE", "close_long", 3500.0, 2)]
    e.stop()


def test_close_respects_frozen_positions(fake):
    e = make_engine(fake)
    fake.positions[("rb2610.SHFE", "空")] = (2, 2)                  # 全被挂单冻结
    feed(e, tid="C1", offset="平", direction="空", volume=2)
    assert fake.sent == []
    e.stop()


def test_zero_volume_skipped(fake):
    e = make_engine(fake, multiplier=0.1)                            # 2 × 0.1 = 0.2 -> 0
    feed(e, tid="Z1", volume=2)
    assert fake.sent == []
    assert "手数为 0" in e.get_records()[0]["message"]
    e.stop()


def test_reverse_records_carry_strategy_prefix(fake):
    """反向跟单写的记录说明都带 [反向跟单] 前缀（和反网格的 [反网格] 一致），跳过 / 下单成功 / 下单失败三种都要有"""
    e = make_engine(fake, multiplier=0.1)                            # 跳过：手数为 0
    feed(e, tid="P1", volume=2)
    assert e.get_records()[0]["message"].startswith("[反向跟单] ")
    e.stop()

    e = make_engine(fake)                                            # 下单成功：说明里带前缀
    feed(e, tid="P2")
    assert fake.sent
    assert e.get_records()[0]["message"].startswith("[反向跟单] ")
    e.stop()


def test_missing_price_skips_and_never_guesses(fake):
    fake.contract = FakeContract(pricetick=0)                        # 最小变动价位无效 -> 算不出限价
    e = make_engine(fake)
    feed(e)
    assert fake.sent == []
    assert "价格" in e.get_records()[0]["message"]
    e.stop()


def test_close_missing_market_price_skips(fake):
    fake.price = (None, "行情尚未到达")
    fake.positions[("rb2610.SHFE", "空")] = (1, 0)
    e = make_engine(fake)
    feed(e, offset="平", direction="空")
    assert fake.sent == []
    assert "价格" in e.get_records()[0]["message"]
    e.stop()


def test_missing_contract_skips_in_live(fake):
    fake.contract = None
    e = make_engine(fake)
    feed(e)
    assert fake.sent == []
    e.stop()


# ----------------------------------------------------------------------------
# 信号过滤：品种白名单 / 跟单时限
# ----------------------------------------------------------------------------

def test_whitelist(fake):
    e = make_engine(fake, symbol_whitelist="ag")
    feed(e, tid="W1", symbol="rb2610")
    assert fake.sent == []
    feed(e, tid="W2", symbol="ag2612")
    assert len(fake.sent) == 1
    e.stop()


def test_open_signal_older_than_signal_max_age_is_dropped(fake):
    """信号有效期是固定 60 秒：晚到的开仓信号不跟（防掉线重连后回放的旧成交 / 过期价格开仓），要留痕。"""
    assert ct.SIGNAL_MAX_AGE == 60
    e = make_engine(fake)
    old = datetime.datetime.now() - datetime.timedelta(seconds=90)      # 对方 90 秒前成交，信号才到
    feed(e, tid="D1", ts=old)
    assert fake.sent == []
    r = e.get_records()[0]
    assert r["status"] == ct.ST_SKIPPED and "有效期" in r["message"]
    e.stop()


def test_open_signal_within_signal_max_age_is_followed(fake):
    e = make_engine(fake)
    feed(e, tid="D2", ts=datetime.datetime.now() - datetime.timedelta(seconds=40))
    assert len(fake.sent) == 1
    e.stop()


def test_close_signal_ignores_signal_max_age_and_uses_market_price(fake):
    prices = []
    fake.follow_price = lambda vt, action, mode: (prices.append((action, mode)) or (3600.0, ""))
    ct.ctp_service.follow_price = fake.follow_price
    fake.positions[("rb2610.SHFE", "空")] = (3, 0)
    e = make_engine(fake)
    old = datetime.datetime.now() - datetime.timedelta(seconds=600)     # 平仓信号晚到 10 分钟
    feed(e, tid="C9", offset="平", direction="空", volume=2, ts=old)     # 对方卖出平多 -> 我买入平空
    assert len(fake.sent) == 1 and fake.sent[0][1] == "close_short"     # 照常平
    assert prices == [("close_short", "market")]                        # 固定市价
    e.stop()


def test_open_does_not_query_market_price(fake):
    """反向开仓价格只由对方成交价和跳数决定，不再取行情价。"""
    called = []
    fake.follow_price = lambda vt, action, mode: (called.append(mode) or (1.0, ""))
    ct.ctp_service.follow_price = fake.follow_price
    e = make_engine(fake)
    feed(e, tid="O1", price=4000.0)
    assert called == []
    assert fake.sent[0][2] == 4002.0
    e.stop()


def test_paused_drops_signals(fake):
    e = make_engine(fake)
    e._pause("测试暂停")
    feed(e, tid="X1")
    assert fake.sent == []
    e.resume()
    feed(e, tid="X2")
    assert len(fake.sent) == 1
    e.stop()


def test_watchdog_pauses_on_disconnect(fake):
    e = make_engine(fake)
    fake.monitor_ok = False
    deadline = time.time() + 5
    while time.time() < deadline and not e.paused_reason:
        time.sleep(0.1)
    assert "监控" in e.paused_reason
    e.stop()


# ----------------------------------------------------------------------------
# 异常提醒（短信 / 外部心跳）：只验证引擎在该发的时机调用了 notifier，发送本身见 test_notifier.py
# ----------------------------------------------------------------------------

@pytest.fixture
def notes(monkeypatch):
    rec = types.SimpleNamespace(alerts=[], hb=[])
    monkeypatch.setattr(ct.notifier, "alert", lambda event, text, key=None, force=False: rec.alerts.append((event, text, key)) or True)
    monkeypatch.setattr(ct.notifier, "start_heartbeat", lambda: rec.hb.append("start") or True)
    monkeypatch.setattr(ct.notifier, "stop_heartbeat", lambda report=True: rec.hb.append("stop"))
    return rec


def test_monitor_disconnect_sends_alert_once(fake, notes):
    e = make_engine(fake)
    fake.monitor_ok = False
    assert wait_until_paused(e)
    time.sleep(2.5)                                   # 看门狗再转一轮：已暂停，不重复提醒
    assert [a[0] for a in notes.alerts] == [ct.notifier.EV_MONITOR_DOWN]
    assert "监控账号" in notes.alerts[0][1] and "核对持仓" in notes.alerts[0][1]
    e.stop()


def test_trade_disconnect_uses_its_own_event(fake, notes):
    e = make_engine(fake)
    fake.trade_ok = False
    assert wait_until_paused(e)
    assert [a[0] for a in notes.alerts] == [ct.notifier.EV_TRADE_DOWN]
    e.stop()


def test_heartbeat_follows_run_lifecycle(fake, notes):
    e = make_engine(fake)
    assert notes.hb == ["start"]
    e.stop()
    assert notes.hb == ["start", "stop"]


def test_user_stop_is_quiet_but_internal_stop_alerts(fake, notes):
    e = make_engine(fake)
    e.stop()                                          # 默认原因「用户停止」
    assert notes.alerts == []
    e2 = make_engine(fake)
    e2.stop("断开被监控账号")
    assert notes.alerts == []
    e3 = make_engine(fake)
    e3.stop("某个内部原因")
    assert [a[0] for a in notes.alerts] == [ct.notifier.EV_STOPPED] and "某个内部原因" in notes.alerts[0][1]


def test_stop_when_not_running_sends_nothing(fake, notes):
    ct.CopyEngine().stop("内部原因")
    assert notes.alerts == [] and notes.hb == []


def test_signal_processing_error_sends_alert(fake, notes, monkeypatch):
    e = make_engine(fake)
    monkeypatch.setattr(e, "_handle", lambda sig: (_ for _ in ()).throw(RuntimeError("boom")))
    feed(e, tid="ERR1")
    assert [a[0] for a in notes.alerts] == [ct.notifier.EV_ERROR]
    e.stop()


def test_notifier_failure_never_breaks_engine(fake, monkeypatch):
    """提醒模块整个坏掉（抛异常）也不能影响暂停 / 停止本身。"""
    def boom(*a, **k):
        raise RuntimeError("notifier down")
    monkeypatch.setattr(ct.notifier, "alert", boom)
    monkeypatch.setattr(ct.notifier, "start_heartbeat", boom)
    monkeypatch.setattr(ct.notifier, "stop_heartbeat", boom)
    e = make_engine(fake)                             # start 里的心跳调用抛异常也要能启动
    assert e.running
    e._pause("x")
    assert e.paused_reason == "x"
    e.stop("内部原因")                                  # stop 里的心跳 / 提醒都抛异常，也要能停下来
    assert not e.running


def wait_until_paused(e, timeout=5.0):
    end = time.time() + timeout
    while time.time() < end and not e.paused_reason:
        time.sleep(0.1)
    return bool(e.paused_reason)


# ----------------------------------------------------------------------------
# 下单结果
# ----------------------------------------------------------------------------

def test_rejected_order_recorded(fake):
    fake.send_result = {"success": False, "message": "资金不足", "vt_orderids": []}
    e = make_engine(fake)
    feed(e)
    r = e.get_records()[0]
    assert r["status"] == ct.ST_FAILED and "资金不足" in r["message"]
    assert r["message"].startswith("[反向跟单] ")
    e.stop()


def _pending_send(fake):
    """下单后委托一直挂着（未成交），返回其 vt_orderid。"""
    def slow_send(vt, action, price, volume):
        fake.sent.append((vt, action, price, volume))
        fake.orders["CTP.S"] = {"vt_orderid": "CTP.S", "active": True, "traded": 0, "status": "未成交"}
        return {"success": True, "message": "委托已提交", "vt_orderids": ["CTP.S"]}
    fake.send_limit_order = slow_send
    ct.ctp_service.send_limit_order = slow_send


def _close_at(monkeypatch, seconds_from_now):
    """让「本交易时段的收盘时间」是此刻之后 N 秒（None = 取不到）。"""
    monkeypatch.setattr(
        ct.CopyEngine, "_close_deadline",
        staticmethod(lambda symbol: None if seconds_from_now is None else time.time() + seconds_from_now))


def _wait_not_submitted(e, timeout=5.0):
    end = time.time() + timeout
    while time.time() < end and e.get_records()[0]["status"] == ct.ST_SUBMITTED:
        time.sleep(0.05)
    return e.get_records()[0]


def test_open_order_stays_pending_long_after_the_old_one_minute_limit(fake, monkeypatch):
    """新规则的核心：开仓单不再按时间撤。收盘还远，挂多久都不撤。"""
    _pending_send(fake)
    _close_at(monkeypatch, 3600)                  # 一小时后才收盘
    e = make_engine(fake)
    feed(e)
    time.sleep(1.5)                               # 远超过任何「几秒」级别的旧时限
    assert fake.cancelled == []
    assert e.get_records()[0]["status"] == ct.ST_SUBMITTED
    e.stop()


def test_open_order_is_cancelled_at_session_close(fake, monkeypatch):
    _pending_send(fake)
    _close_at(monkeypatch, 0.5)                   # 0.5 秒后收盘
    e = make_engine(fake)
    feed(e)
    r = _wait_not_submitted(e)
    assert fake.cancelled == ["CTP.S"]
    assert r["status"] == ct.ST_CANCELLED and "收盘" in r["message"]
    assert any("收盘时间" in l["msg"] for l in e.get_logs())
    e.stop()


def test_open_order_filled_before_close_is_not_cancelled(fake, monkeypatch):
    _pending_send(fake)
    _close_at(monkeypatch, 3600)
    e = make_engine(fake)
    feed(e)
    fake.orders["CTP.S"].update(active=False, traded=2, status="全部成交")
    r = _wait_not_submitted(e)
    assert r["status"] == ct.ST_FILLED and fake.cancelled == []
    e.stop()


def test_partially_filled_open_order_cancelled_at_close_keeps_filled_part(fake, monkeypatch):
    _pending_send(fake)
    _close_at(monkeypatch, 0.5)
    e = make_engine(fake)
    feed(e)
    fake.orders["CTP.S"]["traded"] = 1            # 2 手只成交了 1 手
    # 撤单后委托结束（fake 的 my_cancel 只记录，这里手动让它变成非活跃）
    orig_cancel = fake.my_cancel
    fake.my_cancel = lambda oid: (orig_cancel(oid), fake.orders[oid].update(active=False))[0]
    ct.ctp_service.my_cancel = fake.my_cancel
    r = _wait_not_submitted(e)
    assert r["traded"] == 1 and r["status"] == ct.ST_CANCELLED and "收盘撤单" in r["message"]
    e.stop()


def test_open_order_without_known_close_time_falls_back_instead_of_hanging_forever(fake, monkeypatch):
    """下单时算不出收盘时间（时段表异常 / 休市）：不能让单子无限期挂着，兜底一个有限的保留时长。"""
    _pending_send(fake)
    _close_at(monkeypatch, None)
    monkeypatch.setattr(ct, "_FALLBACK_OPEN_HOLD_SECONDS", 0.5)
    e = make_engine(fake)
    feed(e)
    r = _wait_not_submitted(e)
    assert fake.cancelled == ["CTP.S"] and r["status"] == ct.ST_CANCELLED
    assert any("取不到所在交易时段" in l["msg"] for l in e.get_logs())
    e.stop()


def test_close_deadline_uses_the_products_own_session_end(monkeypatch):
    """差异化撤单：同一时刻下的单，不同品种取各自的收盘时间（夜盘 23:00 / 01:00 / 02:30、日盘 15:00 …）。"""
    from datetime import datetime as real_dt

    class FakeDT(real_dt):
        @classmethod
        def now(cls, tz=None):
            return real_dt(2026, 12, 7, 22, 0, 0)       # 周一夜盘 22:00
    import datetime as dtmod
    monkeypatch.setattr(dtmod, "datetime", FakeDT)

    def hm(symbol):
        t = ct.CopyEngine._close_deadline(symbol)
        return None if t is None else real_dt.fromtimestamp(t).strftime("%d %H:%M")

    assert hm("rb2610") == "07 23:00"
    assert hm("cu2701") == "08 01:00"
    assert hm("au2612") == "08 02:30"
    assert hm("ag2702") == "08 02:30"
    assert hm("lh2609") is None                         # 生猪没有夜盘：夜里不在任何时段内


def test_close_deadline_never_raises_when_session_table_breaks(monkeypatch):
    def boom(*a, **k):
        raise RuntimeError("table broken")
    monkeypatch.setattr(ct.trading_sessions, "session_close_at", boom)
    assert ct.CopyEngine._close_deadline("rb2610") is None


def test_stop_cancels_pending_open_orders(fake, monkeypatch):
    """停止跟单：还挂着的开仓单必须撤掉，否则之后成交就是没人管的孤儿仓位。"""
    _pending_send(fake)
    _close_at(monkeypatch, 3600)
    e = make_engine(fake)
    feed(e)
    assert fake.cancelled == []
    e.stop()
    assert fake.cancelled == ["CTP.S"]
    assert any("跟单已停止：已撤销 1 笔" in l["msg"] for l in e.get_logs())


def test_stop_marks_cancelled_open_record_with_stop_reason(fake, monkeypatch):
    _pending_send(fake)
    _close_at(monkeypatch, 3600)
    orig_cancel = fake.my_cancel
    fake.my_cancel = lambda oid: (orig_cancel(oid), fake.orders[oid].update(active=False))[0]
    ct.ctp_service.my_cancel = fake.my_cancel
    e = make_engine(fake)
    feed(e)
    e.stop()
    r = _wait_not_submitted(e)
    assert r["status"] == ct.ST_CANCELLED and "跟单已停止" in r["message"]


def test_pause_cancels_pending_open_orders(fake, monkeypatch):
    """自动暂停（掉线）：暂停期间对方的平仓信号会被丢弃，「对方平仓就撤」失效，所以暂停时就要把挂单撤掉。"""
    _pending_send(fake)
    _close_at(monkeypatch, 3600)
    e = make_engine(fake)
    feed(e)
    assert fake.cancelled == []
    e._pause("被监控账号连接已断开")
    assert fake.cancelled == ["CTP.S"]
    assert any("跟单已暂停：已撤销 1 笔" in l["msg"] for l in e.get_logs())
    e.stop()


def test_pause_with_nothing_pending_is_a_noop(fake):
    e = make_engine(fake)
    e._pause("x")
    assert fake.cancelled == [] and e.paused_reason == "x"
    e.stop()


def test_pause_cancel_failure_does_not_block_pause_or_alert(fake, monkeypatch):
    """掉线的恰好是交易账号时撤单会失败：暂停和提醒短信照常走。"""
    _pending_send(fake)
    _close_at(monkeypatch, 3600)
    alerts = []
    monkeypatch.setattr(ct.notifier, "alert", lambda event, text, key=None, force=False: alerts.append(event) or True)

    def boom(oid):
        raise RuntimeError("交易账号已断开")
    fake.my_cancel = boom
    ct.ctp_service.my_cancel = boom
    e = make_engine(fake)
    feed(e)
    e._pause("当前交易账号连接已断开", ct.notifier.EV_TRADE_DOWN)
    assert e.paused_reason and alerts == [ct.notifier.EV_TRADE_DOWN]
    e.stop()


def test_order_placed_while_stopping_is_cancelled_on_the_spot(fake, monkeypatch):
    """下单到登记挂单之间的空档里跟单被停止：stop() 收集挂单时看不到这一笔，下单方登记后必须自己撤掉。"""
    _close_at(monkeypatch, 3600)
    e = make_engine(fake)

    def send_then_stop(vt, action, price, volume):
        fake.sent.append((vt, action, price, volume))
        fake.orders["CTP.S"] = {"vt_orderid": "CTP.S", "active": True, "traded": 0, "status": "未成交"}
        e.stop("用户停止")                                   # 恰好在「已下单、还没登记」这个空档里停止
        return {"success": True, "message": "委托已提交", "vt_orderids": ["CTP.S"]}
    fake.send_limit_order = send_then_stop
    ct.ctp_service.send_limit_order = send_then_stop
    feed(e)
    assert fake.cancelled == ["CTP.S"]
    assert any("下单时跟单已停止" in l["msg"] for l in e.get_logs())


def test_order_placed_while_paused_is_cancelled_on_the_spot(fake, monkeypatch):
    _close_at(monkeypatch, 3600)
    e = make_engine(fake)

    def send_then_pause(vt, action, price, volume):
        fake.sent.append((vt, action, price, volume))
        fake.orders["CTP.S"] = {"vt_orderid": "CTP.S", "active": True, "traded": 0, "status": "未成交"}
        e._pause("被监控账号连接已断开")
        return {"success": True, "message": "委托已提交", "vt_orderids": ["CTP.S"]}
    fake.send_limit_order = send_then_pause
    ct.ctp_service.send_limit_order = send_then_pause
    feed(e)
    assert fake.cancelled == ["CTP.S"]
    e.stop()


def test_cancel_log_distinguishes_already_ended_orders(fake, monkeypatch):
    """撤单时委托刚好已结束（成交）：没有东西可撤，但要提醒核对持仓，不能悄悄吞掉。"""
    _pending_send(fake)
    _close_at(monkeypatch, 3600)
    e = make_engine(fake)
    feed(e)
    fake.orders["CTP.S"].update(active=False, traded=2, status="全部成交")   # 撤单前一瞬间成交了

    def real_like_cancel(oid):
        # 与真实 ctp_service.my_cancel 一致：委托已不活跃就没有撤单请求可发，返回 False
        fake.cancelled.append(oid)
        o = fake.orders.get(oid)
        return bool(o and o["active"])
    fake.my_cancel = real_like_cancel
    ct.ctp_service.my_cancel = real_like_cancel
    e.stop()
    assert any("撤单时已结束" in l["msg"] and "核对持仓" in l["msg"] for l in e.get_logs())
    assert not any("已撤销" in l["msg"] and "笔还没成交" in l["msg"] for l in e.get_logs())   # 没有东西被撤，不能报「已撤销」


def test_close_cancel_is_retried_until_the_order_ends(fake, monkeypatch):
    """收盘撤单请求丢了一次：隔几秒重发，直到委托结束，最终记为已撤单。"""
    _pending_send(fake)
    _close_at(monkeypatch, 0.3)
    monkeypatch.setattr(ct, "_CLOSE_CANCEL_RETRY_SECONDS", 0.3)
    calls = []

    def flaky_cancel(oid):
        calls.append(oid)
        if len(calls) >= 2:                                  # 第一次「丢了」，第二次才真正撤掉
            fake.orders[oid].update(active=False, status="已撤销")
        return True
    fake.my_cancel = flaky_cancel
    ct.ctp_service.my_cancel = flaky_cancel
    e = make_engine(fake)
    feed(e)
    r = _wait_not_submitted(e, timeout=8)
    assert len(calls) == 2
    assert r["status"] == ct.ST_CANCELLED and "收盘" in r["message"]
    assert any("重发撤单" in l["msg"] for l in e.get_logs())
    e.stop()


def test_close_cancel_giving_up_is_loud_and_not_recorded_as_cancelled(fake, monkeypatch):
    """撤单重发到上限委托仍活跃：不能写成「已撤单」，要报错并发提醒，让人工去撤。"""
    _pending_send(fake)
    _close_at(monkeypatch, 0.2)
    monkeypatch.setattr(ct, "_CLOSE_CANCEL_RETRY_SECONDS", 0.2)
    monkeypatch.setattr(ct, "_CLOSE_CANCEL_TRIES", 2)
    alerts = []
    monkeypatch.setattr(ct.notifier, "alert", lambda event, text, key=None, force=False: alerts.append((event, text)) or True)
    calls = []
    fake.my_cancel = lambda oid: calls.append(oid) or True  # 撤单请求发出了，但委托始终没结束
    ct.ctp_service.my_cancel = fake.my_cancel
    e = make_engine(fake)
    feed(e)
    end = time.time() + 8
    while time.time() < end and not any("请立即手动撤单" in l["msg"] for l in e.get_logs()):
        time.sleep(0.1)
    time.sleep(0.3)
    assert len(calls) == 2                                   # 只重发到上限，不无限重试
    r = e.get_records()[0]
    assert r["status"] == ct.ST_SUBMITTED and "手动撤单" in r["message"]      # 如实：仍挂着
    assert any(a[0] == ct.notifier.EV_ERROR and "手动撤单" in a[1] for a in alerts)
    e.stop()


def test_stop_without_pending_orders_cancels_nothing(fake):
    e = make_engine(fake)
    e.stop()
    assert fake.cancelled == []


def test_stop_does_not_touch_close_orders(fake):
    """平仓单是市价、不属于挂单：停止跟单时不撤。"""
    _pending_send(fake)
    fake.positions[("rb2610.SHFE", "空")] = (3, 0)
    e = make_engine(fake)
    feed(e, tid="C1", offset="平", direction="空", volume=1)
    e.stop()
    assert fake.cancelled == []


def test_close_order_is_never_cancelled(fake):
    def slow_send(vt, action, price, volume):
        fake.sent.append((vt, action, price, volume))
        fake.orders["CTP.S"] = {"vt_orderid": "CTP.S", "active": True, "traded": 0, "status": "未成交"}
        return {"success": True, "message": "委托已提交", "vt_orderids": ["CTP.S"]}
    fake.send_limit_order = slow_send
    ct.ctp_service.send_limit_order = slow_send
    fake.positions[("rb2610.SHFE", "空")] = (3, 0)
    e = make_engine(fake)
    feed(e, tid="C1", offset="平", direction="空", volume=1)
    time.sleep(1.0)
    assert fake.cancelled == []                   # 平仓不撤单
    fake.orders["CTP.S"].update(active=False, traded=1, status="全部成交")
    deadline = time.time() + 3
    while time.time() < deadline and e.get_records()[0]["status"] == ct.ST_SUBMITTED:
        time.sleep(0.1)
    assert e.get_records()[0]["status"] == ct.ST_FILLED
    e.stop()


def install_pending_send(fake, tag="S"):
    """下单后委托一直挂着（未成交），返回其 vt_orderid。"""
    seq = []

    def slow_send(vt, action, price, volume):
        fake.sent.append((vt, action, price, volume))
        oid = f"CTP.{tag}{len(fake.sent)}"
        seq.append(oid)
        fake.orders[oid] = {"vt_orderid": oid, "active": True, "traded": 0, "status": "未成交"}
        return {"success": True, "message": "委托已提交", "vt_orderids": [oid]}
    fake.send_limit_order = slow_send
    ct.ctp_service.send_limit_order = slow_send
    return seq


def wait_status(e, idx, not_status, timeout=5):
    deadline = time.time() + timeout
    while time.time() < deadline and e.get_records()[idx]["status"] == not_status:
        time.sleep(0.05)


def test_source_close_cancels_my_unfilled_open_order(fake):
    """对方开多 -> 我挂开空还没成交；对方随后平多 -> 撤我那笔开空，不再跟，也没有仓位可平。"""
    ids = install_pending_send(fake)
    e = make_engine(fake)
    feed(e, tid="O1", offset="开", direction="多", volume=2, price=4000.0)
    assert fake.sent == [("rb2610.SHFE", "open_short", 4002.0, 2)]

    feed(e, tid="C1", offset="平", direction="空", volume=2, price=4005.0)     # 对方卖出平多
    assert fake.cancelled == ids                                              # 开仓单被撤
    assert len(fake.sent) == 1                                                # 没有再下任何单（我方无仓可平）
    recs = e.get_records()                                                    # 最新在左
    assert recs[0]["status"] == ct.ST_SKIPPED                                 # 平仓信号：无仓可平，跳过
    wait_status(e, 1, ct.ST_SUBMITTED)
    assert recs[1]["action"] == "open_short"
    r = e.get_records()[1]
    assert r["status"] == ct.ST_CANCELLED and "对方已平仓" in r["message"]
    e.stop()


def test_source_close_short_cancels_my_unfilled_open_long(fake):
    ids = install_pending_send(fake)
    e = make_engine(fake)
    feed(e, tid="O1", offset="开", direction="空", volume=1, price=4000.0)
    assert fake.sent[0][1] == "open_long"
    feed(e, tid="C1", offset="平", direction="多", volume=1, price=3995.0)     # 对方买入平空
    assert fake.cancelled == ids
    e.stop()


def test_source_close_does_not_cancel_other_symbol_or_side(fake):
    install_pending_send(fake)
    e = make_engine(fake)
    feed(e, tid="O1", symbol="rb2610", offset="开", direction="多", volume=1, price=4000.0)   # 我挂 open_short
    feed(e, tid="C1", symbol="ag2612", offset="平", direction="空", volume=1)                # 别的合约
    feed(e, tid="C2", symbol="rb2610", offset="平", direction="多", volume=1)                # 平空，对应 open_long
    assert fake.cancelled == []
    e.stop()


def test_source_close_keeps_filled_part_and_closes_it(fake):
    """开仓单部分成交：撤掉未成交部分，已成交的部分照常反向平掉。"""
    ids = install_pending_send(fake)
    e = make_engine(fake)
    feed(e, tid="O1", offset="开", direction="多", volume=3, price=4000.0)
    open_oid = ids[0]
    fake.orders[open_oid]["traded"] = 1                                        # 已成交 1 手，还有 2 手挂着
    fake.positions[("rb2610.SHFE", "空")] = (1, 0)
    n = len(fake.sent)
    feed(e, tid="C1", offset="平", direction="空", volume=3, price=4005.0)
    assert fake.cancelled == [open_oid]                                        # 只撤开仓单，平仓单不撤
    assert len(fake.sent) == n + 1 and fake.sent[-1] == ("rb2610.SHFE", "close_short", 3500.0, 1)
    wait_status(e, 1, ct.ST_SUBMITTED)                                         # records[0] 是平仓单，[1] 是开仓单
    open_rec = e.get_records()[1]
    assert open_rec["action"] == "open_short"
    assert open_rec["status"] == ct.ST_CANCELLED and open_rec["traded"] == 1   # 部分成交后被撤
    assert "对方已平仓" in open_rec["message"]
    e.stop()


def test_source_close_ignores_already_finished_open_order(fake):
    """开仓单早已全部成交：对方平仓时没有可撤的，只走正常平仓。"""
    e = make_engine(fake)
    feed(e, tid="O1", offset="开", direction="多", volume=1, price=4000.0)     # 默认立刻全部成交
    time.sleep(0.8)                                                            # 等 _track 收尾
    fake.positions[("rb2610.SHFE", "空")] = (1, 0)
    feed(e, tid="C1", offset="平", direction="空", volume=1)
    assert fake.cancelled == []
    assert fake.sent[-1][1] == "close_short"
    e.stop()


@pytest.fixture
def cfg_dir(tmp_path):
    return tmp_path       # 隔离已由 autouse 的 _isolate_config_dir 完成


def test_config_persists_across_restart(fake, cfg_dir):
    e = make_engine(fake, size_mode="fixed", fixed_volume=3, price_offset_ticks=5,
                    symbol_whitelist="rb,ag")
    e.stop()
    assert ct.settings_store.has(ct.settings_store.KEY_COPY_CONFIG)    # 配置存进了设置库
    assert not os.path.exists(ct.config_path())                        # 不再写旧版 JSON 文件

    e2 = ct.CopyEngine()                     # 模拟重启软件
    e2.load_saved_config()
    r = rev_of(e2.config)
    assert r["size_mode"] == "fixed" and r["fixed_volume"] == 3
    assert r["price_offset_ticks"] == 5
    assert r["symbol_whitelist"] == ["ag", "rb"]


def test_config_saved_without_starting(fake, cfg_dir):
    e = ct.CopyEngine()
    assert e.save_draft_config(rev_cfg(multiplier=2.5, price_offset_ticks=4))["success"]
    assert not e.running
    e2 = ct.CopyEngine()
    e2.load_saved_config()
    assert rev_of(e2.config)["multiplier"] == 2.5 and rev_of(e2.config)["price_offset_ticks"] == 4


def test_update_config_while_running_is_saved(fake, cfg_dir):
    e = make_engine(fake)
    assert e.update_config(rev_cfg(multiplier=3, price_offset_ticks=7))["success"]
    e.stop()
    e2 = ct.CopyEngine()
    e2.load_saved_config()
    assert rev_of(e2.config)["multiplier"] == 3 and rev_of(e2.config)["price_offset_ticks"] == 7


def test_invalid_config_not_saved(fake, cfg_dir):
    e = ct.CopyEngine()
    assert not e.save_draft_config(rev_cfg(multiplier=-1))["success"]
    assert not os.path.exists(ct.config_path())
    assert not ct.settings_store.has(ct.settings_store.KEY_COPY_CONFIG)


# ---- 配置从旧版 copy_config.json 迁移到设置库 ----

OLD_FILE = ('{"strategies": {"reverse": {"enabled": false, "size_mode": "fixed", "fixed_volume": 4,'
            ' "price_offset_ticks": 6, "follow_timeout": 90, "multiplier": 1, "symbol_whitelist": ["rb"]},'
            ' "anti_grid": {"enabled": true, "volume": 2, "step_ticks": 20, "stop_ticks": 40,'
            ' "symbol_whitelist": ["ag"]}}}')       # 带着已移除的反网格策略配置：读取时丢弃


def _write_old_file(text):
    os.makedirs(os.path.dirname(ct.config_path()), exist_ok=True)
    with open(ct.config_path(), "w", encoding="utf-8") as f:
        f.write(text)


def test_old_config_file_is_imported_into_settings_and_renamed(cfg_dir):
    _write_old_file(OLD_FILE)
    cfg = ct.load_config()
    assert cfg["strategies"]["reverse"]["fixed_volume"] == 4 and cfg["strategies"]["reverse"]["enabled"] is False
    assert "anti_grid" not in cfg["strategies"]                        # 已移除的反网格配置被丢弃
    assert ct.settings_store.has(ct.settings_store.KEY_COPY_CONFIG)    # 已导入
    assert not os.path.exists(ct.config_path()) and os.path.exists(ct.config_path() + ".migrated")   # 改名留作备份
    assert ct.load_config() == cfg                                     # 之后读库，结果一致


def test_settings_db_wins_over_leftover_old_file(cfg_dir):
    """库里已有配置时，旧文件（比如备份还原时残留的）不能把它覆盖掉。"""
    e = ct.CopyEngine()
    assert e.save_draft_config(rev_cfg(multiplier=2.5))["success"]
    _write_old_file(OLD_FILE)
    assert rev_of(ct.load_config())["multiplier"] == 2.5
    assert os.path.exists(ct.config_path())                            # 旧文件原样保留，不动它


def test_corrupt_or_invalid_old_file_is_not_imported_nor_renamed(cfg_dir):
    for text in ("{坏文件", '{"multiplier": -5}', "[1, 2]"):
        _write_old_file(text)
        assert ct.load_config() == ct.default_config()
        assert not ct.settings_store.has(ct.settings_store.KEY_COPY_CONFIG)
        assert os.path.exists(ct.config_path())                        # 留着，方便排查


def test_old_flat_config_file_is_migrated_through_import(cfg_dir):
    _write_old_file('{"multiplier": 2, "size_mode": "multiple", "symbol_whitelist": ["rb"]}')
    cfg = ct.load_config()
    assert rev_of(cfg)["multiplier"] == 2 and rev_of(cfg)["symbol_whitelist"] == ["rb"]
    assert ct.settings_store.has(ct.settings_store.KEY_COPY_CONFIG)


def test_corrupt_settings_value_falls_back_to_default(cfg_dir):
    ct.settings_store.set(ct.settings_store.KEY_COPY_CONFIG, {"strategies": "oops"})
    assert ct.load_config() == ct.default_config()
    ct.settings_store.set(ct.settings_store.KEY_COPY_CONFIG, "not a dict")
    assert ct.load_config() == ct.default_config()


def test_save_falls_back_to_file_when_settings_db_fails(cfg_dir, monkeypatch):
    """设置库写失败：退回写旧文件，配置不丢；之后库恢复了，下次读取会把这份文件导入库。"""
    real_set = ct.settings_store.set
    monkeypatch.setattr(ct.settings_store, "set", lambda k, v: False)
    e = ct.CopyEngine()
    assert e.save_draft_config(rev_cfg(multiplier=3))["success"]
    assert os.path.exists(ct.config_path())
    monkeypatch.setattr(ct.settings_store, "set", real_set)            # 库恢复（不用 undo()：它会连 LOCALAPPDATA 隔离一起撤掉）
    cfg = ct.load_config()
    assert rev_of(cfg)["multiplier"] == 3                              # 库恢复后从兜底文件读回
    assert ct.settings_store.has(ct.settings_store.KEY_COPY_CONFIG)


def test_save_reports_failure_only_when_both_db_and_file_fail(cfg_dir, monkeypatch):
    monkeypatch.setattr(ct.settings_store, "set", lambda k, v: False)
    monkeypatch.setattr(ct, "_write_config_file", lambda cfg: False)
    assert ct.save_config(ct.default_config()) is False


def test_load_config_falls_back_to_default(cfg_dir):
    assert ct.load_config() == ct.default_config()                    # 没有文件
    os.makedirs(os.path.dirname(ct.config_path()), exist_ok=True)
    with open(ct.config_path(), "w", encoding="utf-8") as f:
        f.write("{坏文件")
    assert ct.load_config() == ct.default_config()                    # 文件损坏
    with open(ct.config_path(), "w", encoding="utf-8") as f:
        f.write('{"multiplier": -5}')
    assert ct.load_config() == ct.default_config()                    # 内容不合法
    with open(ct.config_path(), "w", encoding="utf-8") as f:
        f.write('{"multiplier": 2, "price_mode": "last"}')
    cfg = ct.load_config()                                            # 旧版扁平配置：迁移到反向跟单，忽略旧字段，补齐新的
    r = rev_of(cfg)
    assert r["multiplier"] == 2 and r["price_offset_ticks"] == 2 and "price_mode" not in r


def test_stop_then_restart_gets_fresh_state(fake):
    e = make_engine(fake)
    feed(e, tid="A")
    e.stop()
    assert e.start(rev_cfg(size_mode="multiple"))["success"]
    assert e.follow_count == 0
    feed(e, tid="B")
    assert len(fake.sent) == 2
    e.stop()


# ----------------------------------------------------------------------------
# 跟单记录入库（重启后仍在）
# ----------------------------------------------------------------------------

def _slow_send(fake):
    def slow_send(vt, action, price, volume):
        fake.sent.append((vt, action, price, volume))
        fake.orders["CTP.S"] = {"vt_orderid": "CTP.S", "active": True, "traded": 0, "status": "未成交"}
        return {"success": True, "message": "委托已提交", "vt_orderids": ["CTP.S"]}
    fake.send_limit_order = slow_send
    ct.ctp_service.send_limit_order = slow_send


def test_records_are_persisted_with_full_timestamp(fake):
    from backend.core import record_store
    e = make_engine(fake)
    feed(e, offset="开", direction="多", volume=2, price=4000.0)
    wait_final(e)                                                   # 追踪线程在后台收尾并写回库
    time.sleep(0.2)
    (saved,) = record_store.recent(10)
    assert saved["symbol"] == "rb2610" and saved["status"] == ct.ST_FILLED and saved["traded"] == 2
    assert saved["day"] == time.strftime("%Y-%m-%d") and saved["ts"] > 0
    assert saved["id"] == e.get_records()[0]["id"]                  # 界面里的编号 = 数据库编号
    e.stop()


def test_skipped_signal_is_persisted(fake):
    from backend.core import record_store
    e = make_engine(fake, symbol_whitelist=["hc"])
    feed(e)                                                         # rb 不在白名单
    (saved,) = record_store.recent(10)
    assert saved["status"] == ct.ST_SKIPPED and "白名单" in saved["message"]
    e.stop()


def test_final_status_change_is_written_back_to_database(fake, monkeypatch):
    """已委托 -> 收盘撤单：数据库里的状态也要跟着变，不能停在「已委托」。"""
    from backend.core import record_store
    _slow_send(fake)
    _close_at(monkeypatch, 0.5)
    e = make_engine(fake)
    feed(e)
    assert record_store.recent(1)[0]["status"] == ct.ST_SUBMITTED   # 刚下单时是已委托
    deadline = time.time() + 5
    while time.time() < deadline and e.get_records()[0]["status"] == ct.ST_SUBMITTED:
        time.sleep(0.1)
    time.sleep(0.2)
    assert record_store.recent(1)[0]["status"] == ct.ST_CANCELLED
    e.stop()


def test_records_survive_restart_and_ids_continue(fake, as_account):
    from backend.core import record_store
    as_account()
    e = make_engine(fake)
    feed(e, tid="T1")
    feed(e, tid="T2")
    first_ids = [r["id"] for r in e.get_records()]
    e.stop()

    e2 = ct.CopyEngine()                                            # 模拟重启：全新引擎，内存空白
    assert len(e2.records) == 0                                     # 直接看内存（get_records 会按当前账号自动载入）
    e2.load_saved_records()
    assert [r["id"] for r in e2.get_records()] == first_ids         # 最新在前，顺序和编号都一致
    assert e2.get_records()[0]["time"]                              # 界面用的 HH:MM:SS 也补上了
    e2.start({"strategies": {"reverse": {"size_mode": "multiple", "multiplier": 1}}})
    feed(e2, tid="T3")
    assert e2.get_records()[0]["id"] > max(first_ids)               # 新记录接着往下编号，不会和旧的撞号
    assert record_store.count() == 3
    e2.stop()


def test_loaded_record_is_still_updated_after_restart(fake, as_account):
    """重启时还处于「已委托」的旧记录，重启后不会再有人追踪它；但载入后依然可被读取，不丢。"""
    from backend.core import record_store
    as_account()
    record_store.add(1000.0, "2026-12-01", "simnow", "u1", {
        "symbol": "rb2610", "status": ct.ST_SUBMITTED, "volume": 2, "vt_orderids": ["X"]})
    e = ct.CopyEngine()
    e.load_saved_records()
    assert e.get_records()[0]["status"] == ct.ST_SUBMITTED


def test_record_is_tagged_with_current_account(fake, monkeypatch):
    from backend.core import record_store
    monkeypatch.setattr(ct.ctp_service, "current_user", lambda: ("simnow", "u1"), raising=False)
    e = make_engine(fake)
    feed(e)
    assert (record_store.recent(1)[0]["broker"], record_store.recent(1)[0]["username"]) == ("simnow", "u1")
    e.stop()


def test_database_failure_does_not_break_following(fake, monkeypatch):
    """数据库坏了：照常下单，界面内存里仍有记录（编号退回内存自增）。"""
    from backend.core import record_store
    import sqlite3

    def boom():
        raise sqlite3.OperationalError("disk I/O error")
    monkeypatch.setattr(record_store, "_connect", boom)
    e = make_engine(fake)
    feed(e, tid="A")
    feed(e, tid="B")
    assert len(fake.sent) == 2
    wait_final(e)                                   # 追踪线程在后台收尾
    recs = e.get_records()
    assert [r["id"] for r in recs] == [2, 1] and recs[0]["status"] == ct.ST_FILLED
    e.stop()


# ---- 交易日起点（今日统计从昨晚夜盘开始算）----

def _day_start(text, days=None, monkeypatch=None):
    from datetime import datetime
    from backend.services import calendar_service
    cal = None if days is None else {"days": days, "fetchedAt": 0, "stale": False}
    monkeypatch.setattr(calendar_service, "cached", lambda: cal)
    got = ct.trading_day_start(datetime.strptime(text, "%Y-%m-%d %H:%M"))
    return datetime.fromtimestamp(got).strftime("%Y-%m-%d %H:%M")


def test_trading_day_start_daytime_includes_last_night_session(monkeypatch):
    # 周五白天：起点 = 周四 20:00（含周四夜盘）
    assert _day_start("2026-12-04 14:50", monkeypatch=monkeypatch) == "2026-12-03 20:00"
    assert _day_start("2026-12-04 19:59", monkeypatch=monkeypatch) == "2026-12-03 20:00"


def test_trading_day_start_after_night_open_moves_to_today(monkeypatch):
    assert _day_start("2026-12-04 20:00", monkeypatch=monkeypatch) == "2026-12-04 20:00"
    assert _day_start("2026-12-04 22:30", monkeypatch=monkeypatch) == "2026-12-04 20:00"
    assert _day_start("2026-12-05 01:00", monkeypatch=monkeypatch) == "2026-12-04 20:00"   # 周六凌晨仍是周五夜盘


def test_trading_day_start_weekend_falls_back_to_friday_night(monkeypatch):
    assert _day_start("2026-12-07 09:00", monkeypatch=monkeypatch) == "2026-12-04 20:00"   # 周一
    assert _day_start("2026-12-06 12:00", monkeypatch=monkeypatch) == "2026-12-04 20:00"   # 周日


def test_trading_day_start_uses_calendar_for_holidays(monkeypatch):
    # 日历里 12-03 是节假日（不在交易日列表）：周五白天往前找，跳过 12-03，落到 12-02 20:00
    days = ["2026-12-01", "2026-12-02", "2026-12-04"]
    assert _day_start("2026-12-04 14:50", days=days, monkeypatch=monkeypatch) == "2026-12-02 20:00"
    # 节假日当晚不开夜盘：12-03 21:00 的起点仍是上一个交易日
    assert _day_start("2026-12-03 21:00", days=days, monkeypatch=monkeypatch) == "2026-12-02 20:00"


def test_records_are_separated_by_trading_account(fake, as_account):
    from backend.core import record_store
    as_account("simnow", "u1")
    e = make_engine(fake)
    feed(e, tid="U1-1")
    assert len(e.get_records()) == 1

    as_account("simnow", "u2")                     # 换号登录：u1 的记录不再显示，u2 从空白开始
    assert e.get_records() == []
    feed(e, tid="U2-1")
    assert len(e.get_records()) == 1

    as_account("simnow", "u1")                     # 换回 u1：只看到 u1 自己的那条
    assert len(e.get_records()) == 1
    assert record_store.count() == 2               # 数据库里两个账号的都在
    e.stop()
