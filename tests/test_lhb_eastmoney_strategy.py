"""龙虎榜·东方财富策略（backtest_engine.strategy_lhb_eastmoney）：python -m pytest tests/test_lhb_eastmoney_strategy.py -q

规则：当天（信号日 D）东方财富净持仓减少 -> 做多；增加 -> 做空。
买卖点：
  * 有夜盘的品种（FU / CU / AU / MA ...）：D 日夜盘开盘（21:01 开盘价）买入，D+1 日午盘（日盘最后一根）收盘卖出；
  * 没有夜盘的品种（JD / 股指 / 国债 ...）：D+1 日早盘开盘买入，D+1 日午盘收盘卖出。
D 日东方财富多单榜或空单榜任一侧不在前 20 名（库里该侧是 NULL）-> 不开仓。
龙虎榜数据来自「数据库管理 -> 龙虎榜」导入的席位库（lhb_seat_store，策略不联网），
测试里通过 lhb_seat_store.import_rows 写进 conftest 隔离出来的临时库。
"""
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
from backend.core import backtest_engine as be  # noqa: E402
from backend.core import lhb_seat_store  # noqa: E402

SYMBOL = "FU2611"        # 有夜盘（21:00-23:00）
NO_NIGHT = "JD2701"      # 鸡蛋，仅日盘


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


def night_bars(day, open_price, close_price=None):
    """信号日 day 当晚的夜盘（日历日 = day）：21:01 开盘价 open_price，23:00 收盘。"""
    close_price = open_price if close_price is None else close_price
    return [b(f"{day} 21:01:00", open_price, open_price + 2, open_price - 2, open_price),
            b(f"{day} 23:00:00", close_price, close_price, close_price, close_price)]


def session(day, day_open, day_close, night_open=None):
    """一个自然日的行情：日盘 + 当晚夜盘（night_open 为 None 则没有夜盘）。"""
    return day_bars(day, day_open, day_close) + (night_bars(day, night_open) if night_open is not None else [])


def lhb(day, long_change=None, short_change=None, member="东方财富", contract="FU2611"):
    save_rows(seat_row(day, seat=member, contract=contract, long_change=long_change, short_change=short_change))


def run(bars, symbol=SYMBOL):
    return be.run_backtest(bars, "lhb_eastmoney", symbol, lots=5)


# 10-19（周一）日盘 + 夜盘 1005 -> 10-20（周二）日盘 1010 开 1030 收
NIGHT_BARS = session("2026-10-19", 1000, 1000, night_open=1005) + day_bars("2026-10-20", 1010, 1030)
# 无夜盘品种：10-19 日盘 -> 10-20 日盘
DAY_BARS = day_bars("2026-10-19", 1000, 1000) + day_bars("2026-10-20", 1010, 1030)


def test_registered_as_managed_one_minute_strategy():
    s = be.STRATEGIES["lhb_eastmoney"]
    assert s.managed and s.period == "1" and s.category == "龙虎榜"
    text = s.description + " ".join(map(str, (s.params or {}).values()))
    for key in ("东方财富", "净持仓", "夜盘", "开盘", "午盘", "收盘"):
        assert key in text, key


def test_night_product_enters_at_same_day_night_open_and_exits_next_day_close():
    lhb("2026-10-19", long_change=-30, short_change=20)           # net_change = -50 -> 减少 -> 做多
    r = run(NIGHT_BARS)
    assert r["stats"]["tradeCount"] == 1
    t = r["trades"][0]
    assert (t["side"], t["entryPrice"], t["exitPrice"], t["lots"]) == ("long", 1005.0, 1030.0, 1)
    assert t["entryTime"] == "2026-10-19 21:01:00" and t["exitTime"] == "2026-10-20 15:00:00"
    assert t["reason"] == "收盘平仓"
    assert t["profit"] == (1030 - 1005) * 10                       # FU 乘数 10，1 手


def test_night_product_increase_goes_short():
    lhb("2026-10-19", long_change=40, short_change=-10)           # +50 -> 增加 -> 做空
    t = run(NIGHT_BARS)["trades"][0]
    assert (t["side"], t["entryPrice"], t["exitPrice"]) == ("short", 1005.0, 1030.0)
    assert t["profit"] == (1005 - 1030) * 10


def test_night_product_without_night_bars_does_not_fall_back_to_day_open():
    lhb("2026-10-19", long_change=-30, short_change=20)
    assert run(DAY_BARS)["stats"]["tradeCount"] == 0              # 缺 D 日夜盘数据：不交易，不拿早盘开盘顶替


