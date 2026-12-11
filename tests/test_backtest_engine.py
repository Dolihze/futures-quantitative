"""量化回测引擎单元测试：python -m pytest tests -q（或 python tests/test_backtest_engine.py）。

用手工构造的 K 线验证撮合、止盈止损、盈亏比等统计，期望值都是手算的。
"""
import os
import sys

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
from backend.core import backtest_engine as be  # noqa: E402


def bar(time, o, h, l, c):
    return {"time": time, "open": o, "high": h, "low": l, "close": c, "volume": 1}


def run_with_signals(bars, signals, symbol="FU2611", lots=1):
    """临时注册一个按给定信号开仓的策略并回测。"""

    @be.register(id="_t", name="t", description="t", created="2000-01-01 00:00")
    def _s(b, ctx):
        return signals

    try:
        return be.run_backtest(bars, "_t", symbol, lots)
    finally:
        be.STRATEGIES.pop("_t", None)


def test_long_take_profit_and_short_stop_loss():
    # FU: tickSize=1, multiplier=10，1 手一个价位 = 10 元
    bars = [
        bar("2026-10-20 09:05:00", 100, 100, 100, 100),  # 做多信号，收盘 100 开仓；TP=110 SL=90
        bar("2026-10-20 09:10:00", 100, 111, 99, 105),   # 最高 111 >= 110 -> 止盈 +10 价位 = +100 元
        bar("2026-10-20 09:15:00", 105, 105, 105, 105),  # 做空信号，收盘 105 开仓；TP=95 SL=115
        bar("2026-10-20 09:20:00", 105, 116, 104, 110),  # 最高 116 >= 115 -> 止损 -10 价位 = -100 元
    ]
    sig = [be.Signal("long", 10, 10), None, be.Signal("short", 10, 10), None]
    r = run_with_signals(bars, sig)
    t = r["trades"]
    assert len(t) == 2
    assert (t[0]["side"], t[0]["reason"], t[0]["exitPrice"], t[0]["profit"]) == ("long", "止盈", 110, 100.0)
    assert (t[1]["side"], t[1]["reason"], t[1]["exitPrice"], t[1]["profit"]) == ("short", "止损", 115, -100.0)
    s = r["stats"]
    assert s["tradeCount"] == 2 and s["winRate"] == 50.0 and s["totalProfit"] == 0.0
    assert s["plRatio"] == 1.0  # 平均盈利 100 / 平均亏损 100
    assert r["equity"][-1]["equity"] == be.INITIAL_CAPITAL


def test_same_bar_hits_both_prefers_stop_loss():
    bars = [
        bar("2026-10-20 09:05:00", 100, 100, 100, 100),
        bar("2026-10-20 09:10:00", 100, 120, 80, 100),  # 同时触及止盈止损，保守按止损
    ]
    r = run_with_signals(bars, [be.Signal("long", 10, 10), None])
    assert r["trades"][0]["reason"] == "止损" and r["trades"][0]["profit"] == -100.0


def test_no_new_entry_while_holding_and_force_close_at_end():
    bars = [
        bar("2026-10-20 09:05:00", 100, 100, 100, 100),
        bar("2026-10-20 09:10:00", 100, 102, 98, 101),   # 持仓中，来的信号被忽略
        bar("2026-10-20 09:15:00", 101, 102, 99, 103),
    ]
    sig = [be.Signal("long", 10, 10), be.Signal("short", 10, 10), None]
    r = run_with_signals(bars, sig, lots=2)
    assert len(r["trades"]) == 1
    t = r["trades"][0]
    assert t["reason"] == "强制平仓" and t["exitPrice"] == 103
    assert t["profit"] == 3 * 10 * 2  # 3 个价位 * 乘数 10 * 2 手


def test_stats_pl_ratio_profit_factor_and_drawdown():
    bars = [bar(f"2026-10-20 09:{5 * i:02d}:00", 100, 100, 100, 100) for i in range(1, 6)]
    trades = [
        {"profit": 300.0, "side": "long", "holdBars": 1},
        {"profit": -100.0, "side": "long", "holdBars": 2},
        {"profit": -100.0, "side": "short", "holdBars": 3},
        {"profit": 100.0, "side": "short", "holdBars": 4},
    ]
    s = be.compute_stats(trades, 10000)
    assert s["winRate"] == 50.0
    assert s["avgWin"] == 200.0 and s["avgLoss"] == 100.0 and s["plRatio"] == 2.0
    assert s["profitFactor"] == 2.0  # 400 / 200
    assert s["maxLossStreak"] == 2 and s["maxWinStreak"] == 1
    assert s["longWinRate"] == 50.0 and s["shortCount"] == 2
    assert be._max_drawdown([10000, 10300, 10200, 10100, 10200]) == (200.0, round(200 / 10300 * 100, 2))
    del bars


def test_no_loss_gives_none_ratio_and_empty_is_safe():
    s = be.compute_stats([{"profit": 50.0, "side": "long", "holdBars": 1}], 10000)
    assert s["plRatio"] is None and s["profitFactor"] is None and s["winRate"] == 100.0
    r = be.run_backtest([], "reversal", "FU2611")
    assert r["stats"]["tradeCount"] == 0 and r["equity"] == []


def test_reversal_strategy_runs_and_trades_only_in_windows():
    import random
    from datetime import datetime, timedelta

    random.seed(3)
    price, bars = 2900.0, []
    t = datetime(2026, 10, 1, 9, 0)
    for _ in range(2500):
        price += random.uniform(-8, 8)
        o, c = price, price + random.uniform(-5, 5)
        bars.append(bar(t.strftime("%Y-%m-%d %H:%M:%S"), o, max(o, c) + random.uniform(0, 3), min(o, c) - random.uniform(0, 3), c))
        t += timedelta(minutes=5)
        if 15 <= t.hour < 21:
            t = t.replace(hour=21, minute=0)
        if t.hour >= 23:
            t = (t + timedelta(days=1)).replace(hour=9, minute=0)
    r = be.run_backtest(bars, "reversal", "FU2611", 5)
    assert r["stats"]["tradeCount"] == len(r["trades"])
    for tr in r["trades"]:
        assert tr["entryTime"][11:16] in ("09:05", "13:35", "21:05")
        assert tr["entryIndex"] <= tr["exitIndex"]
    # 每个交易日的每个时段最多开一单
    slots = [(tr["entryTime"][:10], tr["entryTime"][11:16]) for tr in r["trades"]]
    assert len(slots) == len(set(slots))


def _rev_run(monkeypatch, bars, red_idx=(), green_idx=()):
    n = len(bars)
    var9 = [1.0 if i in green_idx else 0.0 for i in range(n)]
    var9l = [1.0 if i in red_idx else 0.0 for i in range(n)]
    monkeypatch.setattr(be, "reversal_indicator", lambda b: (var9, var9l))
    return be.run_backtest(bars, "reversal", "FU2611", 3)


def test_reversal_only_opens_at_round_time_and_holds_to_close(monkeypatch):
    # FU：1 跳 = 1，50 跳 = 50；红柱在 09:05 做多，开仓 1000，TP=1050 SL=950
    bars = [
        flat("2026-10-20 09:04:00", 1000),
        flat("2026-10-20 09:05:00", 1000),
        bar("2026-10-20 10:00:00", 1000, 1040, 960, 1010),   # 未触及止盈止损
        bar("2026-10-20 11:30:00", 1010, 1020, 1000, 1015),  # 收盘平仓
        flat("2026-10-20 13:35:00", 1015),                   # 此轮无信号 -> 不开仓
        flat("2026-10-20 15:00:00", 1015),
    ]
    r = _rev_run(monkeypatch, bars, red_idx={0, 1})  # idx0 非开仓时点（忽略）；idx1 开仓；idx4 无红柱 -> 不开仓
    t = r["trades"]
    assert len(t) == 1
    assert (t[0]["side"], t[0]["entryTime"][11:16], t[0]["entryPrice"]) == ("long", "09:05", 1000)
    assert (t[0]["reason"], t[0]["exitTime"][11:16], t[0]["exitPrice"], t[0]["profit"]) == ("收盘平仓", "11:30", 1015, 15 * 10 * 3)
    assert (t[0]["takeProfit"], t[0]["stopLoss"]) == (1050, 950)


