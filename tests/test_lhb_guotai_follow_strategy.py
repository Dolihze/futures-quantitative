"""龙虎榜·跟随主力（国泰君安期货）两个策略：
python -m pytest tests/test_lhb_guotai_follow_strategy.py -q

lhb_guotai_follow：信号日 D 国泰君安期货净持仓【变化】（多头变动 − 空头变动）为正 -> 做多，为负 -> 做空（顺势）；
lhb_guotai_net：信号日 D 国泰君安期货【净持仓】（多头持仓 − 空头持仓）为正 -> 做多，为负 -> 做空；
两者买卖点相同：有夜盘品种 D 日夜盘开盘进、D+1 日午盘收盘平；无夜盘品种 D+1 日早盘开盘进、午盘收盘平；
多单榜或空单榜任一侧不在榜 -> 不开仓。
"""
import os
import sys

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
from backend.core import backtest_engine as be  # noqa: E402
from backend.core import lhb_seat_store  # noqa: E402

FOLLOW, NET = "lhb_guotai_follow", "lhb_guotai_net"
SEAT = "国泰君安期货"
SYMBOL = "FU2611"        # 有夜盘
NO_NIGHT = "JD2701"      # 仅日盘


def seat_row(day, seat, lp, sp, lc, sc, contract="FU2611"):
    return {"trade_date": day, "exchange": "SHFE", "product": "FU", "contract": contract, "seat": seat,
            "is_total": 0, "granularity": "合约级",
            "long_position": lp, "long_change": lc,
            "short_position": sp, "short_change": sc,
            "net_position": (lp or 0) - (sp or 0)}


def lhb(day, lp, sp, lc=0, sc=0, seat=SEAT, contract="FU2611"):
    """lp/sp 持仓，lc/sc 变动。"""
    lhb_seat_store.import_rows("test.csv", [seat_row(day, seat, lp, sp, lc, sc, contract)])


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


def run(sid, bars, symbol=SYMBOL):
    return be.run_backtest(bars, sid, symbol, lots=5)


@pytest.mark.parametrize("sid", [FOLLOW, NET])
def test_registered_as_managed_one_minute_lhb_strategy(sid):
    s = be.STRATEGIES[sid]
    assert s.managed and s.period == "1" and s.category == "龙虎榜"
    text = s.description + " ".join(map(str, (s.params or {}).values()))
    for key in ("国泰君安期货", "净持仓", "夜盘", "开盘", "午盘", "收盘"):
        assert key in text, key
    assert sid in [x["id"] for x in be.list_strategies()]


def test_two_strategies_are_distinguished_by_name_and_signal_params():
    f, n = be.STRATEGIES[FOLLOW], be.STRATEGIES[NET]
    assert f.name != n.name
    assert "变化" in f.params["信号"] and "变化" not in n.params["信号"]
    assert "持仓" in n.params["信号"] and "多头持仓 − 空头持仓" in n.params["信号"]


# ----------------------------- lhb_guotai_follow：看净持仓变化 -----------------------------

def test_follow_positive_change_goes_long_at_night_open_exits_next_day_close():
    lhb("2026-10-19", 500, 300, lc=200, sc=50)                     # 变化 +150 -> 做多
    r = run(FOLLOW, NIGHT_BARS)
    assert r["stats"]["tradeCount"] == 1
    t = r["trades"][0]
    assert (t["side"], t["entryPrice"], t["exitPrice"], t["lots"]) == ("long", 1005.0, 1030.0, 1)
    assert t["entryTime"] == "2026-10-19 21:01:00" and t["exitTime"] == "2026-10-20 15:00:00"
    assert t["reason"] == "收盘平仓" and "国泰君安期货" in t["signal"] and "净持仓变化" in t["signal"]
    assert t["profit"] == (1030 - 1005) * 10


def test_follow_negative_change_goes_short():
    lhb("2026-10-19", 500, 300, lc=10, sc=200)                     # 变化 -190 -> 做空
    t = run(FOLLOW, NIGHT_BARS)["trades"][0]
    assert (t["side"], t["entryPrice"], t["exitPrice"]) == ("short", 1005.0, 1030.0)
    assert t["profit"] == (1005 - 1030) * 10


def test_follow_ignores_net_position_sign_and_looks_only_at_change():
    lhb("2026-10-19", 300, 500, lc=100, sc=0)                      # 净持仓为负(-200)，但变化 +100 -> 做多
    assert [t["side"] for t in run(FOLLOW, NIGHT_BARS)["trades"]] == ["long"]


def test_follow_no_night_product_enters_next_day_morning_open():
    lhb("2026-10-19", 500, 300, lc=100, sc=0, contract="JD2701")
    t = run(FOLLOW, DAY_BARS, symbol=NO_NIGHT)["trades"][0]
    assert (t["side"], t["entryTime"], t["entryPrice"], t["exitTime"], t["exitPrice"]) == (
        "long", "2026-10-20 09:01:00", 1010.0, "2026-10-20 15:00:00", 1030.0)


