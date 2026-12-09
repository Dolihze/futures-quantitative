"""龙虎榜·东方财富（不做夜盘版，backtest_engine.strategy_lhb_eastmoney_day）：python -m pytest tests/test_lhb_eastmoney_day_strategy.py -q

规则：昨天（上一个交易日）东方财富净持仓减少 -> 今天日盘开盘做多；增加 -> 开盘做空；日盘收盘平仓。
昨天东方财富多单榜或空单榜任一侧不在前 20 名（库里该侧是 NULL）-> 今天不开仓。
龙虎榜数据来自「数据库管理 -> 龙虎榜」导入的席位库（lhb_seat_store，策略不联网），
测试里通过 lhb_seat_store.import_rows 写进 conftest 隔离出来的临时库。
"""
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
from backend.core import backtest_engine as be  # noqa: E402
from backend.core import lhb_seat_store  # noqa: E402

SYMBOL = "FU2611"


def seat_row(day, seat="东方财富", contract="FU2611", long_position=100, long_change=None,
             short_position=100, short_change=None, is_total=0, granularity="合约级"):
    return {"trade_date": day, "exchange": "SHFE", "product": "FU", "contract": contract, "seat": seat,
            "is_total": is_total, "granularity": granularity,
            "long_position": long_position, "long_change": long_change,
            "short_position": short_position, "short_change": short_change,
            "net_position": (long_position or 0) - (short_position or 0)}


def save_rows(*rows):
    lhb_seat_store.import_rows("test.csv", list(rows))


def b(time, o, h, l, c, v=1):
    return {"time": time, "open": o, "high": h, "low": l, "close": c, "volume": v}


def day_bars(day, open_price, close_price):
    """一个交易日的日盘：09:01 开盘价 open_price，中间一根，15:00 收盘价 close_price。"""
    return [
        b(f"{day} 09:01:00", open_price, max(open_price, close_price) + 5, min(open_price, close_price) - 5, open_price),
        b(f"{day} 11:30:00", open_price, open_price, open_price, open_price),
        b(f"{day} 15:00:00", close_price, close_price, close_price, close_price),
    ]


def lhb(day, long_change=None, short_change=None, member="东方财富", contract="FU2611"):
    save_rows(seat_row(day, seat=member, contract=contract, long_change=long_change, short_change=short_change))


def run(bars, symbol=SYMBOL):
    return be.run_backtest(bars, "lhb_eastmoney_day", symbol, lots=5)


def test_registered_as_managed_one_minute_strategy():
    s = be.STRATEGIES["lhb_eastmoney_day"]
    assert s.managed and s.period == "1" and s.category == "龙虎榜"
    text = s.description + " ".join(map(str, (s.params or {}).values()))
    for key in ("东方财富", "净持仓", "开盘", "收盘"):
        assert key in text, key


def test_net_position_decrease_goes_long_at_open_and_closes_at_close():
    lhb("2026-10-19", long_change=-30, short_change=20)           # net_change = -50 -> 减少
    bars = day_bars("2026-10-19", 1000, 1000) + day_bars("2026-10-20", 1010, 1030)
    r = run(bars)
    assert r["stats"]["tradeCount"] == 1
    t = r["trades"][0]
    assert (t["side"], t["entryPrice"], t["exitPrice"], t["lots"]) == ("long", 1010.0, 1030.0, 1)
    assert t["entryTime"] == "2026-10-20 09:01:00" and t["exitTime"] == "2026-10-20 15:00:00"
    assert t["reason"] == "收盘平仓"
    assert t["profit"] == (1030 - 1010) * 10                       # FU 乘数 10，1 手


def test_net_position_increase_goes_short():
    lhb("2026-10-19", long_change=40, short_change=-10)           # +50 -> 增加
    bars = day_bars("2026-10-19", 1000, 1000) + day_bars("2026-10-20", 1010, 1030)
    t = run(bars)["trades"][0]
    assert (t["side"], t["entryPrice"], t["exitPrice"]) == ("short", 1010.0, 1030.0)
    assert t["profit"] == (1010 - 1030) * 10