def test_reversal_green_short_take_profit_and_stop_loss(monkeypatch):
    bars = [
        flat("2026-10-20 09:05:00", 1000),                    # 绿柱做空 TP=950 SL=1050
        bar("2026-10-20 09:10:00", 1000, 1010, 940, 960),     # low<=950 -> 止盈
        flat("2026-10-20 13:35:00", 1000),                    # 绿柱做空
        bar("2026-10-20 13:40:00", 1000, 1055, 990, 1050),    # high>=1050 -> 止损
        flat("2026-10-20 21:05:00", 1000),                    # 红柱做多
        bar("2026-10-20 21:10:00", 1000, 1060, 940, 1000),    # 同根触及两者 -> 止损
    ]
    r = _rev_run(monkeypatch, bars, red_idx={4}, green_idx={0, 2})
    t = r["trades"]
    assert [(x["side"], x["reason"], x["exitPrice"]) for x in t] == [
        ("short", "止盈", 950), ("short", "止损", 1050), ("long", "止损", 950)]


def test_reversal_one_round_only_even_after_stop_and_conflicting_signal_skipped(monkeypatch):
    bars = [
        flat("2026-10-20 09:05:00", 1000),
        bar("2026-10-20 09:10:00", 1000, 1000, 940, 945),     # 多头止损
        flat("2026-10-20 09:15:00", 945),                     # 非开仓时点，即使有红柱也不再开
        flat("2026-10-20 13:35:00", 1000),                    # 红绿同时 -> 不开仓
        flat("2026-10-20 15:00:00", 1000),
    ]
    r = _rev_run(monkeypatch, bars, red_idx={0, 2, 3}, green_idx={3})
    assert len(r["trades"]) == 1 and r["trades"][0]["reason"] == "止损"


def test_reversal_registered_as_managed_one_minute_strategy():
    sdef = be.STRATEGIES["reversal"]
    assert sdef.managed and sdef.period == "1"
    assert "50 跳" in sdef.description and "11:30" in sdef.description


def test_slice_recent_days_and_registry():
    bars = [bar("2026-10-01 09:05:00", 1, 1, 1, 1), bar("2026-10-20 09:05:00", 1, 1, 1, 1), bar("2026-10-25 09:05:00", 1, 1, 1, 1)]
    assert [b["time"][:10] for b in be.slice_recent_days(bars, 7)] == ["2026-10-20", "2026-10-25"]
    ids = [s["id"] for s in be.list_strategies()]
    assert "reversal" in ids


def test_instrument_config_by_contract_code():
    # 合约参数按品种字母取：fu2611 / SHFE.fu2611 / FU0 都是燃料油
    assert be.product_code("fu2611") == "FU" and be.product_code("SHFE.fu2611") == "FU" and be.product_code("FU0") == "FU"
    au = be.get_instrument_config("au2612")
    assert (au["tickSize"], au["multiplier"]) == (0.02, 1000)
    assert be.get_instrument_config("zz9999") == be.DEFAULT_INSTRUMENT   # 目录外品种走默认参数
    for code, cfg in be.INSTRUMENT_CONFIG.items():
        assert cfg["tickSize"] > 0 and cfg["multiplier"] > 0, code
    assert be.contract_name("fu2611") == "燃料油 FU2611" and be.contract_name("SHFE.rb2610") == "螺纹钢 RB2610"
    assert be.contract_name("zz9999") == "ZZ9999"


def _tick_csv(symbol, day_prices):
    """造一份 tick CSV（time 为 YYYYMMDDHHMMSSmmm，volume 为当日累计）。day_prices: [(YYYYMMDD, [(HHMMSS, price, cum_vol), ...])]"""
    rows = ["symbol,name,time,current,volume,money,position"]
    for day, ticks in day_prices:
        for hms, price, cum in ticks:
            rows.append(f"{symbol},测试,{day}{hms}000,{price},{cum},{cum * price * 10},1000")
    return ("\n".join(rows) + "\n").encode("utf-8")


def _with_depth_dir(tmp_path, monkeypatch, files):
    """把 depth_files 指到临时目录并写入 {文件名: bytes}，清掉 K 线缓存。"""
    from backend.services import depth_service, kline_store, tick_store
    monkeypatch.setenv("DEPTH_FILES_DIR", str(tmp_path))
    for name, content in files.items():
        (tmp_path / name).write_bytes(content)
    tick_store.reset_state()
    depth_service.migrate_legacy()   # 夹具写的是 CSV：同步迁入行情库（回测只读库，不碰遗留 CSV）
    kline_store.clear_cache()
    return kline_store


def test_kline_store_aggregates_ticks_with_end_time_stamps(tmp_path, monkeypatch):
    # 09:00:10 / 09:00:50 在同一根 1 分钟线（标 09:01），09:01:20 在下一根（标 09:02）；5 分钟线都落在 09:05
    csv = _tick_csv("fu2611", [("20261020", [("090010", 100, 10), ("090050", 102, 30), ("090120", 99, 45), ("090430", 101, 60)])])
    ks = _with_depth_dir(tmp_path, monkeypatch, {"fu2611_20261020.csv": csv})
    one = ks.fetch_bars("fu2611", "1")
    assert [b["time"] for b in one] == ["2026-10-20 09:01:00", "2026-10-20 09:02:00", "2026-10-20 09:05:00"]
    first = one[0]
    assert (first["open"], first["high"], first["low"], first["close"]) == (100, 102, 100, 102)
    assert first["volume"] == 30 and one[1]["volume"] == 15 and one[2]["volume"] == 15   # 累计量差分成增量
    five = ks.fetch_bars("SHFE.FU2611", "5")   # 大小写 / 交易所前缀都能匹配
    assert len(five) == 1 and five[0]["time"] == "2026-10-20 09:05:00"
    assert (five[0]["open"], five[0]["high"], five[0]["low"], five[0]["close"]) == (100, 102, 99, 101)
    assert five[0]["volume"] == 60


def test_kline_store_missing_contract_and_bad_period(tmp_path, monkeypatch):
    from backend.errors import ApiError
    ks = _with_depth_dir(tmp_path, monkeypatch, {})
    for args, status in ((("fu2611", "5"), 404), (("fu2611", "7"), 400)):
        try:
            ks.fetch_bars(*args)
        except ApiError as e:
            assert e.status == status
            if status == 404:
                assert "数据库管理" in e.message   # 提示去导入
        else:
            raise AssertionError("应该抛 ApiError")
    assert ks.list_contracts() == []


def test_kline_store_cache_invalidates_when_files_change(tmp_path, monkeypatch):
    day1 = _tick_csv("fu2611", [("20261020", [("090010", 100, 10), ("090120", 101, 20)])])
    ks = _with_depth_dir(tmp_path, monkeypatch, {"fu2611_20261020.csv": day1})
    assert len(ks.fetch_bars("fu2611", "1")) == 2
    # 再导入第二个交易日：同一合约的文件合并成一条时间线，缓存按文件签名自动失效
    day2 = _tick_csv("fu2611", [("20261021", [("090010", 105, 10), ("090120", 106, 20)])])
    (tmp_path / "fu2611_20261021.csv").write_bytes(day2)
    from backend.services import depth_service
    depth_service.migrate_legacy()
    bars = ks.fetch_bars("fu2611", "1")
    assert [b["time"][:10] for b in bars] == ["2026-10-20"] * 2 + ["2026-10-21"] * 2
    c = ks.list_contracts()
    assert len(c) == 1 and c[0]["symbol"] == "FU2611" and c[0]["dayCount"] == 2 and c[0]["spanDays"] == 2


def test_contract_span_days_matches_backtest_available_days(tmp_path, monkeypatch):
    """回归：回测页「全部(N天)」用合约列表的 spanDays，回测后用 coverage.availableDays，两者必须同一口径（自然日），
    否则进页面显示「全部(100天)」，回测后变「全部(151天)」、选中项还跳档。
    10-16（周五）和 10-20（周一）：交易日 2 个，自然日跨度 5 天。"""
    from backend import app as backend
    ks = _with_depth_dir(tmp_path, monkeypatch, {
        "fu2611_20261016.csv": _tick_csv("fu2611", [("20261016", [("090010", 100, 10), ("090120", 101, 20)])]),
        "fu2611_20261020.csv": _tick_csv("fu2611", [("20261020", [("090010", 105, 10), ("090120", 106, 20)])]),
    })
    c = ks.list_contracts()[0]
    assert c["dayCount"] == 2 and c["spanDays"] == 5
    r = backend.app.test_client().get("/api/backtest/run?strategy=reversal&symbol=fu2611&days=30").get_json()
    assert r["coverage"]["availableDays"] == c["spanDays"]


