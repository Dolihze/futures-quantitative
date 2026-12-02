"""量化策略「每轮收盘平仓」按品种适配：python -m pytest tests/test_rounds_by_product.py -q

所有策略共用 trading_sessions.round_plan / backtest_engine._Rounds 推算每一轮的开仓点和收盘点：
  商品多数夜盘 21:05 开、23:00 收；有色 01:00 收；贵金属 / 原油 02:30 收；没有夜盘的品种没有夜盘这一轮；
  中金所股指 09:35 / 13:05 开仓；国债下午 15:15 收盘。
"""
import os
import sys

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from backend.core import backtest_engine as be  # noqa: E402
from backend.core import trading_sessions as ts  # noqa: E402


def flat(time, p, v=1):
    return {"time": time, "open": p, "high": p, "low": p, "close": p, "volume": v}


def bar(time, o, h, l, c, v=1):
    return {"time": time, "open": o, "high": h, "low": l, "close": c, "volume": v}


# ---------------------------------------------------------------------------
# round_plan：各品种的轮次
# ---------------------------------------------------------------------------
def plan(symbol):
    return [(r["open"], r["close"]) for r in ts.round_plan(symbol)]


def test_most_commodities_close_the_night_round_at_2300():
    for sym in ("fu2611", "rb2701", "m2701", "sr2701", "bu2612"):
        assert plan(sym) == [("09:05", "11:30"), ("13:35", "15:00"), ("21:05", "23:00")], sym


def test_nonferrous_metals_close_the_night_round_at_0100():
    for sym in ("cu2612", "al2612", "zn2612", "ni2612"):
        assert plan(sym) == [("09:05", "11:30"), ("13:35", "15:00"), ("21:05", "01:00")], sym


def test_precious_metals_and_crude_close_the_night_round_at_0230():
    for sym in ("au2612", "ag2612", "sc2612"):
        assert plan(sym) == [("09:05", "11:30"), ("13:35", "15:00"), ("21:05", "02:30")], sym


def test_products_without_night_session_have_no_night_round():
    for sym in ("lh2701", "jd2701", "ap2701", "lc2701"):
        assert plan(sym) == [("09:05", "11:30"), ("13:35", "15:00")], sym
        assert all(not r["night"] for r in ts.round_plan(sym))


def test_stock_index_rounds_open_five_minutes_after_0930_and_1300():
    for sym in ("IF2606", "IH2606", "IC2606", "IM2606"):
        assert plan(sym) == [("09:35", "11:30"), ("13:05", "15:00")], sym
    assert [r["first"] for r in ts.round_plan("IF2606")] == ["09:31", "13:01"]


def test_treasury_bond_afternoon_round_closes_at_1515():
    for sym in ("T2606", "TF2606", "TS2606", "TL2606"):
        assert plan(sym) == [("09:35", "11:30"), ("13:05", "15:15")], sym


def test_small_break_in_the_morning_does_not_split_a_round():
    # 早盘一 09:00-10:15 与早盘二 10:30-11:30 之间只是小节休息：同一轮，收盘在 11:30 而不是 10:15
    assert [r["close"] for r in ts.round_plan("fu2611")][0] == "11:30"


def test_night_round_is_last_and_flagged():
    rp = ts.round_plan("au2612")
    assert [r["night"] for r in rp] == [False, False, True]
    assert rp[-1]["first"] == "21:01"


def test_unknown_product_falls_back_to_default_template():
    assert plan("zz9999") == [("09:05", "11:30"), ("13:35", "15:00"), ("21:05", "23:00")]


# ---------------------------------------------------------------------------
# _Rounds.is_close：夜盘收盘跨零点
# ---------------------------------------------------------------------------
def test_is_close_night_round_ending_before_midnight_requires_same_calendar_day():
    rounds = be._Rounds("FU2611")
    bars = [flat("2026-10-20 21:05:00", 100), flat("2026-10-20 23:00:00", 100), flat("2026-10-21 23:00:00", 100)]
    rnd = rounds.at(bars, 0)
    assert rnd["close"] == "23:00"
    assert rounds.is_close(rnd, bars, 0, 1) is True
    assert rounds.is_close(rnd, bars, 0, 2) is False        # 第二天的 23:00 不是这一轮的


