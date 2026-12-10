"""龙虎榜·做空散户策略（backtest_engine.strategy_lhb_short_retail）：python -m pytest tests/test_lhb_short_retail_strategy.py -q

规则：当天（信号日 D）平安期货 / 徽商期货 / 东方财富期货三家净持仓变化，正 -1、负 +1，没有同时上多空榜 0 分；
总分 > 0 做多、< 0 做空、= 0 不操作。买卖点：有夜盘品种 D 日夜盘开盘买、D+1 日午盘收盘卖；无夜盘品种 D+1 日早盘开盘买、午盘收盘卖。
"""
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
from backend.core import backtest_engine as be  # noqa: E402
from backend.core import lhb_seat_store  # noqa: E402

SYMBOL = "FU2611"
PA, HS, DF = "平安期货", "徽商期货", "东方财富期货"


def seat_row(day, seat, long_change, short_change, long_position=100, short_position=100, contract="FU2611"):
    return {"trade_date": day, "exchange": "SHFE", "product": "FU", "contract": contract, "seat": seat,
            "is_total": 0, "granularity": "合约级",
            "long_position": long_position, "long_change": long_change,
            "short_position": short_position, "short_change": short_change,
            "net_position": (long_position or 0) - (short_position or 0)}


def save_rows(*rows):
    lhb_seat_store.import_rows("test.csv", list(rows))


def lhb(day, pa=None, hs=None, df=None, df_name=DF, contract="FU2611"):
    """每家给出净持仓变化（多头变动 = chg，空头变动 = 0）；None 表示这家那天没上榜。"""
    rows = [seat_row(day, name, chg, 0, contract=contract) for name, chg in ((PA, pa), (HS, hs), (df_name, df)) if chg is not None]
    save_rows(*rows)


def b(time, o, h, l, c, v=1):
    return {"time": time, "open": o, "high": h, "low": l, "close": c, "volume": v}


def day_bars(day, open_price, close_price):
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
    return day_bars(day, day_open, day_close) + (night_bars(day, night_open) if night_open is not None else [])


# FU2611 有夜盘：10-19 日盘 + 当晚夜盘 1005 -> 10-20 日盘 1010 开 1030 收
BARS = session("2026-10-19", 1000, 1000, night_open=1005) + day_bars("2026-10-20", 1010, 1030)
# 鸡蛋 JD2701 没有夜盘：10-19 日盘 -> 10-20 日盘
NO_NIGHT = "JD2701"
DAY_BARS = day_bars("2026-10-19", 1000, 1000) + day_bars("2026-10-20", 1010, 1030)


def run(bars=BARS, symbol=SYMBOL):
    return be.run_backtest(bars, "lhb_short_retail", symbol, lots=5)


def test_registered_as_managed_one_minute_strategy():
    s = be.STRATEGIES["lhb_short_retail"]
    assert s.managed and s.period == "1" and s.category == "龙虎榜"
    text = s.description + " ".join(map(str, (s.params or {}).values()))
    for key in ("平安期货", "徽商期货", "东方财富期货", "总分", "夜盘", "开盘", "收盘"):
        assert key in text, key


def test_all_three_decrease_goes_long_at_night_open_and_closes_next_day_close():
    lhb("2026-10-19", pa=-10, hs=-5, df=-1)                       # 三家都减仓 -> 各 +1 -> 总分 +3
    r = run()
    assert r["stats"]["tradeCount"] == 1
    t = r["trades"][0]
    assert (t["side"], t["entryPrice"], t["exitPrice"], t["lots"]) == ("long", 1005.0, 1030.0, 1)
    assert t["entryTime"] == "2026-10-19 21:01:00" and t["exitTime"] == "2026-10-20 15:00:00"
    assert t["reason"] == "收盘平仓"
    assert "+3" in t["signal"]
    assert t["profit"] == (1030 - 1005) * 10


def test_no_night_product_enters_next_day_morning_open():
    lhb("2026-10-19", pa=-10, hs=-5, df=-1, contract="JD2701")
    r = run(DAY_BARS, symbol=NO_NIGHT)
    assert r["stats"]["tradeCount"] == 1
    t = r["trades"][0]
    assert (t["side"], t["entryPrice"], t["exitPrice"]) == ("long", 1010.0, 1030.0)
    assert t["entryTime"] == "2026-10-20 09:01:00" and t["exitTime"] == "2026-10-20 15:00:00"


def test_night_product_without_night_bars_no_trade():
    lhb("2026-10-19", pa=-10, hs=-5, df=-1)
    assert run(DAY_BARS)["stats"]["tradeCount"] == 0