def test_follow_night_product_without_night_bars_does_not_trade():
    lhb("2026-10-19", 500, 300, lc=100, sc=0)
    assert run(FOLLOW, DAY_BARS)["stats"]["tradeCount"] == 0


def test_follow_not_listed_or_zero_change_means_no_trade():
    assert run(FOLLOW, NIGHT_BARS)["stats"]["tradeCount"] == 0     # 没有龙虎榜数据
    lhb("2026-10-19", 500, None, lc=100, sc=None)                  # 没上空头榜
    assert run(FOLLOW, NIGHT_BARS)["stats"]["tradeCount"] == 0
    lhb("2026-10-19", 0, 300, lc=0, sc=100)                        # 多头榜 0 = 未上榜
    assert run(FOLLOW, NIGHT_BARS)["stats"]["tradeCount"] == 0
    lhb("2026-10-19", 400, 400, lc=100, sc=100)                    # 变化 0
    assert run(FOLLOW, NIGHT_BARS)["stats"]["tradeCount"] == 0


def test_follow_alias_seat_accepted_and_other_seats_ignored():
    lhb("2026-10-19", 500, 300, lc=100, sc=0, seat="国泰君安期货（代客）")
    lhb("2026-10-19", 500, 300, lc=100, sc=0, seat="东方财富")
    assert run(FOLLOW, NIGHT_BARS)["stats"]["tradeCount"] == 0
    lhb("2026-10-19", 100, 300, lc=0, sc=100, seat="国泰君安")      # 交易所写法「国泰君安」
    assert [t["side"] for t in run(FOLLOW, NIGHT_BARS)["trades"]] == ["short"]


# ----------------------------- lhb_guotai_net：看净持仓 -----------------------------

def test_net_positive_position_goes_long_at_night_open_exits_next_day_close():
    lhb("2026-10-19", 500, 300)                                    # +200 -> 做多
    r = run(NET, NIGHT_BARS)
    assert r["stats"]["tradeCount"] == 1
    t = r["trades"][0]
    assert (t["side"], t["entryPrice"], t["exitPrice"], t["lots"]) == ("long", 1005.0, 1030.0, 1)
    assert t["entryTime"] == "2026-10-19 21:01:00" and t["exitTime"] == "2026-10-20 15:00:00"
    assert t["reason"] == "收盘平仓" and "国泰君安期货" in t["signal"] and "净持仓+200" in t["signal"]
    assert t["profit"] == (1030 - 1005) * 10


def test_net_negative_position_goes_short():
    lhb("2026-10-19", 300, 500)                                    # -200 -> 做空
    t = run(NET, NIGHT_BARS)["trades"][0]
    assert (t["side"], t["entryPrice"], t["exitPrice"]) == ("short", 1005.0, 1030.0)
    assert t["profit"] == (1005 - 1030) * 10


def test_net_ignores_change_and_looks_only_at_position():
    lhb("2026-10-19", 500, 300, lc=0, sc=300)                      # 变化 -300，但净持仓 +200 -> 做多
    assert [t["side"] for t in run(NET, NIGHT_BARS)["trades"]] == ["long"]


def test_net_no_night_product_enters_next_day_morning_open():
    lhb("2026-10-19", 500, 300, contract="JD2701")
    t = run(NET, DAY_BARS, symbol=NO_NIGHT)["trades"][0]
    assert (t["side"], t["entryTime"], t["entryPrice"], t["exitTime"], t["exitPrice"]) == (
        "long", "2026-10-20 09:01:00", 1010.0, "2026-10-20 15:00:00", 1030.0)


def test_net_night_product_without_night_bars_does_not_trade():
    lhb("2026-10-19", 500, 300)
    assert run(NET, DAY_BARS)["stats"]["tradeCount"] == 0


def test_net_not_listed_on_either_side_or_zero_net_means_no_trade():
    assert run(NET, NIGHT_BARS)["stats"]["tradeCount"] == 0        # 没有龙虎榜数据
    lhb("2026-10-19", 500, None)                                   # 没上空头榜
    assert run(NET, NIGHT_BARS)["stats"]["tradeCount"] == 0
    lhb("2026-10-19", 0, 300)                                      # 多头榜 0 = 未上榜
    assert run(NET, NIGHT_BARS)["stats"]["tradeCount"] == 0
    lhb("2026-10-19", 400, 400)                                    # 净持仓 0
    assert run(NET, NIGHT_BARS)["stats"]["tradeCount"] == 0


def test_net_alias_seat_accepted_and_other_seats_ignored():
    lhb("2026-10-19", 500, 300, seat="国泰君安期货（代客）")
    lhb("2026-10-19", 500, 300, seat="东方财富")
    assert run(NET, NIGHT_BARS)["stats"]["tradeCount"] == 0
    lhb("2026-10-19", 100, 300, seat="国泰君安")                   # 交易所写法「国泰君安」
    assert [t["side"] for t in run(NET, NIGHT_BARS)["trades"]] == ["short"]