def test_is_close_night_round_ending_after_midnight_needs_a_later_calendar_day():
    rounds = be._Rounds("AU2612")
    bars = [flat("2026-10-20 21:05:00", 100), flat("2026-10-20 23:00:00", 100),
            flat("2026-10-21 01:00:00", 100), flat("2026-10-21 02:30:00", 100)]
    rnd = rounds.at(bars, 0)
    assert rnd["close"] == "02:30" and rnd["night"]
    assert rounds.is_close(rnd, bars, 0, 1) is False        # 23:00 不是金的收盘
    assert rounds.is_close(rnd, bars, 0, 2) is False        # 01:00 也不是
    assert rounds.is_close(rnd, bars, 0, 3) is True         # 次日 02:30 才是


def test_is_close_day_round_only_compares_time_of_day():
    rounds = be._Rounds("FU2611")
    bars = [flat("2026-10-20 09:05:00", 100), flat("2026-10-20 11:30:00", 100)]
    rnd = rounds.at(bars, 0)
    assert rounds.is_close(rnd, bars, 0, 1) is True


# ---------------------------------------------------------------------------
# 策略行为：收盘平仓点随品种变
# ---------------------------------------------------------------------------
def night_up_round(day, next_day, *, closes):
    """夜盘轮：21:01 开 1000，21:05 收 1020（上涨）-> 带判断的反网格做空；之后价格不动，收盘点给定。"""
    out = [bar(f"{day} 21:01:00", 1000, 1000, 1000, 1000)]
    out += [flat(f"{day} 21:0{m}:00", 1010) for m in (2, 3, 4)]
    out.append(flat(f"{day} 21:05:00", 1020))
    for t in closes:
        d = day if t >= "20:00" else next_day
        out.append(flat(f"{d} {t}:00", 1020))
    return out


def reasons(res):
    return [(t["entryTime"][11:16], t["exitTime"][5:16], t["reason"]) for t in res["trades"]]


def test_judged_grid_closes_night_round_at_0230_for_gold():
    # 沪金夜盘 02:30 收：23:00、01:00 都不平仓，持有到次日 02:30
    bars = night_up_round("2026-10-20", "2026-10-21", closes=["23:00", "01:00", "02:30"])
    res = be.run_backtest(bars, "judged_grid", "au2612")
    assert [(e, x, r) for e, x, r in reasons(res)] == [("21:05", "10-21 02:30", "收盘平仓")]


def test_judged_grid_closes_night_round_at_0100_for_copper():
    bars = night_up_round("2026-10-20", "2026-10-21", closes=["23:00", "01:00", "02:30"])
    res = be.run_backtest(bars, "judged_grid", "cu2612")
    assert reasons(res) == [("21:05", "10-21 01:00", "收盘平仓")]


def test_judged_grid_closes_night_round_at_2300_for_fuel_oil():
    bars = night_up_round("2026-10-20", "2026-10-21", closes=["23:00", "01:00"])
    res = be.run_backtest(bars, "judged_grid", "fu2611")
    assert reasons(res) == [("21:05", "10-20 23:00", "收盘平仓")]


def test_no_night_round_for_day_only_product():
    # 生猪没有夜盘：即使行情里混进了 21:05 的 K 线，也不会开夜盘这一轮
    bars = night_up_round("2026-10-20", "2026-10-21", closes=["23:00"])
    for sid in ("reversal", "anti_martingale", "anti_grid_short", "judged_grid", "judged_grid_mr"):
        assert be.run_backtest(bars, sid, "lh2701")["trades"] == [], sid


def test_all_strategies_see_night_round_for_gold_but_not_for_hog():
    bars = night_up_round("2026-10-20", "2026-10-21", closes=["02:30"])
    assert be.run_backtest(bars, "anti_martingale", "au2612")["trades"] != []
    assert be.run_backtest(bars, "anti_martingale", "lh2701")["trades"] == []


def test_stock_index_round_opens_at_0935_not_0905():
    # 股指 09:30 开盘：09:05 不是开仓点；09:35（第 5 分钟）才是
    bars = [flat("2026-10-20 09:05:00", 4000), flat("2026-10-20 09:35:00", 4000), flat("2026-10-20 11:30:00", 4000)]
    res = be.run_backtest(bars, "anti_martingale", "IF2606")
    assert reasons(res) == [("09:35", "10-20 11:30", "收盘平仓")]