def test_negative_total_goes_short():
    lhb("2026-10-19", pa=10, hs=5, df=1)                          # 三家都加仓 -> 各 -1 -> 总分 -3
    t = run()["trades"][0]
    assert (t["side"], t["entryPrice"], t["exitPrice"]) == ("short", 1005.0, 1030.0)
    assert t["profit"] == (1005 - 1030) * 10


def test_zero_total_no_trade():
    lhb("2026-10-19", pa=10, hs=-5, df=None)                      # -1 +1 +0 = 0
    assert run()["stats"]["tradeCount"] == 0


def test_mixed_scores_sum():
    lhb("2026-10-19", pa=-10, hs=-5, df=100)                      # +1 +1 -1 = +1 -> 做多
    assert run()["trades"][0]["side"] == "long"
    lhb("2026-10-19", pa=10, hs=-5, df=100)                       # 覆盖：-1 +1 -1 = -1 -> 做空
    assert run()["trades"][0]["side"] == "short"


def test_zero_change_scores_zero():
    lhb("2026-10-19", pa=-10, hs=0, df=0)                         # +1 +0 +0 = +1
    assert run()["trades"][0]["side"] == "long"


def test_seat_not_on_both_sides_scores_zero():
    # 平安期货只在空单榜（变动 -500 若被算入会记 +1 让总分变大）；其余两家 +1 +1 -> 总分 +2
    only_short = seat_row("2026-10-19", PA, None, -500, long_position=None, short_position=100)
    save_rows(only_short, seat_row("2026-10-19", HS, -5, 0), seat_row("2026-10-19", DF, -5, 0))
    t = run()["trades"][0]
    assert t["side"] == "long" and "+2" in t["signal"]


def test_zero_filled_side_is_not_on_the_board_scores_zero():
    # 回归：导入数据里未上榜的多头一侧被填成 0（不是 NULL）。三家都只有空头榜（空头变动为负），
    # 若把 0 当成「在榜」会算出 0-(-x)>0 -> 每家 -1、总分 -3；正确口径是三家都没上多头榜 -> 各 0 分、总分 0、不交易
    save_rows(*(seat_row("2026-10-19", n, 0, -300, long_position=0, short_position=1000) for n in (PA, HS, DF)))
    assert run()["stats"]["tradeCount"] == 0
    assert be._lhb_retail_score_series(SYMBOL)["points"] == []


def test_only_one_seat_on_both_sides_others_missing():
    only_long = seat_row("2026-10-19", HS, 50, None, long_position=100, short_position=None)
    save_rows(only_long, seat_row("2026-10-19", PA, 5, 0))
    t = run()["trades"][0]
    assert t["side"] == "short" and "-1" in t["signal"]           # 只有平安期货算分（加仓 -1）


def test_all_seats_missing_no_trade():
    save_rows(seat_row("2026-10-19", "东方财富（代客）", 50, 0), seat_row("2026-10-19", "其他期货", 50, 0))
    assert run()["stats"]["tradeCount"] == 0
    assert run()["trades"] == []


def test_dongfang_caifu_short_name_also_counts_but_not_dai_ke():
    lhb("2026-10-19", df=-10, df_name="东方财富")
    assert run()["trades"][0]["side"] == "long"
    save_rows(seat_row("2026-10-19", "东方财富（代客）", 50, 0))
    assert run()["trades"][0]["side"] == "long"                   # 代客席位不参与


def test_net_change_is_long_change_minus_short_change():
    save_rows(seat_row("2026-10-19", PA, 10, 30),                 # -20 -> +1
              seat_row("2026-10-19", HS, -10, -30),               # +20 -> -1
              seat_row("2026-10-19", DF, 5, 40))                  # -35 -> +1
    t = run()["trades"][0]
    assert t["side"] == "long" and "+1" in t["signal"]


def test_next_days_lhb_not_used_for_this_nights_entry():
    lhb("2026-10-20", pa=-10, hs=-10, df=-10)                     # 10-20 的榜单只管 10-20 当晚
    assert run()["stats"]["tradeCount"] == 0


def test_uses_same_day_lhb_not_older_signal():
    lhb("2026-10-16", pa=-10, hs=-10, df=-10)
    bars = (session("2026-10-16", 1000, 1000, night_open=1001) + session("2026-10-19", 1000, 1000, night_open=1001)
            + day_bars("2026-10-20", 1010, 1030))
    assert [t["entryTime"][:10] for t in run(bars)["trades"]] == ["2026-10-16"]   # 10-19 没榜单，不交易


