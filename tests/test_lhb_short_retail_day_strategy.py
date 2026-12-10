"""龙虎榜·做空散户（不做夜盘版，backtest_engine.strategy_lhb_short_retail_day）：python -m pytest tests/test_lhb_short_retail_day_strategy.py -q

规则：昨天（上一个交易日）平安期货 / 徽商期货 / 东方财富期货三家净持仓变化，正 -1、负 +1，没有同时上多空榜 0 分；
总分 > 0 今天日盘开盘做多、< 0 开盘做空、= 0 不操作；日盘收盘平仓。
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


def lhb(day, pa=None, hs=None, df=None, df_name=DF):
    """每家给出净持仓变化（多头变动 = chg，空头变动 = 0）；None 表示这家那天没上榜。"""
    rows = [seat_row(day, name, chg, 0) for name, chg in ((PA, pa), (HS, hs), (df_name, df)) if chg is not None]
    save_rows(*rows)


def b(time, o, h, l, c, v=1):
    return {"time": time, "open": o, "high": h, "low": l, "close": c, "volume": v}


def day_bars(day, open_price, close_price):
    return [
        b(f"{day} 09:01:00", open_price, max(open_price, close_price) + 5, min(open_price, close_price) - 5, open_price),
        b(f"{day} 11:30:00", open_price, open_price, open_price, open_price),
        b(f"{day} 15:00:00", close_price, close_price, close_price, close_price),
    ]


BARS = day_bars("2026-10-19", 1000, 1000) + day_bars("2026-10-20", 1010, 1030)


def run(bars=BARS, symbol=SYMBOL):
    return be.run_backtest(bars, "lhb_short_retail_day", symbol, lots=5)


def test_registered_as_managed_one_minute_strategy():
    s = be.STRATEGIES["lhb_short_retail_day"]
    assert s.managed and s.period == "1" and s.category == "龙虎榜"
    text = s.description + " ".join(map(str, (s.params or {}).values()))
    for key in ("平安期货", "徽商期货", "东方财富期货", "总分", "开盘", "收盘"):
        assert key in text, key


def test_all_three_decrease_goes_long_at_open_and_closes_at_close():
    lhb("2026-10-19", pa=-10, hs=-5, df=-1)                       # 三家都减仓 -> 各 +1 -> 总分 +3
    r = run()
    assert r["stats"]["tradeCount"] == 1
    t = r["trades"][0]
    assert (t["side"], t["entryPrice"], t["exitPrice"], t["lots"]) == ("long", 1010.0, 1030.0, 1)
    assert t["entryTime"] == "2026-10-20 09:01:00" and t["exitTime"] == "2026-10-20 15:00:00"
    assert t["reason"] == "收盘平仓"
    assert "+3" in t["signal"]
    assert t["profit"] == (1030 - 1010) * 10


def test_negative_total_goes_short():
    lhb("2026-10-19", pa=10, hs=5, df=1)                          # 三家都加仓 -> 各 -1 -> 总分 -3
    t = run()["trades"][0]
    assert (t["side"], t["entryPrice"], t["exitPrice"]) == ("short", 1010.0, 1030.0)
    assert t["profit"] == (1010 - 1030) * 10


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


def test_today_lhb_not_used():
    lhb("2026-10-20", pa=-10, hs=-10, df=-10)
    assert run()["stats"]["tradeCount"] == 0


def test_uses_previous_trading_day_only_not_older_signal():
    lhb("2026-10-16", pa=-10, hs=-10, df=-10)
    bars = (day_bars("2026-10-16", 1000, 1000) + day_bars("2026-10-19", 1000, 1000)
            + day_bars("2026-10-20", 1010, 1030))
    assert [t["entryTime"][:10] for t in run(bars)["trades"]] == ["2026-10-19"]


def test_only_this_contracts_contract_level_rows_are_used():
    row_total = seat_row("2026-10-19", PA, 50, 0, contract="")
    row_total["is_total"], row_total["granularity"] = 1, "品种级"
    save_rows(row_total, seat_row("2026-10-19", PA, 50, 0, contract="FU2701"))
    assert run()["stats"]["tradeCount"] == 0
    save_rows(seat_row("2026-10-19", PA, 50, 0))
    assert run()["stats"]["tradeCount"] == 1


def test_monday_uses_friday_signal_and_night_bars_ignored():
    lhb("2026-10-16", pa=1, hs=1, df=1)
    bars = (day_bars("2026-10-16", 1000, 1000)
            + [b("2026-10-16 21:01:00", 999, 999, 999, 999), b("2026-10-16 23:00:00", 990, 990, 990, 990)]
            + day_bars("2026-10-19", 1010, 1030))
    t = run(bars)["trades"][0]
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
    # 平安期货只在空单榜记 0，东方财富没上榜记 0 -> 总分 -1 -> 9-18 开盘做空
    save_rows(czce_row("2026-09-17", HS, 6991, 891, 16332, -638),
              czce_row("2026-09-17", PA, None, None, 6972, 78))
    bars = day_bars("2026-09-17", 3000, 3000) + day_bars("2026-09-18", 3010, 3030)
    r = run(bars, symbol="MA2701")
    assert r["stats"]["tradeCount"] == 1
    t = r["trades"][0]
    assert (t["side"], t["entryTime"][:10], t["entryPrice"], t["exitPrice"]) == ("short", "2026-09-18", 3010.0, 3030.0)


def test_czce_ignores_other_year_and_other_month_contracts():
    save_rows(czce_row("2026-09-17", HS, 100, 50, 100, 0, contract="MA2705"),    # 别的月份
              czce_row("2026-09-17", HS, 100, 50, 100, 0, contract="MA2801"))    # 别的年份
    bars = day_bars("2026-09-17", 3000, 3000) + day_bars("2026-09-18", 3010, 3030)
    assert run(bars, symbol="MA2701")["stats"]["tradeCount"] == 0


# ---------------------------------------------------------------------------
# 参数设置：开仓所需的最低总分（min_score = 1 / 2 / 3，默认 1）
# ---------------------------------------------------------------------------
def run_with(min_score, bars=BARS):
    return be.run_backtest(bars, "lhb_short_retail_day", SYMBOL, lots=5, options={"min_score": min_score})


def test_options_schema_declared_on_both_retail_strategies():
    for sid in ("lhb_short_retail", "lhb_short_retail_day"):
        schema = be.STRATEGIES[sid].options_schema
        assert [o["key"] for o in schema] == ["min_score"]
        assert schema[0]["default"] == 1 and [c["value"] for c in schema[0]["choices"]] == [1, 2, 3]
    assert be.STRATEGIES["lhb_eastmoney_day"].options_schema is None
    listed = {s["id"]: s for s in be.list_strategies()}
    assert listed["lhb_short_retail_day"]["optionsSchema"][0]["key"] == "min_score"
    assert listed["lhb_eastmoney_day"]["optionsSchema"] == []


def test_default_threshold_is_one_point():
    lhb("2026-10-19", pa=-10, hs=10, df=-1)                       # +1 -1 +1 = +1
    assert run()["stats"]["tradeCount"] == 1                      # 不传 options = 1 分开仓（原有行为）
    assert run_with(1)["stats"]["tradeCount"] == 1


def test_threshold_two_skips_one_point_signal_both_sides():
    lhb("2026-10-19", pa=-10, hs=10, df=-1)                       # 总分 +1
    assert run_with(2)["stats"]["tradeCount"] == 0
    lhb("2026-10-19", pa=10, hs=-10, df=1)                        # 总分 -1
    assert run_with(2)["stats"]["tradeCount"] == 0


def test_threshold_two_trades_two_point_signal():
    lhb("2026-10-19", pa=-10, hs=-5, df=None)                     # +1 +1 = +2 -> 做多
    t = run_with(2)["trades"][0]
    assert t["side"] == "long" and "+2" in t["signal"]
    lhb("2026-10-19", pa=10, hs=5, df=None)                       # -2 -> 做空
    assert run_with(2)["trades"][0]["side"] == "short"


def test_threshold_three_needs_all_seats_same_direction():
    lhb("2026-10-19", pa=-10, hs=-5, df=None)                     # +2
    assert run_with(3)["stats"]["tradeCount"] == 0
    lhb("2026-10-19", pa=-10, hs=-5, df=-1)                       # +3
    assert run_with(3)["trades"][0]["side"] == "long"
    lhb("2026-10-19", pa=10, hs=5, df=1)                          # -3
    assert run_with(3)["trades"][0]["side"] == "short"


def test_normalize_options_defaults_and_validation():
    sid = "lhb_short_retail_day"
    assert be.normalize_options(sid, None) == {"min_score": 1}
    assert be.normalize_options(sid, {"min_score": 3}) == {"min_score": 3}
    for bad in (0, 4, "2", 1.5):
        try:
            be.normalize_options(sid, {"min_score": bad})
        except ValueError:
            continue
        raise AssertionError(f"min_score={bad!r} 应该被拒绝")
    assert be.normalize_options("lhb_eastmoney_day", {"min_score": 3}) == {}   # 没声明参数的策略忽略传入值
