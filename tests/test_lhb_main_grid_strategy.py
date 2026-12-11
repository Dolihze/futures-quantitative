"""龙虎榜·跟随主力（全体上榜期货公司合计）的反网格策略：
python -m pytest tests/test_lhb_main_grid_strategy.py -q

lhb_main_net_grid：信号日 D 同时上多头榜和空头榜的所有期货公司「净持仓」（多头持仓 − 空头持仓）之和 > 0 做多，< 0 做空；
lhb_main_follow_grid：同上，但看「净持仓变化」（多头变动 − 空头变动）之和。
开仓点 / 加仓 / 止损 / 收盘平仓 / 榜单对应：同 lhb_guotai_net_grid 和反网格策略。
"""
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
from backend.core import backtest_engine as be  # noqa: E402
from backend.core import lhb_seat_store  # noqa: E402

NET, FOLLOW = "lhb_main_net_grid", "lhb_main_follow_grid"
SYMBOL = "FU2611"        # 有夜盘（23:00 收），tickSize=1
D1, D2 = "2026-10-19", "2026-10-20"      # 周一、周二


def lhb(day, seat, lp, sp, lc=0, sc=0, contract="FU2611", is_total=0):
    lhb_seat_store.import_rows("test.csv", [{
        "trade_date": day, "exchange": "SHFE", "product": "FU", "contract": contract, "seat": seat,
        "is_total": is_total, "granularity": "合约级",
        "long_position": lp, "long_change": lc, "short_position": sp, "short_change": sc,
        "net_position": (lp or 0) - (sp or 0)}])


def flat(time, price):
    return {"time": time, "open": price, "high": price, "low": price, "close": price, "volume": 1}


def day_session(day, p=1000):
    return [flat(f"{day} 09:05:00", p), flat(f"{day} 11:30:00", p),
            flat(f"{day} 13:35:00", p), flat(f"{day} 15:00:00", p)]


def run(sid, bars, symbol=SYMBOL):
    return be.run_backtest(bars, sid, symbol, lots=5)


def sides(trades):
    return [(t["side"], t["entryTime"][11:16]) for t in trades if t["signal"].endswith("首单")]


BARS = day_session(D1) + day_session(D2)


# ----------------------------- 注册 -----------------------------

def test_registered():
    for sid, name, key in ((NET, "跟随主力净持仓的反网格策略", "净持仓"),
                           (FOLLOW, "跟随主力净持仓变化的反网格策略", "净持仓变化")):
        s = be.STRATEGIES[sid]
        assert s.managed and s.period == "1" and s.category == "龙虎榜" and s.name == name
        text = s.description + " ".join(map(str, (s.params or {}).values()))
        for k in (key, "同时上多头榜和空头榜", "30 跳", "50 跳", "加仓", "止损", "11:30"):
            assert k in text, (sid, k)
    ids = [x["id"] for x in be.list_strategies()]
    assert ids[:2] == [FOLLOW, NET]                                 # 最新创建，排在最前


# ----------------------------- 跟随主力净持仓 -----------------------------

def test_net_sum_positive_goes_long():
    lhb(D1, "甲期货", 500, 300)           # +200
    lhb(D1, "乙期货", 100, 250)           # -150
    lhb(D1, "丙期货", 400, 350)           # +50  -> 总和 +100
    assert sides(run(NET, BARS)["trades"]) == [("long", "09:05"), ("long", "13:35")]


def test_net_sum_negative_goes_short():
    lhb(D1, "甲期货", 500, 300)           # +200
    lhb(D1, "乙期货", 100, 850)           # -750 -> 总和 -550
    assert sides(run(NET, BARS)["trades"]) == [("short", "09:05"), ("short", "13:35")]


def test_net_only_counts_seats_on_both_boards():
    lhb(D1, "甲期货", 500, 300)           # +200（计入）
    lhb(D1, "乙期货", 9000, None)         # 没上空头榜：不计入
    lhb(D1, "丙期货", 0, 9000)            # 多头榜 0 = 未上榜：不计入
    assert sides(run(NET, BARS)["trades"]) == [("long", "09:05"), ("long", "13:35")]


def test_net_ignores_total_rows_and_other_contracts():
    lhb(D1, "甲期货", 100, 300)           # -200（计入）
    lhb(D1, "乙期货", 9000, 100, is_total=1, contract="")          # 品种级汇总行：不计入
    lhb(D1, "丙期货", 9000, 100, contract="FU2612")                # 其它合约：不计入
    assert sides(run(NET, BARS)["trades"]) == [("short", "09:05"), ("short", "13:35")]