def test_contract_span_days_night_session_matches_backtest(tmp_path, monkeypatch):
    """回归：夜盘属于下一个交易日（10-20 周二 21:00 的夜盘算 10-21），但 K 线 time 是真实时间。
    若 spanDays 按交易日首尾算，会比回测的 availableDays 多 1 天（进页面「全部(152天)」，回测后变「全部(151天)」）。"""
    from backend import app as backend
    ks = _with_depth_dir(tmp_path, monkeypatch, {
        "fu2611_20261019_20261021.csv": _tick_csv("fu2611", [
            ("20261019", [("090010", 100, 10), ("090120", 101, 20)]),
            ("20261021", [("205910", 105, 10), ("210120", 106, 20)]),
        ]),
    })
    c = ks.list_contracts()[0]
    r = backend.app.test_client().get("/api/backtest/run?strategy=reversal&symbol=fu2611&days=30").get_json()
    assert r["coverage"]["availableDays"] == c["spanDays"]


def test_backtest_api_uses_local_library_contracts(tmp_path, monkeypatch):
    """回测接口按 symbol 取本地库 K 线：symbol 必填；未导入的合约 404 并提示导入；每个合约用自己品种的乘数结算。"""
    from backend import app as backend
    ks = _with_depth_dir(tmp_path, monkeypatch, {
        "fu2611_20261020.csv": _tick_csv("fu2611", [("20261020", [("090010", 100, 10), ("090120", 101, 20), ("090230", 99, 30)])]),
        "au2612_20261020.csv": _tick_csv("au2612", [("20261020", [("090010", 500, 10), ("090120", 501, 20)])]),
    })
    client = backend.app.test_client()

    cs = client.get("/api/backtest/contracts").get_json()
    assert cs["success"] and [c["symbol"] for c in cs["data"]] == ["AU2612", "FU2611"] and cs["default"] == "AU2612"
    assert {c["symbol"]: c["label"] for c in cs["data"]} == {"AU2612": "沪金 AU2612", "FU2611": "燃料油 FU2611"}

    k = client.get("/api/backtest/kline?symbol=fu2611&period=1&days=30").get_json()
    assert k["success"] and k["symbol"] == "fu2611" and k["symbolName"] == "燃料油 FU2611" and k["count"] == 3
    d = client.get("/api/backtest/kline?symbol=fu2611&period=1440&days=30").get_json()   # 日K：一个交易日一根
    assert d["success"] and d["count"] == 1 and d["data"][0]["time"] == "2026-10-20 15:00:00"
    assert d["data"][0]["high"] == 101 and d["data"][0]["low"] == 99
    r = client.get("/api/backtest/run?strategy=reversal&symbol=au2612&days=30").get_json()
    assert r["success"] and r["symbol"] == "au2612" and r["symbolName"] == "沪金 AU2612" and "product" not in r
    o = client.get("/api/backtest/overview?symbol=fu2611&days=30").get_json()
    assert o["success"] and o["symbol"] == "fu2611" and o["data"]

    assert client.get("/api/backtest/overview?days=30").status_code == 400            # 没选合约
    assert client.get("/api/backtest/kline?symbol=fu2611&period=7").status_code == 400
    for url in ("/api/backtest/overview?symbol=rb2610", "/api/backtest/kline?symbol=rb2610&period=5",
                "/api/backtest/run?strategy=reversal&symbol=rb2610"):
        miss = client.get(url)
        assert miss.status_code == 404 and "数据库管理" in miss.get_json()["message"], url


def test_data_coverage_reports_truncation():
    # 数据只覆盖 10-20 ~ 10-25，共 6 个自然日
    bars = [bar("2026-10-20 09:05:00", 1, 1, 1, 1), bar("2026-10-25 09:05:00", 1, 1, 1, 1)]
    assert be.span_days(bars) == 6 and be.span_days([]) == 0
    c = be.data_coverage(bars, 90)
    assert c["availableDays"] == 6 and c["usedDays"] == 6 and c["truncated"] is True and c["requestedDays"] == 90
    assert c["dataFrom"].startswith("2026-10-20") and c["dataTo"].startswith("2026-10-25")
    ok = be.data_coverage(bars, 3)
    assert ok["usedDays"] == 3 and ok["truncated"] is False
    assert be.data_coverage([], 30)["truncated"] is False


def test_api_returns_coverage_so_60_and_90_are_not_silently_identical(monkeypatch):
    from backend import app as backend
    from backend.services import backtest_service

    # 本地库只有约 3 周数据：构造 21 天数据，每天 1 根
    bars = [bar(f"2026-10-{d:02d} 09:05:00", 100, 100, 100, 100) for d in range(1, 22)]
    monkeypatch.setattr(backtest_service, "fetch_backtest_bars", lambda symbol, period: bars)
    client = backend.app.test_client()
    o30 = client.get("/api/backtest/overview?symbol=fu2611&days=30").get_json()
    o90 = client.get("/api/backtest/overview?symbol=fu2611&days=90").get_json()
    r90 = client.get("/api/backtest/run?strategy=reversal&symbol=fu2611&days=90").get_json()
    r7 = client.get("/api/backtest/run?strategy=reversal&symbol=fu2611&days=7").get_json()
    assert o30["availableDays"] == 21 and o90["availableDays"] == 21
    cov = o90["data"][0]["coverage"]
    assert cov["truncated"] and cov["requestedDays"] == 90 and cov["usedDays"] == 21
    assert r90["coverage"]["truncated"] and len(r90["kline"]) == 21
    assert not r7["coverage"]["truncated"] and len(r7["kline"]) == 8  # 末日往前 7 天（含端点）

def test_pnl_uses_each_products_multiplier():
    bars = [
        bar("2026-10-20 09:05:00", 100, 100, 100, 100),
        bar("2026-10-20 09:10:00", 100, 100, 100, 103),
    ]
    sig = [be.Signal("long", 100, 100), None]
    # 数据结束强平：多 3 个价位；FU 乘数 10、AU 乘数 1000
    assert run_with_signals(bars, sig, symbol="FU0", lots=1)["trades"][0]["profit"] == 30.0
    assert run_with_signals(bars, sig, symbol="AU0", lots=1)["trades"][0]["profit"] == 3000.0


# ----------------------------------------------------------------------------
# 引擎扩展：限价挂单 / 绝对止损价 / 不设止盈
# ----------------------------------------------------------------------------

def tbar(i, o, h, l, c):
    return bar(f"2026-10-20 09:{i:02d}:00", o, h, l, c)


def test_limit_order_fills_on_later_bar_with_absolute_stop_and_no_take_profit():
    bars = [
        tbar(1, 100, 100, 100, 100),   # 信号：在 95 挂多单，止损 90，不设止盈
        tbar(2, 100, 120, 99, 118),    # 最低 99 > 95，没成交
        tbar(3, 118, 118, 94, 96),     # 最低 94 <= 95，95 成交；成交当根没打到止损 90
        tbar(4, 96, 200, 96, 199),     # 涨到 200：没有止盈，继续持有
        tbar(5, 199, 199, 89, 90),     # 跌破 90，止损出局
    ]
    sig = [be.Signal("long", None, 5, "t", entry_price=95, stop_price=90), None, None, None, None]
    t = run_with_signals(bars, sig)["trades"]
    assert len(t) == 1
    assert t[0]["entryPrice"] == 95 and t[0]["entryIndex"] == 2
    assert t[0]["takeProfit"] is None and t[0]["stopLoss"] == 90
    assert t[0]["reason"] == "止损" and t[0]["exitPrice"] == 90 and t[0]["profit"] == -50.0


def test_limit_order_cannot_fill_on_signal_bar():
    bars = [
        tbar(1, 100, 100, 90, 100),    # 信号当根最低 90 已低于挂单价 95，但信号收盘才产生，不能用本根成交
        tbar(2, 100, 101, 99, 100),
    ]
    sig = [be.Signal("long", None, 5, "t", entry_price=95, stop_price=90), None]
    assert run_with_signals(bars, sig)["trades"] == []


def test_limit_order_gap_fills_at_open():
    bars = [
        tbar(1, 100, 100, 100, 100),
        tbar(2, 90, 92, 88, 91),       # 跳空低开到 90，已低于挂单价 95：按开盘价 90 成交（不是 95）
        tbar(3, 91, 100, 91, 99),
    ]
    sig = [be.Signal("long", None, 10, "t", entry_price=95, stop_price=80), None, None]
    t = run_with_signals(bars, sig)["trades"]
    assert t[0]["entryPrice"] == 90 and t[0]["reason"] == "强制平仓" and t[0]["profit"] == 90.0


def test_limit_order_filled_and_stopped_in_same_bar():
    bars = [
        tbar(1, 100, 100, 100, 100),
        tbar(2, 100, 100, 92, 93),     # 先触及挂单价 95 成交，同一根最低 92 未破止损 90：持有
        tbar(3, 93, 93, 85, 88),       # 跌破止损 90
    ]
    sig = [be.Signal("long", None, 5, "t", entry_price=95, stop_price=90), None, None]
    t = run_with_signals(bars, sig)["trades"]
    assert len(t) == 1 and t[0]["entryIndex"] == 1 and t[0]["exitIndex"] == 2 and t[0]["profit"] == -50.0