def test_zero_change_or_missing_data_or_other_member_no_trade():
    bars = day_bars("2026-10-19", 1000, 1000) + day_bars("2026-10-20", 1010, 1030)
    assert run(bars)["stats"]["tradeCount"] == 0                  # 没有龙虎榜数据
    lhb("2026-10-19", long_change=10, short_change=10)            # 变化 0
    assert run(bars)["stats"]["tradeCount"] == 0
    lhb("2026-10-19", long_change=-50, short_change=0, member="东方财富（代客）")   # 代客席位不算
    assert run(bars)["stats"]["tradeCount"] == 0


def lhb_one_side(day, side, position=100, change=-50, contract="FU2611"):
    """东方财富只出现在某一侧榜单（另一侧持仓和增减都是 NULL，不是 0）。"""
    row = seat_row(day, contract=contract, long_position=None, long_change=None,
                   short_position=None, short_change=None)
    row[f"{side}_position"], row[f"{side}_change"] = position, change
    save_rows(row)


def test_missing_long_side_or_short_side_means_no_trade_next_day():
    bars = day_bars("2026-10-19", 1000, 1000) + day_bars("2026-10-20", 1010, 1030)
    lhb_one_side("2026-10-19", "short", change=50)                # 只在空单榜（真实场景：多单掉出前 20）
    assert run(bars)["stats"]["tradeCount"] == 0
    lhb_one_side("2026-10-19", "long", change=-50)                # 只在多单榜
    assert run(bars)["stats"]["tradeCount"] == 0
    lhb("2026-10-19", long_change=-30, short_change=20)           # 两侧都在榜：恢复正常交易
    assert run(bars)["stats"]["tradeCount"] == 1


def test_only_days_with_both_sides_trade_in_a_mixed_series():
    # 10-16 两侧都在（-> 10-19 做多）；10-19 只在空单榜（-> 10-20 不做）；10-20 两侧都在（-> 10-21 做空）
    lhb("2026-10-16", long_change=-30, short_change=20)
    lhb_one_side("2026-10-19", "short", change=500)
    lhb("2026-10-20", long_change=60, short_change=10)
    bars = (day_bars("2026-10-16", 1000, 1000) + day_bars("2026-10-19", 1010, 1020)
            + day_bars("2026-10-20", 1020, 1030) + day_bars("2026-10-21", 1030, 1010))
    r = run(bars)
    assert [(t["side"], t["entryTime"][:10]) for t in r["trades"]] == [("long", "2026-10-19"), ("short", "2026-10-21")]


def test_zero_position_on_a_side_still_counts_as_on_the_board():
    # 持仓为 0 的一侧是「在榜、持仓 0」（值是 0 而不是 NULL），和「不在榜」不同，不能被当成缺失
    save_rows(seat_row("2026-10-19", long_position=0, long_change=-30, short_position=100, short_change=20))
    bars = day_bars("2026-10-19", 1000, 1000) + day_bars("2026-10-20", 1010, 1030)
    assert run(bars)["stats"]["tradeCount"] == 1


def test_only_this_contracts_contract_level_rows_are_used():
    # 品种级汇总行（is_total=1、合约为空）、别的合约的行都不能当作本合约的信号
    bars = day_bars("2026-10-19", 1000, 1000) + day_bars("2026-10-20", 1010, 1030)
    save_rows(seat_row("2026-10-19", contract="", long_change=-50, short_change=0, is_total=1, granularity="品种级"),
              seat_row("2026-10-19", contract="FU2701", long_change=-50, short_change=0))
    assert run(bars)["stats"]["tradeCount"] == 0
    save_rows(seat_row("2026-10-19", contract="FU2611", long_change=-50, short_change=0))
    assert run(bars)["stats"]["tradeCount"] == 1