def test_only_this_contracts_contract_level_rows_are_used():
    row_total = seat_row("2026-10-19", PA, 50, 0, contract="")
    row_total["is_total"], row_total["granularity"] = 1, "品种级"
    save_rows(row_total, seat_row("2026-10-19", PA, 50, 0, contract="FU2701"))
    assert run()["stats"]["tradeCount"] == 0
    save_rows(seat_row("2026-10-19", PA, 50, 0))
    assert run()["stats"]["tradeCount"] == 1


def test_friday_signal_enters_friday_night_and_exits_monday_close():
    lhb("2026-10-16", pa=1, hs=1, df=1)
    bars = (day_bars("2026-10-16", 1000, 1000) + night_bars("2026-10-16", 999, 990)
            + day_bars("2026-10-19", 1010, 1030))
    t = run(bars)["trades"][0]
    assert (t["side"], t["entryTime"], t["entryPrice"], t["exitTime"], t["exitPrice"]) == (
        "short", "2026-10-16 21:01:00", 999.0, "2026-10-19 15:00:00", 1030.0)


def test_no_night_product_friday_signal_enters_monday_open():
    lhb("2026-10-16", pa=1, hs=1, df=1, contract="JD2701")
    bars = day_bars("2026-10-16", 1000, 1000) + day_bars("2026-10-19", 1010, 1030)
    t = run(bars, symbol=NO_NIGHT)["trades"][0]
    assert (t["side"], t["entryTime"], t["entryPrice"], t["exitTime"], t["exitPrice"]) == (
        "short", "2026-10-19 09:01:00", 1010.0, "2026-10-19 15:00:00", 1030.0)


def test_no_lhb_in_db_returns_empty_without_error():
    r = run()
    assert r["trades"] == [] and r["stats"]["tradeCount"] == 0


def czce_row(day, seat, long_position, long_change, short_position, short_change, contract="MA2701"):
    r = seat_row(day, seat, long_change, short_change, long_position, short_position, contract=contract)
    r["exchange"], r["product"] = "CZCE", "MA"
    return r


def test_czce_four_digit_contract_matches_lhb_db():
    # 行情库和龙虎榜库的郑商所合约都是 4 位（MA2701）：9-17 徽商 +891/-638（净 +1529 记 -1），
    # 平安期货只在空单榜记 0，东方财富没上榜记 0 -> 总分 -1 -> 9-17 当晚夜盘开盘做空，9-18 午盘收盘平仓
    save_rows(czce_row("2026-09-17", HS, 6991, 891, 16332, -638),
              czce_row("2026-09-17", PA, None, None, 6972, 78))
    bars = session("2026-09-17", 3000, 3000, night_open=3005) + day_bars("2026-09-18", 3010, 3030)
    r = run(bars, symbol="MA2701")
    assert r["stats"]["tradeCount"] == 1
    t = r["trades"][0]
    assert (t["side"], t["entryTime"], t["entryPrice"], t["exitTime"], t["exitPrice"]) == (
        "short", "2026-09-17 21:01:00", 3005.0, "2026-09-18 15:00:00", 3030.0)


def test_czce_ignores_other_year_and_other_month_contracts():
    save_rows(czce_row("2026-09-17", HS, 100, 50, 100, 0, contract="MA2705"),    # 别的月份
              czce_row("2026-09-17", HS, 100, 50, 100, 0, contract="MA2801"))    # 别的年份
    bars = day_bars("2026-09-17", 3000, 3000) + day_bars("2026-09-18", 3010, 3030)
    assert run(bars, symbol="MA2701")["stats"]["tradeCount"] == 0


def test_score_series_gives_daily_total_and_per_seat_parts():
    lhb("2026-10-19", pa=-10, hs=5, df=0)                         # +1 -1 0 = 0
    lhb("2026-10-20", pa=-10, hs=-5, df=-1)                       # +1 +1 +1 = +3
    s = be.STRATEGIES["lhb_short_retail"].score_series(SYMBOL)
    assert s["seats"] == [PA, HS, DF]
    assert s["points"] == [
        {"date": "2026-10-19", "total": 0, "parts": {PA: 1, HS: -1, DF: 0}},
        {"date": "2026-10-20", "total": 3, "parts": {PA: 1, HS: 1, DF: 1}},
    ]


def test_score_series_registered_on_both_retail_strategies_only():
    assert be.STRATEGIES["lhb_short_retail"].score_series is be.STRATEGIES["lhb_short_retail_day"].score_series
    assert be.STRATEGIES["lhb_eastmoney_day"].score_series is None