def test_limit_order_filled_bar_that_also_breaks_stop_is_cancelled_not_filled():
    """成交当根若同时破了止损位：无法判断先后，保守地作废，不会出现“成交即止损”的假成交。"""
    bars = [tbar(1, 100, 100, 100, 100), tbar(2, 100, 100, 85, 88)]
    sig = [be.Signal("long", None, 5, "t", entry_price=95, stop_price=90), None]
    assert run_with_signals(bars, sig)["trades"] == []


def test_limit_order_cancelled_when_stop_level_broken_first():
    bars = [
        tbar(1, 100, 100, 100, 100),
        tbar(2, 100, 100, 85, 86),     # 同一根既到挂单价 95 又破止损 90：无法判断先后，保守作废
        tbar(3, 86, 100, 80, 95),      # 作废之后价格再回来也不会成交
    ]
    sig = [be.Signal("long", None, 5, "t", entry_price=95, stop_price=90), None, None]
    assert run_with_signals(bars, sig)["trades"] == []


def test_limit_order_expires():
    bars = [tbar(1, 100, 100, 100, 100)] + [tbar(i, 100, 101, 99, 100) for i in range(2, 6)] + [
        tbar(6, 100, 100, 90, 92),     # 第 5 根起触价，但挂单只有效 3 根，早已撤单
    ]
    sig = [be.Signal("long", None, 5, "t", entry_price=95, stop_price=90, expire_bars=3), None, None, None, None, None]
    assert run_with_signals(bars, sig)["trades"] == []


def test_short_limit_order_mirrors_long():
    bars = [
        tbar(1, 100, 100, 100, 100),
        tbar(2, 100, 106, 100, 104),   # 最高 106 >= 105，空单 105 成交
        tbar(3, 104, 111, 104, 110),   # 最高 111 >= 止损 110
    ]
    sig = [be.Signal("short", None, 5, "t", entry_price=105, stop_price=110), None, None]
    t = run_with_signals(bars, sig)["trades"]
    assert t[0]["side"] == "short" and t[0]["entryPrice"] == 105 and t[0]["exitPrice"] == 110
    assert t[0]["profit"] == -50.0


def test_no_new_signal_while_order_pending():
    bars = [tbar(1, 100, 100, 100, 100), tbar(2, 100, 101, 99, 100), tbar(3, 100, 101, 99, 100)]
    sig = [
        be.Signal("long", None, 5, "a", entry_price=95, stop_price=90),
        be.Signal("short", 10, 10, "b"),          # 挂单还在等：这个信号被忽略
        None,
    ]
    assert run_with_signals(bars, sig)["trades"] == []


# ----------------------------------------------------------------------------
# 反网格策略（多 / 空），按「跳」计算（FU：tickSize=1，multiplier=10，1 跳 = 1 点 = 每手 10 元）：
#   加仓：价格相对首单价每朝有利方向走 30 跳加 1 手（累计 30、60、90 跳）
#   止损：持仓均价朝不利方向走 50 跳，全部平仓
#   多：首单 1000，加仓价 1030、1060、1090…；只有首单时止损价 950
#   空：首单 1000，加仓价  970、 940、 910…；只有首单时止损价 1050
# ----------------------------------------------------------------------------

def am_run(bars, symbol="FU2611"):
    """反网格策略（多），id 沿用 anti_martingale。lots 对该策略不生效。"""
    return be.run_backtest(bars, "anti_martingale", symbol, lots=5)


def gs_run(bars, symbol="FU2611"):
    """反网格策略（空）。lots 对该策略不生效。"""
    return be.run_backtest(bars, "anti_grid_short", symbol, lots=5)


def flat(time, price):
    return bar(time, price, price, price, price)


def test_margin_rate_catalog_is_kept_for_future_strategies():
    # 反网格已改按跳计算、不再使用保证金率，但目录保留（以后按保证金收益率触发的策略直接取 ctx.margin_rate）
    assert be.get_instrument_config("fu2611")["marginRate"] == 0.20          # FU 5 倍杠杆
    assert be.get_instrument_config("SHFE.FU2701")["marginRate"] == 0.20
    assert be.get_instrument_config("zz9999")["marginRate"] == be.DEFAULT_MARGIN_RATE
    for code, cfg in be.INSTRUMENT_CONFIG.items():
        assert 0 < cfg["marginRate"] < 1, code
    ctx_rate = be.StrategyContext("FU2611", 1, 10, be.get_instrument_config("FU2611")["marginRate"]).margin_rate
    assert ctx_rate == 0.20


def test_anti_grid_registered_as_managed_one_minute_strategies_with_new_names():
    for sid, name in (("anti_martingale", "反网格策略（多）"), ("anti_grid_short", "反网格策略（空）")):
        sdef = be.STRATEGIES[sid]
        assert sdef.period == "1" and sdef.managed and sdef.name == name
        assert sid in [s["id"] for s in be.list_strategies()]
    assert not any("反马丁" in s.name for s in be.STRATEGIES.values())     # 旧名字不再出现


def test_anti_grid_parameters_are_ticks_not_percent():
    assert (be.GW_STEP_TICKS, be.GW_STOP_TICKS) == (30, 50)
    for sid in ("anti_martingale", "anti_grid_short"):
        sdef = be.STRATEGIES[sid]
        text = sdef.description + "".join(f"{k}{v}" for k, v in sdef.params.items())
        assert "30 跳" in text and "50 跳" in text
        assert "保证金" not in text and "杠杆" not in text and "%" not in text     # 不再按保证金收益率描述


# ----------------------------- 策略列表按创建日期由新到旧 -----------------------------

def test_strategies_sorted_by_created_newest_first():
    ids = [s["id"] for s in be.list_strategies()]
    assert ids[:16] == ["lhb_main_follow_grid", "lhb_main_net_grid", "lhb_guotai_net_grid", "lhb_guotai_net", "lhb_guotai_follow", "lhb_huishang", "lhb_pingan",
                        "lhb_short_retail_day", "lhb_eastmoney_day",
                        "lhb_short_retail",
                        "lhb_eastmoney", "open_chase_long", "judged_grid_mr", "judged_grid", "anti_grid_short",
                        "anti_martingale"]   # 最新的在最前
    assert "trend_swing" not in ids and "trend_swing" not in be.STRATEGIES  # 三波段趋势跟随已移除
    assert ids[-1] == "reversal"                                           # 反转信号(11-13) 现在是最旧的
    created = [s["created"] for s in be.list_strategies()]
    assert created == sorted(created, reverse=True) and all(created)
    assert [s.id for s in be.sorted_strategies()] == ids


def test_new_strategy_with_latest_created_goes_first_regardless_of_registration_order():
    @be.register(id="_newest", name="n", description="n", created="2099-01-01 00:00")
    def _a(b, ctx):
        return [None] * len(b)

    @be.register(id="_oldest", name="o", description="o", created="1999-01-01 00:00")
    def _b(b, ctx):
        return [None] * len(b)

    try:
        ids = [s["id"] for s in be.list_strategies()]
        assert ids[0] == "_newest" and ids[-1] == "_oldest"                # 后注册的 _oldest 也排在最后
    finally:
        be.STRATEGIES.pop("_newest", None)
        be.STRATEGIES.pop("_oldest", None)


def test_register_requires_created_date():
    with pytest.raises(ValueError, match="created"):
        be.register(id="_x", name="x", description="x")


def test_same_created_is_ordered_stably_by_id():
    for sid in ("_b", "_a"):
        be.register(id=sid, name=sid, description="d", created="2098-05-05 05:05")(lambda b, c: [None] * len(b))
    try:
        ids = [s["id"] for s in be.list_strategies() if s["id"] in ("_a", "_b")]
        assert ids == ["_b", "_a"] and ids == [s["id"] for s in be.list_strategies() if s["id"] in ("_a", "_b")]
    finally:
        be.STRATEGIES.pop("_a", None)
        be.STRATEGIES.pop("_b", None)


# ----------------------------- 反网格策略（多） -----------------------------