def test_no_night_product_enters_next_day_morning_open():
    lhb("2026-10-19", long_change=-30, short_change=20, contract="JD2701")
    r = run(DAY_BARS, symbol=NO_NIGHT)
    assert r["stats"]["tradeCount"] == 1
    t = r["trades"][0]
    assert (t["side"], t["entryPrice"], t["exitPrice"]) == ("long", 1010.0, 1030.0)
    assert t["entryTime"] == "2026-10-20 09:01:00" and t["exitTime"] == "2026-10-20 15:00:00"
    assert t["reason"] == "收盘平仓"
    assert t["profit"] == (1030 - 1010) * 5                        # JD 乘数 5


def test_zero_change_or_missing_data_or_other_member_no_trade():
    assert run(NIGHT_BARS)["stats"]["tradeCount"] == 0            # 没有龙虎榜数据
    lhb("2026-10-19", long_change=10, short_change=10)            # 变化 0
    assert run(NIGHT_BARS)["stats"]["tradeCount"] == 0
    lhb("2026-10-19", long_change=-50, short_change=0, member="东方财富（代客）")   # 代客席位不算
    assert run(NIGHT_BARS)["stats"]["tradeCount"] == 0


def lhb_one_side(day, side, position=100, change=-50, contract="FU2611"):
    """东方财富只出现在某一侧榜单（另一侧持仓和增减都是 NULL，不是 0）。"""
    row = seat_row(day, contract=contract, long_position=None, long_change=None,
                   short_position=None, short_change=None)
    row[f"{side}_position"], row[f"{side}_change"] = position, change
    save_rows(row)


def test_missing_long_side_or_short_side_means_no_trade():
    lhb_one_side("2026-10-19", "short", change=50)                # 只在空单榜（真实场景：多单掉出前 20）
    assert run(NIGHT_BARS)["stats"]["tradeCount"] == 0
    lhb_one_side("2026-10-19", "long", change=-50)                # 只在多单榜
    assert run(NIGHT_BARS)["stats"]["tradeCount"] == 0
    lhb("2026-10-19", long_change=-30, short_change=20)           # 两侧都在榜：恢复正常交易
    assert run(NIGHT_BARS)["stats"]["tradeCount"] == 1


def test_only_days_with_both_sides_trade_in_a_mixed_series():
    # 10-16 两侧都在（当晚夜盘做多）；10-19 只在空单榜（不做）；10-20 两侧都在（当晚夜盘做空）
    lhb("2026-10-16", long_change=-30, short_change=20)
    lhb_one_side("2026-10-19", "short", change=500)
    lhb("2026-10-20", long_change=60, short_change=10)
    bars = (session("2026-10-16", 1000, 1000, night_open=1001) + session("2026-10-19", 1010, 1020, night_open=1021)
            + session("2026-10-20", 1020, 1030, night_open=1031) + day_bars("2026-10-21", 1030, 1010))
    r = run(bars)
    assert [(t["side"], t["entryTime"][:10]) for t in r["trades"]] == [("long", "2026-10-16"), ("short", "2026-10-20")]


def test_zero_position_on_a_side_still_counts_as_on_the_board():
    # 持仓为 0 的一侧是「在榜、持仓 0」（值是 0 而不是 NULL），和「不在榜」不同，不能被当成缺失
    save_rows(seat_row("2026-10-19", long_position=0, long_change=-30, short_position=100, short_change=20))
    assert run(NIGHT_BARS)["stats"]["tradeCount"] == 1


def test_only_this_contracts_contract_level_rows_are_used():
    # 品种级汇总行（is_total=1、合约为空）、别的合约的行都不能当作本合约的信号
    save_rows(seat_row("2026-10-19", contract="", long_change=-50, short_change=0, is_total=1, granularity="品种级"),
              seat_row("2026-10-19", contract="FU2701", long_change=-50, short_change=0))
    assert run(NIGHT_BARS)["stats"]["tradeCount"] == 0
    save_rows(seat_row("2026-10-19", contract="FU2611", long_change=-50, short_change=0))
    assert run(NIGHT_BARS)["stats"]["tradeCount"] == 1


def test_does_not_touch_network_or_old_fetch_db(monkeypatch):
    # 策略只读导入的席位库：即使旧的联网抓取库（futures_lhb.db）里有数据也不用
    from backend.core import lhb_store
    lhb_store.save_day("fu2611", "2026-10-19", [{"member": "东方财富", "long_position": 100, "short_position": 100,
                                                "long_change": -50, "short_change": 0}])
    assert run(NIGHT_BARS)["stats"]["tradeCount"] == 0
    lhb("2026-10-19", long_change=-50, short_change=0)
    assert run(NIGHT_BARS)["stats"]["tradeCount"] == 1