def test_does_not_touch_network_or_old_fetch_db(monkeypatch):
    # 策略只读导入的席位库：即使旧的联网抓取库（futures_lhb.db）里有数据也不用
    from backend.core import lhb_store
    lhb_store.save_day("fu2611", "2026-10-19", [{"member": "东方财富", "long_position": 100, "short_position": 100,
                                                "long_change": -50, "short_change": 0}])
    bars = day_bars("2026-10-19", 1000, 1000) + day_bars("2026-10-20", 1010, 1030)
    assert run(bars)["stats"]["tradeCount"] == 0
    lhb("2026-10-19", long_change=-50, short_change=0)
    assert run(bars)["stats"]["tradeCount"] == 1


def test_uses_previous_trading_day_only_not_older_signal():
    # 10-16 有信号，但 10-19 没有龙虎榜数据：10-20 不能拿 10-16 的信号交易
    lhb("2026-10-16", long_change=-50, short_change=0)
    bars = (day_bars("2026-10-16", 1000, 1000) + day_bars("2026-10-19", 1000, 1000)
            + day_bars("2026-10-20", 1010, 1030))
    r = run(bars)
    assert [t["entryTime"][:10] for t in r["trades"]] == ["2026-10-19"]   # 10-19 用的是 10-16 的信号，10-20 不交易


def test_today_lhb_is_not_used():
    # 今天（10-20）的龙虎榜收盘后才出，不能用来决定今天的交易
    lhb("2026-10-20", long_change=-50, short_change=0)
    bars = day_bars("2026-10-19", 1000, 1000) + day_bars("2026-10-20", 1010, 1030)
    assert run(bars)["stats"]["tradeCount"] == 0


def test_monday_uses_friday_signal_and_night_bars_are_ignored():
    # 周五 10-16 的信号用于下周一 10-19；周五夜盘（21:01~23:00）属于 10-19 这个交易日，但不参与进出场
    lhb("2026-10-16", long_change=-50, short_change=0)
    bars = (day_bars("2026-10-16", 1000, 1000)
            + [b("2026-10-16 21:01:00", 999, 999, 999, 999), b("2026-10-16 23:00:00", 990, 990, 990, 990)]
            + day_bars("2026-10-19", 1010, 1030))
    r = run(bars)
    assert r["stats"]["tradeCount"] == 1
    t = r["trades"][0]
    assert (t["side"], t["entryTime"], t["entryPrice"], t["exitTime"], t["exitPrice"]) == (
        "long", "2026-10-19 09:01:00", 1010.0, "2026-10-19 15:00:00", 1030.0)


def test_first_day_in_data_is_skipped_and_one_trade_per_day():
    lhb("2026-10-19", long_change=-50, short_change=0)
    lhb("2026-10-20", long_change=50, short_change=0)
    bars = day_bars("2026-10-19", 1000, 1005) + day_bars("2026-10-20", 1010, 1030) + day_bars("2026-10-21", 1020, 1000)
    r = run(bars)
    assert [(t["side"], t["entryTime"][:10]) for t in r["trades"]] == [("long", "2026-10-20"), ("short", "2026-10-21")]


def test_data_ending_before_close_force_closes_at_last_bar():
    lhb("2026-10-19", long_change=-50, short_change=0)
    bars = day_bars("2026-10-19", 1000, 1000) + [b("2026-10-20 09:01:00", 1010, 1010, 1010, 1010),
                                                  b("2026-10-20 10:00:00", 1020, 1020, 1020, 1020)]
    t = run(bars)["trades"][0]
    assert (t["reason"], t["exitPrice"]) == ("强制平仓", 1020.0)


def test_no_lhb_in_db_returns_empty_without_error():
    bars = day_bars("2026-10-19", 1000, 1000) + day_bars("2026-10-20", 1010, 1030)
    r = run(bars)
    assert r["trades"] == [] and r["stats"]["tradeCount"] == 0