def test_anti_grid_long_adds_every_30_ticks_from_first_entry():
    bars = [
        flat("2026-10-20 09:05:00", 1000),                    # 首单 1000
        bar("2026-10-20 09:06:00", 1000, 1031, 1000, 1031),   # 触及 1030（+30 跳）-> 加第 2 手 @1030
        bar("2026-10-20 09:07:00", 1031, 1062, 1031, 1060),   # 触及 1060（+60 跳，累计不是相对上一笔）-> 加第 3 手 @1060
        bar("2026-10-20 11:30:00", 1060, 1062, 1058, 1050),   # 午前收盘：1050 全部平仓
    ]
    r = am_run(bars)
    t = r["trades"]
    assert [(x["entryPrice"], x["exitPrice"], x["lots"], x["reason"]) for x in t] == [
        (1000, 1050, 1, "收盘平仓"), (1030, 1050, 1, "收盘平仓"), (1060, 1050, 1, "收盘平仓")]
    assert [x["profit"] for x in t] == [500.0, 200.0, -100.0]      # 价差 × 乘数 10 × 1 手
    assert [x["signal"] for x in t] == ["反网格多·首单", "反网格多·第1次加仓", "反网格多·第2次加仓"]
    assert all(x["side"] == "long" and x["exitTime"] == "2026-10-20 11:30:00" for x in t)
    assert r["stats"]["tradeCount"] == 3 and r["stats"]["totalProfit"] == 600.0
    assert r["equity"][-1]["equity"] == be.INITIAL_CAPITAL + 600.0


def test_anti_grid_long_does_not_add_before_30_ticks():
    bars = [
        flat("2026-10-20 09:05:00", 1000),
        bar("2026-10-20 09:06:00", 1000, 1029, 1000, 1029),   # 只涨 29 跳：不加仓
        flat("2026-10-20 11:30:00", 1029),
    ]
    assert [x["entryPrice"] for x in am_run(bars)["trades"]] == [1000]


def test_anti_grid_long_stops_out_when_average_falls_50_ticks():
    bars = [
        flat("2026-10-20 09:05:00", 1000),
        bar("2026-10-20 09:06:00", 1000, 1000, 952, 952),     # low 952 > 950：未触发止损
        bar("2026-10-20 09:07:00", 952, 952, 945, 946),       # low 945 <= 950：按 950 全部止损
        bar("2026-10-20 11:30:00", 946, 1100, 946, 1100),     # 止损后本轮结束，不会重开 / 加仓
    ]
    t = am_run(bars)["trades"]
    assert len(t) == 1
    assert (t[0]["entryPrice"], t[0]["exitPrice"], t[0]["reason"], t[0]["profit"]) == (1000, 950, "止损", -500.0)
    assert t[0]["stopLoss"] == 950 and t[0]["takeProfit"] is None
    assert -t[0]["profit"] == 50 * 10 * 1                          # 50 跳 × 乘数 10 × 1 手


def test_anti_grid_long_stop_price_follows_average_after_adding():
    # 持仓 [1000, 1030]：均价 1015，止损价 = 1015 - 50 = 965
    bars = [
        flat("2026-10-20 09:05:00", 1000),
        bar("2026-10-20 09:06:00", 1000, 1031, 1000, 1031),   # 加仓 @1030
        bar("2026-10-20 09:07:00", 1031, 1031, 960, 962),     # low 960 <= 965：止损，按 965
    ]
    t = am_run(bars)["trades"]
    assert [(x["entryPrice"], x["exitPrice"], x["reason"]) for x in t] == [(1000, 965, "止损"), (1030, 965, "止损")]
    assert [x["profit"] for x in t] == [-350.0, -650.0]
    assert t[0]["stopLoss"] == 965
    # 总浮亏 = 1000 元 = 均价不利 50 跳 × 乘数 10 × 2 手
    assert sum(x["profit"] for x in t) == -(50 * 10 * 2)


def test_anti_grid_long_total_loss_equals_50_ticks_per_lot_at_any_size():
    # 持仓 3 手 [1000, 1030, 1060]：均价 1030，止损价 980；总浮亏 = 50 跳 × 10 × 3 手 = 1500
    bars = [
        flat("2026-10-20 09:05:00", 1000),
        bar("2026-10-20 09:06:00", 1000, 1031, 1000, 1031),
        bar("2026-10-20 09:07:00", 1031, 1062, 1031, 1060),
        bar("2026-10-20 09:08:00", 1060, 1060, 975, 976),
    ]
    t = am_run(bars)["trades"]
    assert [x["entryPrice"] for x in t] == [1000, 1030, 1060]
    assert {x["exitPrice"] for x in t} == {980} and {x["reason"] for x in t} == {"止损"}
    assert sum(x["profit"] for x in t) == -(50 * 10 * 3)


def test_anti_grid_long_stop_checked_before_add_on_same_bar():
    # 同一根 K 线既触及加仓价 1030 又击穿止损价 950：无法判断先后，保守先止损，这根里的加仓不计
    bars = [
        flat("2026-10-20 09:05:00", 1000),
        bar("2026-10-20 09:06:00", 1000, 1040, 940, 1000),
    ]
    t = am_run(bars)["trades"]
    assert len(t) == 1 and t[0]["reason"] == "止损" and t[0]["exitPrice"] == 950


def test_anti_grid_long_multiple_levels_in_one_bar_and_gap_fills_at_open():
    # 开盘 1075 已越过加仓价 1030 / 1060：这两级按开盘价 1075 成交；
    # high 1100 也触及第 3 级 1090，按 max(1090, 开盘 1075) = 1090 成交；第 4 级 1120 未触及
    bars = [
        flat("2026-10-20 09:05:00", 1000),
        bar("2026-10-20 09:06:00", 1075, 1100, 1075, 1095),
        flat("2026-10-20 11:30:00", 1095),
    ]
    t = am_run(bars)["trades"]
    assert [x["entryPrice"] for x in t] == [1000, 1075, 1075, 1090]


def test_anti_grid_long_gap_through_stop_fills_at_open():
    # 开盘直接跳空到止损价 950 之下（930）：按开盘价 930 平仓，亏得比止损价更多
    bars = [flat("2026-10-20 09:05:00", 1000), bar("2026-10-20 09:06:00", 930, 931, 928, 929)]
    t = am_run(bars)["trades"]
    assert (t[0]["exitPrice"], t[0]["reason"], t[0]["profit"]) == (930, "止损", -700.0)


def test_anti_grid_ticks_scale_with_each_products_tick_size():
    # 沪金 AU：tick = 0.02，30 跳 = 0.6 元，50 跳 = 1.0 元；乘数 1000，1 跳 = 20 元/手
    bars = [
        flat("2026-10-20 09:05:00", 500.00),
        bar("2026-10-20 09:06:00", 500.00, 500.61, 500.00, 500.61),   # 触及 500.60（+30 跳）-> 加仓
        flat("2026-10-20 11:30:00", 500.61),
    ]
    t = am_run(bars, "AU2612")["trades"]
    assert [x["entryPrice"] for x in t] == [500.0, 500.6]
    stop = am_run([flat("2026-10-20 09:05:00", 500.00), bar("2026-10-20 09:06:00", 500, 500, 498.9, 499)],
                  "AU2612")["trades"]
    assert (stop[0]["exitPrice"], stop[0]["reason"], stop[0]["profit"]) == (499.0, "止损", -1000.0)   # 50 跳 × 20 元
    # 螺纹钢 RB（tick=1）：同样的价格点数 30 跳 = 30 元
    assert [x["entryPrice"] for x in am_run([
        flat("2026-10-20 09:05:00", 1000), bar("2026-10-20 09:06:00", 1000, 1031, 1000, 1031),
        flat("2026-10-20 11:30:00", 1031)], "RB2610")["trades"]] == [1000, 1030]


def test_anti_grid_no_longer_depends_on_margin_rate():
    # 保证金率不同的品种，只要 tick 相同，结果完全一样（以前按保证金收益率时，RB 12% 和 FU 20% 的加仓价不同）
    bars = [
        flat("2026-10-20 09:05:00", 1000),
        bar("2026-10-20 09:06:00", 1000, 1031, 940, 1000),
        bar("2026-10-20 09:07:00", 1000, 1031, 1000, 1031),
        flat("2026-10-20 11:30:00", 1031),
    ]
    assert be.get_instrument_config("RB2610")["marginRate"] != be.get_instrument_config("FU2611")["marginRate"]
    for run in (am_run, gs_run):
        rb = [(x["entryPrice"], x["exitPrice"], x["reason"]) for x in run(bars, "RB2610")["trades"]]
        fu = [(x["entryPrice"], x["exitPrice"], x["reason"]) for x in run(bars, "FU2611")["trades"]]
        assert rb == fu


# ----------------------------- 带判断的反网格策略：前 5 分钟涨 -> 空，跌 -> 多 -----------------------------

def jg_run(bars, symbol="FU2611"):
    return be.run_backtest(bars, "judged_grid", symbol, lots=5)


def test_judged_grid_registered_as_managed_one_minute_strategy():
    sdef = be.STRATEGIES["judged_grid"]
    assert sdef.period == "1" and sdef.managed and sdef.name == "带判断的反网格策略"
    assert "judged_grid" in [s["id"] for s in be.list_strategies()]
    text = sdef.description + "".join(f"{k}{v}" for k, v in sdef.params.items())
    assert "30 跳" in text and "50 跳" in text and "11:30" in text


