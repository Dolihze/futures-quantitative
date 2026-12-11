"""龙虎榜·跟随主力净持仓的反网格策略（lhb_guotai_net_grid）：
python -m pytest tests/test_lhb_guotai_net_grid_strategy.py -q

方向：信号日 D 国泰君安期货净持仓（多头持仓 − 空头持仓）为正 -> 做多，为负 -> 做空（同 lhb_guotai_net）；
开仓点 / 加仓 / 止损 / 收盘平仓：同反网格策略（09:05 / 13:35 / 21:05 各一轮，每朝有利方向 30 跳加 1 手，均价不利 50 跳止损）。
榜单对应：D 日榜单用于 D 日夜盘（21:05 轮）和 D+1 日日盘（09:05、13:35 轮）。
"""
import os
import sys

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
from backend.core import backtest_engine as be  # noqa: E402
from backend.core import lhb_seat_store  # noqa: E402

SID = "lhb_guotai_net_grid"
SEAT = "国泰君安期货"
SYMBOL = "FU2611"        # 有夜盘（23:00 收），tickSize=1，multiplier=10
NO_NIGHT = "JD2701"      # 仅日盘

D1, D2 = "2026-10-19", "2026-10-20"      # 周一、周二


def lhb(day, lp, sp, seat=SEAT, contract="FU2611"):
    lhb_seat_store.import_rows("test.csv", [{
        "trade_date": day, "exchange": "SHFE", "product": "FU", "contract": contract, "seat": seat,
        "is_total": 0, "granularity": "合约级",
        "long_position": lp, "long_change": 0, "short_position": sp, "short_change": 0,
        "net_position": (lp or 0) - (sp or 0)}])


def b(time, o, h, l, c, v=1):
    return {"time": time, "open": o, "high": h, "low": l, "close": c, "volume": v}


def flat(time, price):
    return b(time, price, price, price, price)


def day_session(day, p=1000):
    """一个交易日的日盘：09:05 开首单，11:30 收盘；13:35 开首单，15:00 收盘，价格始终不变。"""
    return [flat(f"{day} 09:05:00", p), flat(f"{day} 11:30:00", p),
            flat(f"{day} 13:35:00", p), flat(f"{day} 15:00:00", p)]


def run(bars, symbol=SYMBOL):
    return be.run_backtest(bars, SID, symbol, lots=5)


def rounds_of(trades):
    """[(方向, 开仓时刻 HH:MM)]，只看首单。"""
    return [(t["side"], t["entryTime"][11:16]) for t in trades if t["signal"].endswith("首单")]


# ----------------------------- 注册 -----------------------------

def test_registered_as_managed_one_minute_lhb_strategy():
    s = be.STRATEGIES[SID]
    assert s.managed and s.period == "1" and s.category == "龙虎榜" and s.name == "跟随国泰君安净持仓的反网格策略"
    assert SID in [x["id"] for x in be.list_strategies()]
    text = s.description + " ".join(map(str, (s.params or {}).values()))
    for key in ("国泰君安期货", "净持仓", "30 跳", "50 跳", "加仓", "止损", "11:30"):
        assert key in text, key


# ----------------------------- 方向：由净持仓决定；榜单对应关系 -----------------------------

def test_day_rounds_use_previous_trading_day_net_position_long():
    lhb(D1, 500, 300)                                          # D1 净持仓 +200 -> D2 日盘各轮做多
    bars = day_session(D1) + day_session(D2)
    t = run(bars)["trades"]
    # D1 本身没有「昨天」的榜单（第一个交易日），不开仓；D2 的 09:05 / 13:35 两轮做多
    assert rounds_of(t) == [("long", "09:05"), ("long", "13:35")]
    assert all(x["entryTime"].startswith(D2) for x in t)


def test_day_rounds_use_previous_trading_day_net_position_short():
    lhb(D1, 300, 500)                                          # -200 -> 做空
    t = run(day_session(D1) + day_session(D2))["trades"]
    assert rounds_of(t) == [("short", "09:05"), ("short", "13:35")]


def test_night_round_uses_same_day_net_position_and_next_day_rounds_too():
    lhb(D1, 500, 300)                                          # D1 +200
    lhb(D2, 300, 500)                                          # D2 -200
    bars = (day_session(D1) + [flat(f"{D1} 21:05:00", 1000), flat(f"{D1} 23:00:00", 1000)]
            + day_session(D2) + [flat(f"{D2} 21:05:00", 1000), flat(f"{D2} 23:00:00", 1000)])
    t = run(bars)["trades"]
    assert [(x["entryTime"][:10], x["entryTime"][11:16], x["side"]) for x in t if x["signal"].endswith("首单")] == [
        (D1, "21:05", "long"),        # D1 夜盘：D1 榜单（+200）
        (D2, "09:05", "long"),        # D2 日盘：D1 榜单（+200）
        (D2, "13:35", "long"),
        (D2, "21:05", "short"),       # D2 夜盘：D2 榜单（-200）
    ]


def test_ignores_change_and_looks_only_at_net_position():
    lhb_seat_store.import_rows("test.csv", [{
        "trade_date": D1, "exchange": "SHFE", "product": "FU", "contract": "FU2611", "seat": SEAT,
        "is_total": 0, "granularity": "合约级",
        "long_position": 500, "long_change": 0, "short_position": 300, "short_change": 300,   # 变化 -300，净持仓 +200
        "net_position": 200}])
    t = run(day_session(D1) + day_session(D2))["trades"]
    assert {x["side"] for x in t} == {"long"}


# ----------------------------- 不开仓的情形 -----------------------------