def test_net_no_data_no_seat_on_both_boards_or_zero_sum_means_no_trade():
    assert run(NET, BARS)["stats"]["tradeCount"] == 0               # 没有龙虎榜数据
    lhb(D1, "甲期货", 500, None)
    assert run(NET, BARS)["stats"]["tradeCount"] == 0               # 没有席位同时上两榜
    lhb(D1, "乙期货", 400, 300)           # +100
    lhb(D1, "丙期货", 300, 400)           # -100 -> 总和 0
    assert run(NET, BARS)["stats"]["tradeCount"] == 0


def test_net_ignores_change_columns():
    lhb(D1, "甲期货", 500, 300, lc=-900, sc=900)                    # 净持仓 +200，变化 -1800
    assert {t["side"] for t in run(NET, BARS)["trades"]} == {"long"}


# ----------------------------- 跟随主力净持仓变化 -----------------------------

def test_follow_sum_positive_goes_long_and_negative_goes_short():
    lhb(D1, "甲期货", 500, 300, lc=80, sc=10)       # +70
    lhb(D1, "乙期货", 400, 300, lc=-20, sc=30)      # -50 -> +20
    assert sides(run(FOLLOW, BARS)["trades"]) == [("long", "09:05"), ("long", "13:35")]
    lhb(D1, "丙期货", 400, 300, lc=-200, sc=0)      # -200 -> -180
    assert sides(run(FOLLOW, BARS)["trades"]) == [("short", "09:05"), ("short", "13:35")]


def test_follow_ignores_position_levels_and_unlisted_sides():
    lhb(D1, "甲期货", 100, 900, lc=5, sc=0)         # 净持仓 -800，变化 +5（计入）
    lhb(D1, "乙期货", 0, 500, lc=-999, sc=0)        # 多头榜 0 = 未上榜：不计入
    lhb(D1, "丙期货", 500, 300, lc=None, sc=0)      # 变动缺失：不计入
    assert {t["side"] for t in run(FOLLOW, BARS)["trades"]} == {"long"}


def test_follow_zero_sum_or_no_data_means_no_trade():
    assert run(FOLLOW, BARS)["stats"]["tradeCount"] == 0
    lhb(D1, "甲期货", 500, 300, lc=10, sc=0)
    lhb(D1, "乙期货", 500, 300, lc=0, sc=10)        # 总和 0
    assert run(FOLLOW, BARS)["stats"]["tradeCount"] == 0


# ----------------------------- 榜单对应：与国泰君安反网格一致 -----------------------------

def test_night_round_uses_same_day_and_day_rounds_use_previous_day():
    lhb(D1, "甲期货", 500, 300)                      # D1 +200
    lhb(D2, "甲期货", 300, 500)                      # D2 -200
    bars = (day_session(D1) + [flat(f"{D1} 21:05:00", 1000), flat(f"{D1} 23:00:00", 1000)]
            + day_session(D2) + [flat(f"{D2} 21:05:00", 1000), flat(f"{D2} 23:00:00", 1000)])
    t = run(NET, bars)["trades"]
    assert [(x["entryTime"][:10], x["entryTime"][11:16], x["side"]) for x in t if x["signal"].endswith("首单")] == [
        (D1, "21:05", "long"), (D2, "09:05", "long"), (D2, "13:35", "long"), (D2, "21:05", "short")]


def test_grid_behavior_adds_every_30_ticks_and_closes_at_1130():
    lhb(D1, "甲期货", 500, 300)
    bars = day_session(D1) + [
        flat(f"{D2} 09:05:00", 1000),
        {"time": f"{D2} 09:06:00", "open": 1000, "high": 1031, "low": 1000, "close": 1031, "volume": 1},
        {"time": f"{D2} 11:30:00", "open": 1031, "high": 1031, "low": 1031, "close": 1050, "volume": 1},
    ]
    t = run(NET, bars)["trades"]
    assert [(x["side"], x["entryPrice"], x["exitPrice"], x["reason"], x["signal"]) for x in t] == [
        ("long", 1000, 1050, "收盘平仓", "主力网格多·首单"),
        ("long", 1030, 1050, "收盘平仓", "主力网格多·第1次加仓"),
    ]
    assert {x["lots"] for x in t} == {1}