def test_judged_grid_rise_in_first_5_minutes_goes_short_and_grid_works():
    bars = [
        bar("2026-10-20 09:01:00", 1000, 1002, 999, 1001),    # 第一根：开盘价 1000
        flat("2026-10-20 09:02:00", 1003),
        flat("2026-10-20 09:03:00", 1004),
        flat("2026-10-20 09:04:00", 1004),
        flat("2026-10-20 09:05:00", 1005),                    # 收盘 1005 > 1000：上涨 -> 做空，首单 1005
        bar("2026-10-20 09:06:00", 1005, 1005, 974, 974),     # 触及 975（-30 跳）-> 加第 2 手 @975
        bar("2026-10-20 11:30:00", 974, 975, 970, 970),       # 收盘平仓 970
    ]
    t = jg_run(bars)["trades"]
    assert [(x["side"], x["entryPrice"], x["exitPrice"], x["reason"]) for x in t] == [
        ("short", 1005, 970, "收盘平仓"), ("short", 975, 970, "收盘平仓")]
    assert [x["signal"] for x in t] == ["判断网格空·首单", "判断网格空·第1次加仓"]


def test_judged_grid_fall_in_first_5_minutes_goes_long_and_stops_out():
    bars = [
        bar("2026-10-20 09:01:00", 1000, 1001, 995, 996),
        flat("2026-10-20 09:05:00", 990),                     # 收盘 990 < 开盘 1000：下跌 -> 做多，首单 990
        bar("2026-10-20 09:06:00", 990, 990, 939, 940),       # 低点 939 <= 止损 940（-50 跳）-> 止损
    ]
    t = jg_run(bars)["trades"]
    assert [(x["side"], x["entryPrice"], x["exitPrice"], x["reason"], x["signal"]) for x in t] == [
        ("long", 990, 940, "止损", "判断网格多·首单")]
    assert t[0]["profit"] == -500.0


def test_judged_grid_flat_first_5_minutes_skips_round_but_other_rounds_still_trade():
    bars = [
        bar("2026-10-20 09:01:00", 1000, 1000, 1000, 1000),
        flat("2026-10-20 09:05:00", 1000),                    # 持平：本轮不开仓
        flat("2026-10-20 11:30:00", 1000),
        bar("2026-10-20 13:31:00", 1000, 1000, 999, 999),
        flat("2026-10-20 13:35:00", 990),                     # 下跌 -> 做多
        flat("2026-10-20 15:00:00", 995),
    ]
    t = jg_run(bars)["trades"]
    assert len(t) == 1 and t[0]["side"] == "long" and t[0]["entryTime"][11:16] == "13:35"
    assert (t[0]["exitPrice"], t[0]["reason"]) == (995, "收盘平仓")


def test_judged_grid_direction_decided_per_round_and_night_round_works():
    bars = [
        bar("2026-10-20 09:01:00", 1000, 1000, 1000, 1000),
        flat("2026-10-20 09:05:00", 1010),                    # 日盘上涨 -> 空
        flat("2026-10-20 11:30:00", 1000),                    # 空头盈利 10 价位
        bar("2026-10-20 13:31:00", 1000, 1000, 1000, 1000),
        flat("2026-10-20 13:35:00", 990),                     # 下午下跌 -> 多
        flat("2026-10-20 15:00:00", 1000),                    # 多头盈利 10 价位
        bar("2026-10-20 21:01:00", 1000, 1000, 1000, 1000),
        flat("2026-10-20 21:05:00", 1020),                    # 夜盘上涨 -> 空
        flat("2026-10-20 23:00:00", 1010),
    ]
    t = jg_run(bars)["trades"]
    assert [(x["side"], x["entryTime"][11:16], x["exitTime"][11:16]) for x in t] == [
        ("short", "09:05", "11:30"), ("long", "13:35", "15:00"), ("short", "21:05", "23:00")]
    assert [x["profit"] for x in t] == [100.0, 100.0, 100.0]


def test_judged_grid_missing_first_bar_skips_round():
    bars = [flat("2026-10-20 09:05:00", 1010), flat("2026-10-20 11:30:00", 1000)]   # 没有 09:01 那根
    assert jg_run(bars)["trades"] == []


# ------------ 网格策略（id judged_grid_mr）：往不利方向每 30 跳加 1 手，均价有利 30 跳止盈，无止损 ------------
# FU：tickSize=1，multiplier=10。做空首单 1005：加仓价 1035、1065 …；做多首单 990：加仓价 960、930 …

def mr_run(bars, symbol="FU2611"):
    return be.run_backtest(bars, "judged_grid_mr", symbol, lots=5)


def _up_open(day="2026-10-20", first="09:01", at="09:05", close=1005):
    """前 5 分钟上涨（开盘 1000 -> 收盘 close）的开盘两根 K 线 -> 做空。"""
    return [bar(f"{day} {first}:00", 1000, 1000, 1000, 1000), flat(f"{day} {at}:00", close)]


def _down_open(day="2026-10-20", first="09:01", at="09:05", close=990):
    return [bar(f"{day} {first}:00", 1000, 1000, 1000, 1000), flat(f"{day} {at}:00", close)]


def test_judged_grid_mr_registered_as_managed_one_minute_strategy():
    sdef = be.STRATEGIES["judged_grid_mr"]
    assert sdef.period == "1" and sdef.managed and sdef.name == "网格策略"
    assert "带判断的网格策略（逆势加仓）" not in [s.name for s in be.STRATEGIES.values()]   # 旧名字不再出现
    assert (be.JM_STEP_TICKS, be.JM_TP_TICKS) == (30, 30)
    text = sdef.description + "".join(f"{k}{v}" for k, v in sdef.params.items())
    assert "30 跳" in text and "不设止损" in text and "11:30" in text


def test_judged_grid_mr_short_adds_against_and_takes_profit_on_average():
    bars = _up_open() + [
        bar("2026-10-20 09:06:00", 1005, 1035, 1005, 1030),   # 涨到 1035（+30 跳）-> 加第 2 手空 @1035；均价 1020，止盈价 990
        bar("2026-10-20 09:07:00", 1030, 1030, 989, 995),     # 低点 989 <= 990 -> 全部止盈 @990
    ]
    t = mr_run(bars)["trades"]
    assert [(x["side"], x["entryPrice"], x["exitPrice"], x["reason"]) for x in t] == [
        ("short", 1005, 990, "止盈"), ("short", 1035, 990, "止盈")]
    assert [x["profit"] for x in t] == [150.0, 450.0]           # 空头：(开仓价 - 平仓价) × 10 × 1 手；均价 1020 -> 990 止盈
    assert [x["signal"] for x in t] == ["逆势网格空·首单", "逆势网格空·第1次加仓"]
    assert all(x["stopLoss"] is None for x in t) and t[0]["takeProfit"] == 990


def test_judged_grid_mr_long_adds_down_and_takes_profit_without_adding():
    bars = _down_open() + [
        bar("2026-10-20 09:06:00", 990, 1000, 989, 1000),     # 首单 990，止盈价 1020；没跌到 960，也没到 1020
        bar("2026-10-20 09:07:00", 1000, 1021, 1000, 1020),   # 高点 1021 >= 1020 -> 止盈 @1020
    ]
    t = mr_run(bars)["trades"]
    assert [(x["side"], x["entryPrice"], x["exitPrice"], x["reason"], x["profit"]) for x in t] == [
        ("long", 990, 1020, "止盈", 300.0)]


def test_judged_grid_mr_does_not_add_before_30_ticks_against():
    bars = _up_open() + [
        bar("2026-10-20 09:06:00", 1005, 1034, 1005, 1034),   # 只涨 29 跳：不加仓
        flat("2026-10-20 11:30:00", 1034),                    # 收盘平仓
    ]
    t = mr_run(bars)["trades"]
    assert [(x["entryPrice"], x["exitPrice"], x["reason"]) for x in t] == [(1005, 1034, "收盘平仓")]
    assert t[0]["profit"] == -290.0


def test_judged_grid_mr_no_stop_loss_keeps_adding_until_close_flat_at_close_price():
    bars = _down_open() + [                                    # 做多首单 990
        bar("2026-10-20 09:06:00", 990, 990, 960, 960),        # 960 -> 第 2 手
        bar("2026-10-20 09:07:00", 960, 960, 930, 930),        # 930 -> 第 3 手
        bar("2026-10-20 09:08:00", 930, 930, 800, 800),        # 暴跌：没有止损，一路加仓
        bar("2026-10-20 11:30:00", 800, 800, 800, 800),        # 收盘平仓 800（这根只平仓、不再加仓）
    ]
    t = mr_run(bars)["trades"]
    # 首单 990；加仓价 990-30k：960、930、900、870、840、810，收盘 800 全平
    assert [x["entryPrice"] for x in t] == [990, 960, 930, 900, 870, 840, 810]
    assert {x["reason"] for x in t} == {"收盘平仓"} and {x["exitPrice"] for x in t} == {800}
    assert all(x["side"] == "long" and x["lots"] == 1 for x in t)


