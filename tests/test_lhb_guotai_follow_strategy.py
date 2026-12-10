"""龙虎榜·跟随主力（backtest_engine.strategy_lhb_guotai_follow）：
python -m pytest tests/test_lhb_guotai_follow_strategy.py -q

信号日 D 国泰君安期货净持仓量（多头持仓 − 空头持仓）为正 -> 做多，为负 -> 做空（顺势）；
有夜盘品种 D 日夜盘开盘进、D+1 日午盘收盘平；无夜盘品种 D+1 日早盘开盘进、午盘收盘平；
多单榜或空单榜任一侧不在榜 -> 不开仓。
"""
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
from backend.core import backtest_engine as be  # noqa: E402
from backend.core import lhb_seat_store  # noqa: E402

SID = "lhb_guotai_follow"
SEAT = "国泰君安期货"
SYMBOL = "FU2611"        # 有夜盘
NO_NIGHT = "JD2701"      # 仅日盘


def seat_row(day, seat, long_position, short_position, contract="FU2611"):
    return {"trade_date": day, "exchange": "SHFE", "product": "FU", "contract": contract, "seat": seat,
            "is_total": 0, "granularity": "合约级",
            "long_position": long_position, "long_change": 0,
            "short_position": short_position, "short_change": 0,
            "net_position": (long_position or 0) - (short_position or 0)}


def lhb(day, long_position, short_position, seat=SEAT, contract="FU2611"):
    lhb_seat_store.import_rows("test.csv", [seat_row(day, seat, long_position, short_position, contract)])


def b(time, o, h, l, c, v=1):
    return {"time": time, "open": o, "high": h, "low": l, "close": c, "volume": v}


def day_bars(day, open_price, close_price):
    return [b(f"{day} 09:01:00", open_price, max(open_price, close_price) + 5, min(open_price, close_price) - 5, open_price),
            b(f"{day} 11:30:00", open_price, open_price, open_price, open_price),
            b(f"{day} 15:00:00", close_price, close_price, close_price, close_price)]


def night_bars(day, open_price):
    return [b(f"{day} 21:01:00", open_price, open_price + 2, open_price - 2, open_price),
            b(f"{day} 23:00:00", open_price, open_price, open_price, open_price)]


NIGHT_BARS = day_bars("2026-10-19", 1000, 1000) + night_bars("2026-10-19", 1005) + day_bars("2026-10-20", 1010, 1030)
DAY_BARS = day_bars("2026-10-19", 1000, 1000) + day_bars("2026-10-20", 1010, 1030)


def run(bars, symbol=SYMBOL):
    return be.run_backtest(bars, SID, symbol, lots=5)


def test_registered_as_managed_one_minute_lhb_strategy():
    s = be.STRATEGIES[SID]
    assert s.managed and s.period == "1" and s.category == "龙虎榜"
    text = s.description + " ".join(map(str, (s.params or {}).values()))
    for key in ("国泰君安期货", "净持仓", "夜盘", "开盘", "午盘", "收盘"):
        assert key in text, key
    assert SID in [x["id"] for x in be.list_strategies()]


def test_positive_net_position_goes_long_at_night_open_exits_next_day_close():
    lhb("2026-10-19", 500, 300)                                    # +200 -> 做多
    r = run(NIGHT_BARS)
    assert r["stats"]["tradeCount"] == 1
    t = r["trades"][0]
    assert (t["side"], t["entryPrice"], t["exitPrice"], t["lots"]) == ("long", 1005.0, 1030.0, 1)
    assert t["entryTime"] == "2026-10-19 21:01:00" and t["exitTime"] == "2026-10-20 15:00:00"
    assert t["reason"] == "收盘平仓" and "国泰君安期货" in t["signal"]
    assert t["profit"] == (1030 - 1005) * 10


def test_negative_net_position_goes_short():
    lhb("2026-10-19", 300, 500)                                    # -200 -> 做空
    t = run(NIGHT_BARS)["trades"][0]
    assert (t["side"], t["entryPrice"], t["exitPrice"]) == ("short", 1005.0, 1030.0)
    assert t["profit"] == (1005 - 1030) * 10


def test_no_night_product_enters_next_day_morning_open():
    lhb("2026-10-19", 500, 300, contract="JD2701")
    t = run(DAY_BARS, symbol=NO_NIGHT)["trades"][0]
    assert (t["side"], t["entryTime"], t["entryPrice"], t["exitTime"], t["exitPrice"]) == (
        "long", "2026-10-20 09:01:00", 1010.0, "2026-10-20 15:00:00", 1030.0)


def test_night_product_without_night_bars_does_not_trade():
    lhb("2026-10-19", 500, 300)
    assert run(DAY_BARS)["stats"]["tradeCount"] == 0


def test_not_listed_on_either_side_or_zero_net_means_no_trade():
    assert run(NIGHT_BARS)["stats"]["tradeCount"] == 0             # 没有龙虎榜数据
    lhb("2026-10-19", 500, None)                                   # 没上空头榜
    assert run(NIGHT_BARS)["stats"]["tradeCount"] == 0
    lhb("2026-10-19", 0, 300)                                      # 多头榜 0 = 未上榜
    assert run(NIGHT_BARS)["stats"]["tradeCount"] == 0
    lhb("2026-10-19", 400, 400)                                    # 净持仓 0
    assert run(NIGHT_BARS)["stats"]["tradeCount"] == 0


def test_alias_seat_accepted_and_other_seats_ignored():
    lhb("2026-10-19", 500, 300, seat="国泰君安期货（代客）")
    lhb("2026-10-19", 500, 300, seat="东方财富")
    assert run(NIGHT_BARS)["stats"]["tradeCount"] == 0
    lhb("2026-10-19", 100, 300, seat="国泰君安")                   # 交易所写法「国泰君安」
    assert [t["side"] for t in run(NIGHT_BARS)["trades"]] == ["short"]