def test_uses_same_day_lhb_not_older_signal():
    # 10-16 有信号，10-19 没有龙虎榜数据：10-19 当晚不交易，不能拿 10-16 的信号
    lhb("2026-10-16", long_change=-50, short_change=0)
    bars = (session("2026-10-16", 1000, 1000, night_open=1001) + session("2026-10-19", 1000, 1000, night_open=1001)
            + day_bars("2026-10-20", 1010, 1030))
    r = run(bars)
    assert [t["entryTime"][:10] for t in r["trades"]] == ["2026-10-16"]


def test_next_days_lhb_is_not_used_for_this_nights_entry():
    # 10-20 的龙虎榜只决定 10-20 当晚的交易；10-19 当晚不能用它
    lhb("2026-10-20", long_change=-50, short_change=0)
    r = run(NIGHT_BARS)
    assert r["stats"]["tradeCount"] == 0


def test_friday_signal_enters_friday_night_and_exits_monday_close():
    # 周五 10-16 的龙虎榜：周五夜盘（属于下周一交易日）开盘买，持有到周一 15:00 卖
    lhb("2026-10-16", long_change=-50, short_change=0)
    bars = (day_bars("2026-10-16", 1000, 1000) + night_bars("2026-10-16", 1005, 990)
            + day_bars("2026-10-19", 1010, 1030))
    r = run(bars)
    assert r["stats"]["tradeCount"] == 1
    t = r["trades"][0]
    assert (t["side"], t["entryTime"], t["entryPrice"], t["exitTime"], t["exitPrice"]) == (
        "long", "2026-10-16 21:01:00", 1005.0, "2026-10-19 15:00:00", 1030.0)


def test_no_night_product_friday_signal_enters_monday_open():
    lhb("2026-10-16", long_change=-50, short_change=0, contract="JD2701")
    bars = day_bars("2026-10-16", 1000, 1000) + day_bars("2026-10-19", 1010, 1030)
    t = run(bars, symbol=NO_NIGHT)["trades"][0]
    assert (t["entryTime"], t["entryPrice"], t["exitTime"], t["exitPrice"]) == (
        "2026-10-19 09:01:00", 1010.0, "2026-10-19 15:00:00", 1030.0)


def test_last_signal_day_without_next_trading_day_is_skipped():
    # 数据最后一天（没有 D+1 日盘）无法平仓，不交易
    lhb("2026-10-19", long_change=-50, short_change=0)
    bars = session("2026-10-19", 1000, 1000, night_open=1005)
    assert run(bars)["stats"]["tradeCount"] == 0


def test_missing_trading_day_between_signal_and_exit_still_uses_next_available_day_only_when_adjacent():
    # 夜盘属于下一个交易日：10-19 夜盘 -> 10-20 日盘。10-20 有日盘但 10-19 没有日盘行情（order 里没有 10-19）时，
    # 无法确认 10-19 是 10-20 的上一个交易日，不交易
    lhb("2026-10-19", long_change=-50, short_change=0)
    bars = night_bars("2026-10-19", 1005) + day_bars("2026-10-20", 1010, 1030)
    assert run(bars)["stats"]["tradeCount"] == 0


def test_one_trade_per_signal_day():
    lhb("2026-10-19", long_change=-50, short_change=0)
    lhb("2026-10-20", long_change=50, short_change=0)
    bars = (session("2026-10-19", 1000, 1005, night_open=1001) + session("2026-10-20", 1010, 1030, night_open=1031)
            + day_bars("2026-10-21", 1020, 1000))
    r = run(bars)
    assert [(t["side"], t["entryTime"][:10], t["exitTime"][:10]) for t in r["trades"]] == [
        ("long", "2026-10-19", "2026-10-20"), ("short", "2026-10-20", "2026-10-21")]


def test_data_ending_before_close_force_closes_at_last_day_bar():
    lhb("2026-10-19", long_change=-50, short_change=0)
    bars = session("2026-10-19", 1000, 1000, night_open=1005) + [
        b("2026-10-20 09:01:00", 1010, 1010, 1010, 1010), b("2026-10-20 10:00:00", 1020, 1020, 1020, 1020)]
    t = run(bars)["trades"][0]
    assert (t["reason"], t["exitPrice"]) == ("强制平仓", 1020.0)


def test_no_lhb_in_db_returns_empty_without_error():
    r = run(NIGHT_BARS)
    assert r["trades"] == [] and r["stats"]["tradeCount"] == 0