def test_judged_grid_mr_same_bar_takes_profit_before_adding():
    # 首单 1005（空），止盈价 975。同一根 K 线既触及 975（止盈）又触及 1035（加仓）：保守先止盈，不加仓
    bars = _up_open() + [bar("2026-10-20 09:06:00", 1005, 1040, 970, 1000)]
    t = mr_run(bars)["trades"]
    assert [(x["entryPrice"], x["exitPrice"], x["reason"]) for x in t] == [(1005, 975, "止盈")]


def test_judged_grid_mr_add_does_not_take_profit_on_the_same_bar():
    # 这根 K 线触及 1035 加仓后均价变为 1020、止盈价 990；本根低点 980 虽然低于 990，但先后顺序未知，
    # 刚加的仓不参与本根的止盈判断（原止盈价 975 也没够到）-> 本根不止盈，下一根再判
    bars = _up_open() + [
        bar("2026-10-20 09:06:00", 1005, 1040, 980, 1000),
        bar("2026-10-20 09:07:00", 1000, 1000, 989, 995),      # 低点 989 <= 990 -> 止盈 @990
    ]
    t = mr_run(bars)["trades"]
    assert [(x["entryPrice"], x["exitTime"][11:16], x["exitPrice"], x["reason"]) for x in t] == [
        (1005, "09:07", 990, "止盈"), (1035, "09:07", 990, "止盈")]


def test_judged_grid_mr_gap_through_take_profit_fills_at_open_and_gap_add_at_open():
    # 开盘跳空越过止盈价：按开盘价止盈（对自己更有利）
    t = mr_run(_down_open() + [bar("2026-10-20 09:06:00", 1030, 1031, 1029, 1030)])["trades"]
    assert (t[0]["entryPrice"], t[0]["exitPrice"], t[0]["reason"]) == (990, 1030, "止盈")
    # 开盘跳空越过加仓价：按开盘价加仓（对自己更不利）
    t = mr_run(_up_open() + [bar("2026-10-20 09:06:00", 1050, 1051, 1049, 1050),
                             flat("2026-10-20 11:30:00", 1050)])["trades"]
    assert [x["entryPrice"] for x in t] == [1005, 1050]


def test_judged_grid_mr_one_round_per_slot_three_rounds_and_flat_skips():
    bars = (_up_open() + [bar("2026-10-20 09:10:00", 1005, 1005, 974, 975),   # 日盘空：止盈 975
                          flat("2026-10-20 09:20:00", 1100),                  # 同一轮止盈后不再开仓、也不会被后面的价格牵动
                          flat("2026-10-20 11:30:00", 1100)]
            + [bar("2026-10-20 13:31:00", 1000, 1000, 1000, 1000), flat("2026-10-20 13:35:00", 1000),  # 持平：不开仓
               flat("2026-10-20 15:00:00", 1000)]
            + _down_open(first="21:01", at="21:05")                           # 夜盘多
            + [flat("2026-10-20 23:00:00", 1000)])                            # 收盘平仓 1000
    t = mr_run(bars)["trades"]
    assert [(x["side"], x["entryTime"][11:16], x["reason"]) for x in t] == [
        ("short", "09:05", "止盈"), ("long", "21:05", "收盘平仓")]
    assert t[0]["exitPrice"] == 975 and t[1]["profit"] == 100.0


def test_judged_grid_mr_force_close_when_data_ends_before_close_and_missing_first_bar_skips():
    t = mr_run(_up_open() + [flat("2026-10-20 09:30:00", 1010)])["trades"]
    assert [(x["exitPrice"], x["reason"]) for x in t] == [(1010, "强制平仓")]
    assert mr_run([flat("2026-10-20 09:05:00", 1010), flat("2026-10-20 11:30:00", 1000)])["trades"] == []


def test_anti_grid_refactor_keeps_fixed_side_behavior():
    # 带判断网格复用 _anti_grid 后，固定方向的反网格多 / 空行为不变（信号名仍是「反网格多/空」）
    bars = [flat("2026-10-20 09:05:00", 1000), flat("2026-10-20 11:30:00", 1010)]
    assert [(x["side"], x["signal"]) for x in am_run(bars)["trades"]] == [("long", "反网格多·首单")]
    assert [(x["side"], x["signal"]) for x in gs_run(bars)["trades"]] == [("short", "反网格空·首单")]


# ----------------------------- 反网格策略（空）：多的镜像 -----------------------------

def test_anti_grid_short_adds_every_30_ticks_down_and_every_trade_is_short():
    bars = [
        flat("2026-10-20 09:05:00", 1000),                    # 首单：卖出 1000
        bar("2026-10-20 09:06:00", 1000, 1000, 969, 969),     # 触及 970（-30 跳）-> 加第 2 手 @970
        bar("2026-10-20 09:07:00", 969, 969, 938, 940),       # 触及 940（-60 跳）-> 加第 3 手 @940
        bar("2026-10-20 11:30:00", 940, 942, 938, 950),       # 午前收盘：950 全部平仓
    ]
    r = gs_run(bars)
    t = r["trades"]
    assert [(x["entryPrice"], x["exitPrice"], x["lots"], x["reason"]) for x in t] == [
        (1000, 950, 1, "收盘平仓"), (970, 950, 1, "收盘平仓"), (940, 950, 1, "收盘平仓")]
    assert [x["profit"] for x in t] == [500.0, 200.0, -100.0]    # 空头：(开仓价 - 平仓价) × 乘数 10 × 1 手
    assert [x["signal"] for x in t] == ["反网格空·首单", "反网格空·第1次加仓", "反网格空·第2次加仓"]
    assert all(x["side"] == "short" for x in t)                  # 每一笔都是空
    assert r["stats"]["shortCount"] == 3 and r["stats"]["longCount"] == 0
    assert r["stats"]["totalProfit"] == 600.0


def test_anti_grid_short_does_not_add_before_30_ticks():
    bars = [
        flat("2026-10-20 09:05:00", 1000),
        bar("2026-10-20 09:06:00", 1000, 1000, 971, 971),     # 只跌 29 跳：不加仓
        flat("2026-10-20 11:30:00", 971),
    ]
    assert [x["entryPrice"] for x in gs_run(bars)["trades"]] == [1000]


def test_anti_grid_short_stops_out_when_average_rises_50_ticks():
    bars = [
        flat("2026-10-20 09:05:00", 1000),
        bar("2026-10-20 09:06:00", 1000, 1048, 1000, 1048),   # high 1048 < 1050：未触发
        bar("2026-10-20 09:07:00", 1048, 1055, 1048, 1054),   # high 1055 >= 1050：按 1050 全部止损
        bar("2026-10-20 11:30:00", 1054, 1054, 900, 900),     # 止损后本轮结束，后面再大的跌幅也与本轮无关
    ]
    t = gs_run(bars)["trades"]
    assert len(t) == 1
    assert (t[0]["side"], t[0]["entryPrice"], t[0]["exitPrice"], t[0]["reason"], t[0]["profit"]) == (
        "short", 1000, 1050, "止损", -500.0)
    assert t[0]["stopLoss"] == 1050 and t[0]["takeProfit"] is None


def test_anti_grid_short_stop_price_follows_average_after_adding():
    # 持仓 [1000, 970]：均价 985，止损价 = 985 + 50 = 1035
    bars = [
        flat("2026-10-20 09:05:00", 1000),
        bar("2026-10-20 09:06:00", 1000, 1000, 969, 969),     # 加仓 @970
        bar("2026-10-20 09:07:00", 969, 1040, 969, 1038),     # high 1040 >= 1035：止损，按 1035
    ]
    t = gs_run(bars)["trades"]
    assert [(x["entryPrice"], x["exitPrice"], x["reason"]) for x in t] == [(1000, 1035, "止损"), (970, 1035, "止损")]
    assert [x["profit"] for x in t] == [-350.0, -650.0]
    assert t[0]["stopLoss"] == 1035
    assert sum(x["profit"] for x in t) == -(50 * 10 * 2)