def test_no_data_unlisted_side_or_zero_net_means_no_trade():
    bars = day_session(D1) + day_session(D2)
    assert run(bars)["stats"]["tradeCount"] == 0               # 没有龙虎榜数据
    lhb(D1, 500, None)                                         # 没上空头榜
    assert run(bars)["stats"]["tradeCount"] == 0
    lhb(D1, 0, 300)                                            # 多头榜 0 = 未上榜
    assert run(bars)["stats"]["tradeCount"] == 0
    lhb(D1, 400, 400)                                          # 净持仓 0
    assert run(bars)["stats"]["tradeCount"] == 0


def test_alias_seat_accepted_and_other_seats_ignored():
    lhb(D1, 500, 300, seat="国泰君安期货（代客）")
    lhb(D1, 500, 300, seat="东方财富")
    bars = day_session(D1) + day_session(D2)
    assert run(bars)["stats"]["tradeCount"] == 0
    lhb(D1, 100, 300, seat="国泰君安")                          # 交易所写法「国泰君安」
    assert {x["side"] for x in run(bars)["trades"]} == {"short"}


def test_missing_trading_day_between_signal_and_trade_uses_no_stale_signal():
    # D1 有榜单，但行情里 D1 和 D3 之间还有 D2（榜单缺 D2）：D3 的「昨天」是 D2，没有榜单 -> 不开仓
    lhb(D1, 500, 300)
    d3 = "2026-10-21"
    t = run(day_session(D1) + day_session(D2) + day_session(d3))["trades"]
    assert {x["entryTime"][:10] for x in t} == {D2}            # 只有 D2（昨天 = D1）开了仓，D3 没有


def test_night_round_without_same_day_day_session_does_not_trade():
    lhb(D1, 500, 300)
    # 只有夜盘数据、没有 D1 日盘（缺数据），夜盘与榜单对不上
    bars = [flat(f"{D1} 21:05:00", 1000), flat(f"{D1} 23:00:00", 1000)]
    assert run(bars)["stats"]["tradeCount"] == 0


def test_no_night_product_has_only_day_rounds():
    lhb(D1, 500, 300, contract="JD2701")
    bars = day_session(D1) + [flat(f"{D1} 21:05:00", 1000)] + day_session(D2)
    t = run(bars, symbol=NO_NIGHT)["trades"]
    assert rounds_of(t) == [("long", "09:05"), ("long", "13:35")]


# ----------------------------- 网格行为：与反网格策略一致 -----------------------------

def test_long_grid_adds_every_30_ticks_and_closes_at_1130():
    lhb(D1, 500, 300)
    bars = day_session(D1) + [
        flat(f"{D2} 09:05:00", 1000),                                  # 首单 1000
        b(f"{D2} 09:06:00", 1000, 1031, 1000, 1031),                   # +30 跳 -> 加第 2 手 @1030
        b(f"{D2} 09:07:00", 1031, 1062, 1031, 1060),                   # +60 跳 -> 加第 3 手 @1060
        b(f"{D2} 11:30:00", 1060, 1062, 1058, 1050),                   # 11:30 收盘 1050 全平
    ]
    t = run(bars)["trades"]
    assert [(x["side"], x["entryPrice"], x["exitPrice"], x["reason"], x["signal"]) for x in t] == [
        ("long", 1000, 1050, "收盘平仓", "主力网格多·首单"),
        ("long", 1030, 1050, "收盘平仓", "主力网格多·第1次加仓"),
        ("long", 1060, 1050, "收盘平仓", "主力网格多·第2次加仓"),
    ]
    assert [x["profit"] for x in t] == [500.0, 200.0, -100.0]


def test_short_grid_adds_on_the_way_down_and_stops_out_after_50_ticks():
    lhb(D1, 300, 500)                                                  # 做空
    bars = day_session(D1) + [
        flat(f"{D2} 09:05:00", 1000),                                  # 首单空 1000
        b(f"{D2} 09:06:00", 1000, 1000, 969, 969),                     # -30 跳 -> 加第 2 手 @970
        b(f"{D2} 09:07:00", 969, 1011, 969, 1011),                     # 均价 985，止损 1035 未到
        b(f"{D2} 09:08:00", 1011, 1036, 1011, 1036),                   # 触及 1035 -> 止损
    ]
    t = run(bars)["trades"]
    assert [(x["side"], x["entryPrice"], x["exitPrice"], x["reason"]) for x in t] == [
        ("short", 1000, 1035, "止损"), ("short", 970, 1035, "止损")]


def test_stop_out_ends_the_round_and_next_round_reopens_with_same_direction():
    lhb(D1, 500, 300)
    bars = day_session(D1) + [
        flat(f"{D2} 09:05:00", 1000),
        b(f"{D2} 09:06:00", 1000, 1000, 949, 949),                     # 触及 950 -> 止损，本轮结束
        flat(f"{D2} 11:30:00", 949),
        flat(f"{D2} 13:35:00", 949),                                   # 下午轮：方向仍由同一份榜单决定 -> 再开多
        flat(f"{D2} 15:00:00", 960),
    ]
    t = run(bars)["trades"]
    assert [(x["side"], x["entryTime"][11:16], x["reason"]) for x in t] == [
        ("long", "09:05", "止损"), ("long", "13:35", "收盘平仓")]
    assert t[0]["profit"] == -500.0 and t[1]["profit"] == 110.0


def test_lots_parameter_is_ignored_always_one_lot_per_fill():
    lhb(D1, 500, 300)
    assert {x["lots"] for x in run(day_session(D1) + day_session(D2))["trades"]} == {1}