def test_stock_index_judged_direction_uses_its_own_first_bar():
    # 股指第一根是 09:31：09:31 开 4000，09:35 收 4010（上涨）-> 做空
    bars = [bar("2026-10-20 09:31:00", 4000, 4000, 4000, 4000)] + [flat(f"2026-10-20 09:3{m}:00", 4005) for m in (2, 3, 4)] \
        + [flat("2026-10-20 09:35:00", 4010), flat("2026-10-20 11:30:00", 4010)]
    res = be.run_backtest(bars, "judged_grid", "IF2606")
    assert [t["side"] for t in res["trades"]] == ["short"]
    # 同样的数据在商品上没有 09:35 这个开仓点（商品第 5 分钟是 09:05），所以不会触发
    assert be.run_backtest(bars, "judged_grid", "fu2611")["trades"] == []


def test_treasury_bond_afternoon_round_closes_at_1515():
    bars = [flat("2026-10-20 13:05:00", 100), flat("2026-10-20 15:00:00", 100), flat("2026-10-20 15:15:00", 100)]
    res = be.run_backtest(bars, "anti_martingale", "T2606")
    assert reasons(res) == [("13:05", "10-20 15:15", "收盘平仓")]
    # 同样的数据在商品上 15:00 就平了
    bars2 = [flat("2026-10-20 13:35:00", 100), flat("2026-10-20 15:00:00", 100), flat("2026-10-20 15:15:00", 100)]
    assert reasons(be.run_backtest(bars2, "anti_martingale", "fu2611")) == [("13:35", "10-20 15:00", "收盘平仓")]


def test_reversal_and_open_chase_also_follow_the_product_close_time():
    # 开盘追多：沪金（tick 0.02）夜盘 21:05 开仓后持有到 02:30（不被 23:00 / 01:00 平掉）
    # 昨收 1000.00；夜盘最低 999.60（低于昨收 20 跳，在 50 跳内），第 5 根收 1000.20（比最低拉起 0.60 = 30 跳）
    prev = [flat("2026-10-19 14:59:00", 1000), flat("2026-10-19 15:00:00", 1000)]
    night = [bar("2026-10-20 21:01:00", 1000, 1000, 999.60, 999.80),
             bar("2026-10-20 21:02:00", 999.8, 999.8, 999.80, 999.80),
             bar("2026-10-20 21:03:00", 999.8, 999.8, 999.80, 999.80),
             bar("2026-10-20 21:04:00", 999.8, 999.8, 999.80, 999.80),
             bar("2026-10-20 21:05:00", 999.8, 1000.2, 999.80, 1000.2),
             flat("2026-10-20 23:00:00", 1000.2), flat("2026-10-21 01:00:00", 1000.2), flat("2026-10-21 02:30:00", 1000.2)]
    res = be.run_backtest(prev + night, "open_chase_long", "au2612")
    assert reasons(res) == [("21:05", "10-21 02:30", "收盘平仓")]


def test_prev_close_for_bond_ignores_the_1516_tail_and_uses_1515():
    rounds = be._Rounds("T2606")
    bars = [flat("2026-10-19 15:15:00", 100), flat("2026-10-19 15:16:00", 103),   # 15:16 尾笔不能当收盘
            flat("2026-10-20 09:31:00", 99)]
    assert be._prev_close(bars, 2, rounds) == 100


def test_descriptions_no_longer_hardcode_2300_as_the_only_night_close():
    for sid, s in be.STRATEGIES.items():
        text = s.description + " ".join(map(str, (s.params or {}).values()))
        assert "夜盘收盘" in text, sid
        assert "02:30" in text, sid


@pytest.mark.parametrize("sid", ["reversal", "anti_martingale", "anti_grid_short", "judged_grid", "judged_grid_mr",
                                 "open_chase_long"])
def test_every_round_strategy_is_listed_and_uses_rounds(sid):
    assert be.STRATEGIES[sid].managed and be.STRATEGIES[sid].period == "1"