def test_anti_grid_short_stop_checked_before_add_on_same_bar():
    # 同一根 K 线既触及加仓价 970 又涨破止损价 1050：保守先止损，这根里的加仓不计
    bars = [
        flat("2026-10-20 09:05:00", 1000),
        bar("2026-10-20 09:06:00", 1000, 1060, 960, 1000),
    ]
    t = gs_run(bars)["trades"]
    assert len(t) == 1 and t[0]["reason"] == "止损" and t[0]["exitPrice"] == 1050


def test_anti_grid_short_multiple_levels_in_one_bar_and_gap_fills_at_open():
    # 开盘 925 已跌破加仓价 970 / 940：这两级按开盘价 925 成交；
    # low 905 也触及第 3 级 910，按 min(910, 开盘 925) = 910 成交；第 4 级 880 未触及
    bars = [
        flat("2026-10-20 09:05:00", 1000),
        bar("2026-10-20 09:06:00", 925, 925, 905, 906),
        flat("2026-10-20 11:30:00", 906),
    ]
    t = gs_run(bars)["trades"]
    assert [x["entryPrice"] for x in t] == [1000, 925, 925, 910]


def test_anti_grid_short_gap_through_stop_fills_at_open():
    # 开盘直接跳空到止损价 1050 之上（1070）：按开盘价 1070 平仓，亏得比止损价更多
    bars = [flat("2026-10-20 09:05:00", 1000), bar("2026-10-20 09:06:00", 1070, 1072, 1069, 1071)]
    t = gs_run(bars)["trades"]
    assert (t[0]["exitPrice"], t[0]["reason"], t[0]["profit"]) == (1070, "止损", -700.0)


def test_anti_grid_short_does_not_add_on_the_session_close_bar():
    bars = [
        flat("2026-10-20 13:35:00", 1000),
        bar("2026-10-20 15:00:00", 1000, 1000, 960, 980),     # low 960 <= 加仓价 970，但这是收盘根
    ]
    t = gs_run(bars)["trades"]
    assert len(t) == 1 and t[0]["reason"] == "收盘平仓" and t[0]["exitPrice"] == 980 and t[0]["profit"] == 200.0


def test_anti_grid_short_is_exact_mirror_of_long():
    # 把多头的价格走势按首单价对称翻转（p -> 2000 - p，high/low 互换），空头的结果应与多头逐笔相反地对应
    long_bars = [
        flat("2026-10-20 09:05:00", 1000),
        bar("2026-10-20 09:06:00", 1000, 1031, 999, 1031),
        bar("2026-10-20 09:07:00", 1031, 1062, 1025, 1060),
        bar("2026-10-20 09:08:00", 1060, 1063, 975, 976),
        flat("2026-10-20 11:30:00", 995),
    ]
    mirror = [bar(b["time"], 2000 - b["open"], 2000 - b["low"], 2000 - b["high"], 2000 - b["close"]) for b in long_bars]
    lt, st = am_run(long_bars)["trades"], gs_run(mirror)["trades"]
    assert len(lt) == len(st) and len(lt) >= 2
    assert [x["entryPrice"] for x in st] == [2000 - x["entryPrice"] for x in lt]
    assert [x["exitPrice"] for x in st] == [2000 - x["exitPrice"] for x in lt]
    assert [x["profit"] for x in st] == [x["profit"] for x in lt]          # 盈亏金额完全一样
    assert [x["reason"] for x in st] == [x["reason"] for x in lt]
    assert {x["side"] for x in lt} == {"long"} and {x["side"] for x in st} == {"short"}


# ----------------------------- 两个方向共用的行为 -----------------------------

def test_anti_grid_runs_three_rounds_a_day_each_closing_at_its_own_time():
    bars = [
        flat("2026-10-20 09:05:00", 1000), flat("2026-10-20 11:30:00", 1004),   # 午前轮
        flat("2026-10-20 13:35:00", 1005), flat("2026-10-20 15:00:00", 1000),   # 午后轮
        flat("2026-10-20 21:05:00", 990), flat("2026-10-20 23:00:00", 995),     # 夜盘轮
    ]
    lt = am_run(bars)["trades"]
    assert [(x["entryTime"][11:16], x["exitTime"][11:16], x["profit"]) for x in lt] == [
        ("09:05", "11:30", 40.0), ("13:35", "15:00", -50.0), ("21:05", "23:00", 50.0)]
    st = gs_run(bars)["trades"]                                                  # 同一行情，空头盈亏正好相反
    assert [(x["entryTime"][11:16], x["exitTime"][11:16], x["profit"]) for x in st] == [
        ("09:05", "11:30", -40.0), ("13:35", "15:00", 50.0), ("21:05", "23:00", -50.0)]


def test_anti_grid_one_round_per_slot_even_after_stop_out():
    # 09:05 的轮次止损后，到 13:35 才会开下一轮；同一天同一时点只开一次
    bars = [
        flat("2026-10-20 09:05:00", 1000),
        bar("2026-10-20 09:06:00", 1000, 1000, 900, 900),     # 多头止损
        flat("2026-10-20 11:30:00", 920),
        flat("2026-10-20 13:35:00", 920), flat("2026-10-20 15:00:00", 930),
    ]
    t = am_run(bars)["trades"]
    assert [(x["entryTime"][11:16], x["reason"]) for x in t] == [("09:05", "止损"), ("13:35", "收盘平仓")]


def test_anti_grid_does_not_add_on_the_session_close_bar():
    # 收盘那根 K 线 high 触及加仓价也不加仓：只在收盘价平掉已有持仓（否则会加一手又立刻平掉）
    bars = [
        flat("2026-10-20 13:35:00", 920),
        bar("2026-10-20 15:00:00", 920, 960, 920, 930),   # high 960 >= 加仓价 950，但这是收盘根
    ]
    t = am_run(bars)["trades"]
    assert len(t) == 1 and t[0]["reason"] == "收盘平仓" and t[0]["exitPrice"] == 930


def test_anti_grid_force_closes_if_data_ends_before_session_close():
    bars = [flat("2026-10-20 09:05:00", 1000), flat("2026-10-20 09:20:00", 1004)]
    for run, side in ((am_run, "long"), (gs_run, "short")):
        t = run(bars)["trades"]
        assert len(t) == 1 and t[0]["side"] == side and t[0]["reason"] == "强制平仓" and t[0]["exitPrice"] == 1004


def test_anti_grid_ignores_other_times_and_empty_data():
    bars = [flat("2026-10-20 09:06:00", 1000), flat("2026-10-20 10:00:00", 1010)]   # 没有任何开仓时点
    for run in (am_run, gs_run):
        assert run(bars)["trades"] == []
        assert run([])["stats"]["tradeCount"] == 0


def test_anti_grid_each_leg_is_one_trade_in_stats_and_equity():
    # 一轮里每笔加仓单独计一笔：交易笔数 = 首单 + 加仓次数，统计 / 净值曲线与普通策略同口径
    bars = [
        flat("2026-10-20 09:05:00", 1000),
        bar("2026-10-20 09:06:00", 1000, 1031, 1000, 1031),
        flat("2026-10-20 11:30:00", 1031),
    ]
    r = am_run(bars)
    assert r["stats"]["tradeCount"] == 2
    assert [p["tradeNo"] for p in r["equity"]] == [0, 1, 2]
    assert r["strategy"]["id"] == "anti_martingale" and r["strategy"]["name"] == "反网格策略（多）"
    assert r["strategy"]["created"] == "2026-11-26 13:00"


if __name__ == "__main__":
    for name, fn in list(globals().items()):
        if name.startswith("test_"):
            fn()
            print("ok", name)


def test_backtest_run_api_accepts_strategy_options(tmp_path, monkeypatch):
    """/api/backtest/run 的 options（JSON）：合法值回显到结果里并传给策略；非法值 / 非 JSON 返回 400；
    不带 options 用策略默认值；没声明参数的策略忽略 options。"""
    from backend import app as backend
    _with_depth_dir(tmp_path, monkeypatch, {
        "fu2611_20261020.csv": _tick_csv("fu2611", [("20261020", [("090010", 105, 10), ("090120", 106, 20)])]),
    })
    client = backend.app.test_client()
    base = "/api/backtest/run?strategy=lhb_short_retail_day&symbol=fu2611&days=30"

    assert client.get(base).get_json()["options"] == {"min_score": 1}
    assert client.get(base + '&options={"min_score":3}').get_json()["options"] == {"min_score": 3}

    for bad in ('{"min_score":5}', '{"min_score":"2"}', "not-json", "[1,2]"):
        resp = client.get(base + "&options=" + bad)
        assert resp.status_code == 400, bad
        assert resp.get_json()["success"] is False

    plain = client.get("/api/backtest/run?strategy=reversal&symbol=fu2611&days=30&options=%7B%22min_score%22%3A3%7D")
    assert plain.get_json()["options"] == {}
