"""开盘追多策略（backtest_engine.strategy_open_chase_long）：python -m pytest tests/test_open_chase_long.py -q

规则（FU：1 跳 = 1 元；AU：1 跳 = 0.02 元）：
  - 每天 09:05 / 13:35 / 21:05 各一轮，第一根 1 分钟线 09:01 / 13:31 / 21:01，到第 5 根（09:05）共 5 根；
  - low = 这 5 根的最低价；昨收 = 这个交易日之前最后一个日盘交易时段里最后一笔成交的收盘价；
  - 必须下探：昨收 - low > 0 且 <= 50 跳；
  - 买入：第 5 根收盘 - low >= 30 跳，按第 5 根收盘价买入 1 手；
  - 止盈：从最低点涨满 100 跳；止损：买入价下 20 跳；同一根同时触及按止损；
  - 未止盈止损则 11:30 / 15:00 / 23:00 收盘价平仓。
期望值全部手算，注释里写了推导。
"""
import os
import sys

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
from backend.core import backtest_engine as be  # noqa: E402

DAY = "2026-10-20"


def b(time, o, h, l, c, v=1):
    return {"time": time, "open": o, "high": h, "low": l, "close": c, "volume": v}


def flat(time, p, v=1):
    return b(time, p, p, p, p, v)


def run(bars, symbol="FU2611"):
    return be.run_backtest(bars, "open_chase_long", symbol, lots=5)


def prev_day_close(price, day="2026-10-19"):
    """前一个交易日日盘收盘：15:00 有成交的一根，作为昨收。"""
    return [flat(f"{day} 14:59:00", price), flat(f"{day} 15:00:00", price)]


def open_five(day, first, low_price, close_price, *, times=("01", "02", "03", "04", "05"), hh="09", open_price=None,
              low_at=1):
    """开盘后 5 根 1 分钟线（hh:01 ~ hh:05）。low_at 指定哪一根的 low 是最低点，其余的 low 比它高 5。
    最后一根（第 5 根）收在 close_price。"""
    out = []
    op = open_price if open_price is not None else low_price + 5
    for idx, mm in enumerate(times, start=1):
        lo = low_price if idx == low_at else low_price + 5
        c = close_price if idx == len(times) else low_price + 5
        out.append(b(f"{day} {hh}:{mm}:00", op, max(op, c, lo + 5), lo, c))
    return out


def day_session(first_bars, prev):
    return prev + first_bars


# ---------------------------------------------------------------------------
# 注册信息
# ---------------------------------------------------------------------------
def test_registered_as_managed_one_minute_strategy_and_listed_first():
    s = be.STRATEGIES["open_chase_long"]
    assert s.name == "开盘追多" and s.period == "1" and s.managed
    assert "open_chase_long" in [x["id"] for x in be.list_strategies()]
    text = s.description + " ".join(map(str, (s.params or {}).values()))
    for key in ("09:05", "13:35", "21:05", "11:30", "15:00", "23:00", "50 跳", "30 跳", "100 跳", "20 跳", "昨收"):
        assert key in text, key


def test_constants_match_the_spec():
    assert (be.OC_MAX_DROP_TICKS, be.OC_PULL_TICKS, be.OC_TP_TICKS, be.OC_SL_TICKS) == (50, 30, 100, 20)
    # 燃料油：三轮（开仓 / 首根 / 收盘）与原来写死的一致；各品种的差异见 tests/test_rounds_by_product.py
    assert [(r["open"], r["first"], r["close"]) for r in be._Rounds("FU2611").plan] == [
        ("09:05", "09:01", "11:30"), ("13:35", "13:31", "15:00"), ("21:05", "21:01", "23:00")]


# ---------------------------------------------------------------------------
# 买入条件
# ---------------------------------------------------------------------------
def test_buys_when_dip_within_50_ticks_and_pulled_up_30_ticks():
    # 昨收 1000；开盘后最低 970（下探 30 跳，<= 50），第 5 根收 1000（比最低点高 30 跳，>= 30）-> 买入 1000
    bars = prev_day_close(1000) + open_five(DAY, "09:01", 970, 1000) + [flat(f"{DAY} 11:30:00", 1000)]
    r = run(bars)
    assert r["stats"]["tradeCount"] == 1
    t = r["trades"][0]
    assert (t["side"], t["entryPrice"], t["lots"]) == ("long", 1000.0, 1)
    assert t["entryTime"] == f"{DAY} 09:05:00"
    assert t["takeProfit"] == 1070.0 and t["stopLoss"] == 980.0                 # 970+100 / 1000-20


def test_pull_up_boundary_exactly_30_ticks_buys_and_29_does_not():
    ok = prev_day_close(1000) + open_five(DAY, "09:01", 970, 1000)               # 拉起恰好 30 跳
    assert run(ok)["stats"]["tradeCount"] == 1
    no = prev_day_close(1000) + open_five(DAY, "09:01", 970, 999)                # 拉起 29 跳
    assert run(no)["stats"]["tradeCount"] == 0


def test_drop_boundary_exactly_50_ticks_allowed_and_51_not():
    ok = prev_day_close(1000) + open_five(DAY, "09:01", 950, 980)                # 昨收-low = 50 跳（<=50 允许）
    assert run(ok)["stats"]["tradeCount"] == 1
    no = prev_day_close(1000) + open_five(DAY, "09:01", 949, 979)                # 51 跳：跌太多不做
    assert run(no)["stats"]["tradeCount"] == 0


def test_must_dip_below_previous_close_first():
    """最低点不低于昨收（没有先下探）：不做。low == 昨收也不算下探。"""
    above = prev_day_close(1000) + open_five(DAY, "09:01", 1010, 1040)           # 全程在昨收之上
    assert run(above)["stats"]["tradeCount"] == 0
    equal = prev_day_close(1000) + open_five(DAY, "09:01", 1000, 1030)           # 最低点恰好等于昨收
    assert run(equal)["stats"]["tradeCount"] == 0
    just = prev_day_close(1000) + open_five(DAY, "09:01", 999, 1029)             # 比昨收低 1 跳：算下探
    assert run(just)["stats"]["tradeCount"] == 1


def test_low_is_the_minimum_over_all_five_bars_not_just_the_first_or_last():
    # 最低点出现在第 3 根（975，昨收 1000，下探 25 跳）；第 5 根收 1005 -> 拉起 30 跳 -> 买
    bars = prev_day_close(1000) + open_five(DAY, "09:01", 975, 1005, low_at=3)
    assert run(bars)["trades"][0]["takeProfit"] == 1075.0                        # 975 + 100，证明用的是第 3 根的最低点


def test_low_uses_bar_low_not_close():
    """最低点取 K 线的最低价（含影线），不是收盘价：第 2 根影线最低 960，收盘都在 975 以上。"""
    bars = prev_day_close(1000) + [
        b(f"{DAY} 09:01:00", 985, 985, 980, 982),
        b(f"{DAY} 09:02:00", 982, 982, 960, 978),                                # 影线最低 960
        b(f"{DAY} 09:03:00", 978, 980, 975, 979),
        b(f"{DAY} 09:04:00", 979, 981, 977, 980),
        b(f"{DAY} 09:05:00", 980, 992, 979, 990),                                # 收 990：比 960 高 30 跳
    ]
    t = run(bars)["trades"][0]
    assert t["entryPrice"] == 990.0 and t["takeProfit"] == 1060.0                # 960 + 100


def test_uses_close_of_fifth_bar_for_pull_up_not_its_high():
    # 第 5 根最高冲到 1010，但收盘只有 995（比最低 970 高 25 跳 < 30）：不买
    bars = prev_day_close(1000) + [
        flat(f"{DAY} 09:01:00", 975), flat(f"{DAY} 09:02:00", 972), flat(f"{DAY} 09:03:00", 970),
        flat(f"{DAY} 09:04:00", 975),
        b(f"{DAY} 09:05:00", 975, 1010, 975, 995),
    ]
    assert run(bars)["stats"]["tradeCount"] == 0


def test_only_the_fifth_bar_is_judged_later_rallies_do_not_trigger_a_buy():
    """09:05 没拉起 30 跳：这一轮就放弃，哪怕 09:08 之后涨到了也不追（每轮仅在第 5 分钟判断一次）。"""
    bars = prev_day_close(1000) + open_five(DAY, "09:01", 970, 990) + [flat(f"{DAY} 09:08:00", 1010), flat(f"{DAY} 11:30:00", 1010)]
    assert run(bars)["stats"]["tradeCount"] == 0


def test_first_five_minutes_are_inclusive_of_the_first_bar():
    """第一根（09:01，开盘后第 1 分钟）的最低点也算在内。"""
    bars = prev_day_close(1000) + [
        b(f"{DAY} 09:01:00", 990, 990, 965, 985),                                # 开盘就探到 965
        flat(f"{DAY} 09:02:00", 990), flat(f"{DAY} 09:03:00", 992), flat(f"{DAY} 09:04:00", 994),
        flat(f"{DAY} 09:05:00", 995),                                            # 收 995 = 965+30
    ]
    t = run(bars)["trades"][0]
    assert t["entryPrice"] == 995.0 and t["takeProfit"] == 1065.0


def test_the_0900_auction_bar_is_not_part_of_the_window():
    """09:00 这根只是 08:59 集合竞价的单个 tick，不属于开盘后 5 分钟：它的低价不能拉低 low。"""
    bars = prev_day_close(1000) + [
        flat(f"{DAY} 09:00:00", 940, v=0),                                       # 集合竞价价（下探 60 跳，若算进去就不做）
        b(f"{DAY} 09:01:00", 975, 980, 970, 978),
        flat(f"{DAY} 09:02:00", 978), flat(f"{DAY} 09:03:00", 979), flat(f"{DAY} 09:04:00", 980),
        flat(f"{DAY} 09:05:00", 1000),
    ]
    r = run(bars)
    assert r["stats"]["tradeCount"] == 1 and r["trades"][0]["takeProfit"] == 1070.0     # 970 + 100


def test_round_skipped_when_first_bar_is_missing_or_data_too_short():
    no_first = prev_day_close(1000) + [flat(f"{DAY} 09:02:00", 975), flat(f"{DAY} 09:03:00", 975),
                                       flat(f"{DAY} 09:04:00", 975), flat(f"{DAY} 09:05:00", 1005)]
    assert run(no_first)["stats"]["tradeCount"] == 0
    assert run(prev_day_close(1000))["stats"]["tradeCount"] == 0
    assert run([])["stats"]["tradeCount"] == 0


def test_first_bar_must_be_on_the_same_calendar_day():
    """前一天夜盘残留的 09:01 同名 K 线不能当本轮第一根（时间戳 hh:mm 相同但日期不同）。"""
    bars = prev_day_close(1000, "2026-10-18") + [
        flat("2026-10-19 09:01:00", 970),
        flat(f"{DAY} 09:05:00", 1000),
    ]
    assert run(bars)["stats"]["tradeCount"] == 0


def test_no_previous_close_means_no_trade():
    """数据从这一轮才开始，没有昨收：不交易（不能拿开盘价顶替）。"""
    assert run(open_five(DAY, "09:01", 970, 1000) + [flat(f"{DAY} 11:30:00", 1000)])["stats"]["tradeCount"] == 0


# ---------------------------------------------------------------------------
# 止盈 / 止损 / 收盘平仓
# ---------------------------------------------------------------------------
def entry_bars(low=970, buy=1000, prev=1000):
    """昨收 prev，最低 low，第 5 根收 buy（买入价）。默认 昨收1000 / 最低970 / 买入1000：止盈价 1070，止损价 980。"""
    return prev_day_close(prev) + open_five(DAY, "09:01", low, buy)


def test_take_profit_at_low_plus_100_ticks_exact_touch():
    bars = entry_bars() + [b(f"{DAY} 09:06:00", 1000, 1070, 1000, 1060)]          # high 恰好 1070（>= 即止盈）
    t = run(bars)["trades"][0]
    assert (t["reason"], t["exitPrice"], t["profit"]) == ("止盈", 1070.0, (1070 - 1000) * 10 * 1)
    assert t["exitTime"] == f"{DAY} 09:06:00"


def test_take_profit_one_tick_short_does_not_trigger():
    bars = entry_bars() + [b(f"{DAY} 09:06:00", 1000, 1069, 1000, 1060), flat(f"{DAY} 11:30:00", 1040)]
    t = run(bars)["trades"][0]
    assert t["reason"] == "收盘平仓" and t["exitPrice"] == 1040.0


def test_stop_loss_is_20_ticks_below_buy_price_not_below_the_low():
    # 买入 1000，止损价 980（买入价 - 20），而不是最低点 970 - 20 = 950
    bars = entry_bars() + [b(f"{DAY} 09:06:00", 1000, 1000, 980, 985)]            # low 恰好 980（<= 即止损）
    t = run(bars)["trades"][0]
    assert (t["reason"], t["exitPrice"], t["profit"]) == ("止损", 980.0, (980 - 1000) * 10)
    assert t["stopLoss"] == 980.0


def test_stop_loss_one_tick_short_does_not_trigger():
    bars = entry_bars() + [b(f"{DAY} 09:06:00", 1000, 1000, 981, 990), flat(f"{DAY} 11:30:00", 990)]
    assert run(bars)["trades"][0]["reason"] == "收盘平仓"


def test_both_touched_in_the_same_bar_counts_as_stop_loss():
    bars = entry_bars() + [b(f"{DAY} 09:06:00", 1000, 1080, 975, 1000)]           # 同时碰到 1070 和 980
    t = run(bars)["trades"][0]
    assert (t["reason"], t["exitPrice"]) == ("止损", 980.0)


def test_gap_down_through_stop_fills_at_open_and_gap_up_through_take_profit_fills_at_open():
    down = entry_bars() + [b(f"{DAY} 09:06:00", 960, 965, 955, 962)]              # 开盘 960 已越过止损 980
    t = run(down)["trades"][0]
    assert (t["reason"], t["exitPrice"], t["profit"]) == ("止损", 960.0, -400.0)
    up = entry_bars() + [b(f"{DAY} 09:06:00", 1090, 1095, 1088, 1092)]            # 开盘 1090 已越过止盈 1070
    t = run(up)["trades"][0]
    assert (t["reason"], t["exitPrice"], t["profit"]) == ("止盈", 1090.0, 900.0)


def test_take_profit_is_measured_from_the_low_so_it_can_be_closer_than_100_ticks_from_buy():
    """止盈价 = 最低点 + 100 跳；买入价比最低点高 30 跳，所以相对买入价只有 70 跳就止盈（按需求本意从最低点算）。"""
    t = run(entry_bars() + [b(f"{DAY} 09:06:00", 1000, 1070, 1000, 1070)])["trades"][0]
    assert t["exitPrice"] - t["entryPrice"] == 70


def test_closes_at_session_end_bar_close_when_neither_hit():
    bars = entry_bars() + [flat(f"{DAY} 10:00:00", 1010), flat(f"{DAY} 11:29:00", 1020), flat(f"{DAY} 11:30:00", 1030),
                           flat(f"{DAY} 11:31:00", 1090)]                         # 11:31 在收盘之后，不能再参与
    t = run(bars)["trades"][0]
    assert (t["reason"], t["exitPrice"], t["exitTime"]) == ("收盘平仓", 1030.0, f"{DAY} 11:30:00")


def test_forced_close_at_last_bar_when_data_ends_before_the_close_time():
    bars = entry_bars() + [flat(f"{DAY} 10:00:00", 1012)]
    t = run(bars)["trades"][0]
    assert (t["reason"], t["exitPrice"]) == ("强制平仓", 1012.0)


def test_stop_checked_before_close_bar_so_a_stop_on_the_closing_bar_is_a_stop():
    bars = entry_bars() + [b(f"{DAY} 11:30:00", 1000, 1000, 975, 990)]
    assert run(bars)["trades"][0]["reason"] == "止损"


def test_always_one_lot_regardless_of_page_lots():
    r = be.run_backtest(entry_bars() + [flat(f"{DAY} 11:30:00", 1000)], "open_chase_long", "FU2611", lots=7)
    assert r["trades"][0]["lots"] == 1


# ---------------------------------------------------------------------------
# 三个轮次 + 昨收的口径
# ---------------------------------------------------------------------------
def test_afternoon_round_uses_previous_trading_days_close_not_this_mornings_price():
    """13:35 轮的昨收仍是上一个交易日日盘收盘（1000），而不是今天 11:30 的价格（假设 1100）。
    若误用 11:30 的 1100：最低 970 比 1100 低 130 跳 > 50 -> 不做；用对了(1000)：下探 30 跳 -> 买。"""
    morning = [flat(f"{DAY} 09:01:00", 1100), flat(f"{DAY} 11:29:00", 1100), flat(f"{DAY} 11:30:00", 1100)]
    pm = open_five(DAY, "13:31", 970, 1000, hh="13", times=("31", "32", "33", "34", "35"))
    bars = prev_day_close(1000) + morning + pm + [flat(f"{DAY} 15:00:00", 1010)]
    r = run(bars)
    assert [t["entryTime"] for t in r["trades"]] == [f"{DAY} 13:35:00"]
    assert r["trades"][0]["exitPrice"] == 1010.0


def test_night_round_uses_same_days_day_session_close_as_previous_close():
    """21:05 轮属于下一个交易日；昨收 = 当天日盘 15:00 收盘（1000）。"""
    day_bars = [flat(f"{DAY} 14:59:00", 1000), flat(f"{DAY} 15:00:00", 1000), flat(f"{DAY} 15:01:00", 1003, v=3)]
    night = open_five(DAY, "21:01", 970, 1000, hh="21", times=("01", "02", "03", "04", "05"))
    bars = day_bars + night + [flat(f"{DAY} 23:00:00", 1015)]
    r = run(bars)
    assert len(r["trades"]) == 1 and r["trades"][0]["entryTime"] == f"{DAY} 21:05:00"
    assert (r["trades"][0]["reason"], r["trades"][0]["exitPrice"]) == ("收盘平仓", 1015.0)


def test_morning_round_skips_last_nights_session_and_uses_previous_day_session_close():
    """09:05 轮：前一晚的夜盘属于今天这个交易日，不是昨收；昨收是前一个交易日日盘 15:00 的 1000，
    哪怕昨晚夜盘收在 1200。若误用夜盘 1200，最低 970 低 230 跳 -> 不做。"""
    prev_night = [flat("2026-10-19 21:01:00", 1190), flat("2026-10-19 22:59:00", 1200), flat("2026-10-19 23:00:00", 1200)]
    bars = prev_day_close(1000) + prev_night + open_five(DAY, "09:01", 970, 1000) + [flat(f"{DAY} 11:30:00", 1010)]
    assert len(run(bars)["trades"]) == 1


def test_previous_close_ignores_the_1501_tail_bar_and_zero_volume_bars():
    """15:01 收盘集合竞价尾笔（价格 1005，与 15:00 的 1000 差 5 跳）和 0 成交平线都不能当昨收。
    若误取 15:01 的 1005：最低 954 低 51 跳 -> 不做；正确取 15:00 的 1000：低 46 跳 -> 允许。"""
    prev = [flat("2026-10-19 15:00:00", 1000), flat("2026-10-19 15:01:00", 1005, v=2), flat("2026-10-19 15:02:00", 1007, v=0)]
    bars = prev + open_five(DAY, "09:01", 954, 984) + [flat(f"{DAY} 11:30:00", 984)]
    assert len(run(bars)["trades"]) == 1


def test_weekend_previous_close_comes_from_friday_for_monday_morning():
    friday = "2026-10-23"          # 周五
    monday = "2026-10-26"
    fri = [flat(f"{friday} 15:00:00", 1000)]
    fri_night = [flat(f"{friday} 21:01:00", 1100), flat(f"{friday} 23:00:00", 1100)]   # 周五夜盘属于下周一交易日
    bars = fri + fri_night + open_five(monday, "09:01", 970, 1000) + [flat(f"{monday} 11:30:00", 1005)]
    assert len(run(bars)["trades"]) == 1


def test_trading_day_of_bar_friday_night_and_saturday_tail_belong_to_monday():
    # 周五夜盘（周五 21:00~24:00 + 周六 00:00~02:30）整段归下周一，周日 / 周六白天也顺延周一
    for t in ("2026-10-23 21:01:00", "2026-10-23 23:59:00", "2026-10-24 00:00:00", "2026-10-24 02:29:00",
              "2026-10-24 10:00:00", "2026-10-25 21:01:00", "2026-10-26 00:30:00", "2026-10-26 09:01:00"):
        assert be._trading_day_of_bar(t) == "2026-10-26", t
    assert be._trading_day_of_bar("2026-10-23 15:00:00") == "2026-10-23"      # 周五日盘
    assert be._trading_day_of_bar("2026-10-26 21:01:00") == "2026-10-27"      # 周一夜盘归周二


def test_monday_morning_round_ignores_friday_night_and_saturday_tail_for_previous_close():
    """周一 09:05 轮：昨收只能是周五日盘 15:00 的 1000。周五夜盘 + 周六凌晨（夜盘到次日凌晨的品种）都属于周一交易日，
    哪怕收在 1200 也不能当昨收（若误用：最低 970 低 230 跳 > 50 -> 不做）。用 FU（1 跳 = 1 元）手算跳数。"""
    friday, saturday, monday = "2026-10-23", "2026-10-24", "2026-10-26"
    bars = ([flat(f"{friday} 14:59:00", 1000), flat(f"{friday} 15:00:00", 1000)]
            + [flat(f"{friday} 21:01:00", 1190), flat(f"{friday} 23:59:00", 1200)]
            + [flat(f"{saturday} 00:30:00", 1200), flat(f"{saturday} 02:29:00", 1200)]
            + open_five(monday, "09:01", 970, 1000) + [flat(f"{monday} 11:30:00", 1005)])
    assert len(run(bars)["trades"]) == 1


def test_round_ends_before_next_round_starts_and_all_three_rounds_can_trade_in_one_day():
    prev = prev_day_close(1000)
    r1 = open_five(DAY, "09:01", 970, 1000) + [flat(f"{DAY} 11:30:00", 1005)]
    r2 = open_five(DAY, "13:31", 970, 1000, hh="13", times=("31", "32", "33", "34", "35")) + [flat(f"{DAY} 15:00:00", 1006)]
    r3 = open_five(DAY, "21:01", 970, 1000, hh="21", times=("01", "02", "03", "04", "05")) + [flat(f"{DAY} 23:00:00", 1007)]
    r = run(prev + r1 + r2 + r3)
    assert [(t["entryTime"][11:16], t["exitTime"][11:16], t["exitPrice"]) for t in r["trades"]] == [
        ("09:05", "11:30", 1005.0), ("13:35", "15:00", 1006.0), ("21:05", "23:00", 1007.0)]
    assert r["stats"]["tradeCount"] == 3


def test_each_round_is_independent_one_can_skip_while_another_trades():
    prev = prev_day_close(1000)
    r1 = open_five(DAY, "09:01", 1010, 1040) + [flat(f"{DAY} 11:30:00", 1040)]    # 没下探 -> 不做
    r2 = open_five(DAY, "13:31", 970, 1000, hh="13", times=("31", "32", "33", "34", "35")) + [flat(f"{DAY} 15:00:00", 1002)]
    r = run(prev + r1 + r2)
    assert [t["entryTime"][11:16] for t in r["trades"]] == ["13:35"]


def test_stop_out_ends_the_round_no_second_entry_in_the_same_round():
    bars = entry_bars() + [b(f"{DAY} 09:06:00", 1000, 1000, 975, 978), flat(f"{DAY} 09:35:00", 1000),
                           flat(f"{DAY} 11:30:00", 1010)]
    assert len(run(bars)["trades"]) == 1


# ---------------------------------------------------------------------------
# 不同品种的跳（tick）
# ---------------------------------------------------------------------------
def test_ticks_scale_with_each_products_tick_size_au():
    """AU 1 跳 = 0.02：昨收 500.00，最低 499.40（下探 30 跳），第 5 根收 500.00（拉起 30 跳 = 0.6）；
    止盈 = 499.40 + 100×0.02 = 501.40；止损 = 500.00 - 20×0.02 = 499.60；乘数 1000。"""
    bars = prev_day_close(500.0) + open_five(DAY, "09:01", 499.40, 500.0) + [b(f"{DAY} 09:06:00", 500.0, 501.4, 500.0, 501.0)]
    r = run(bars, "AU2612")
    t = r["trades"][0]
    assert (t["entryPrice"], t["takeProfit"], t["stopLoss"]) == (500.0, 501.4, 499.6)
    assert (t["reason"], t["exitPrice"], t["profit"]) == ("止盈", 501.4, round((501.4 - 500.0) * 1000, 2))


def test_float_noise_does_not_break_exact_boundaries_on_a_fractional_tick():
    """AU：下探恰好 50 跳（昨收 500.00、最低 499.00）和拉起恰好 30 跳（499.00 -> 499.60）。
    浮点除法 (500-499)/0.02 可能得到 49.99999 或 50.0000001，边界值不能因此被误判。"""
    bars = prev_day_close(500.0) + open_five(DAY, "09:01", 499.0, 499.6) + [flat(f"{DAY} 11:30:00", 499.6)]
    assert len(run(bars, "AU2612")["trades"]) == 1
    bars = prev_day_close(500.0) + open_five(DAY, "09:01", 498.98, 499.58)           # 下探 51 跳
    assert len(run(bars, "AU2612")["trades"]) == 0


def test_same_prices_different_products_scale_differently():
    """同样的价格在 AG（1 跳 = 1）和 AU（1 跳 = 0.02）上跳数差 50 倍：AG 下探 30 跳可做，AU 下探 1500 跳不可做。"""
    bars = prev_day_close(1000.0) + open_five(DAY, "09:01", 970.0, 1000.0)
    assert len(run(bars, "AG2612")["trades"]) == 1
    assert len(run(bars, "AU2612")["trades"]) == 0


# ---------------------------------------------------------------------------
# 与引擎的衔接
# ---------------------------------------------------------------------------
def test_pnl_equity_and_stats_flow_through_the_engine():
    prev = prev_day_close(1000)
    win = open_five(DAY, "09:01", 970, 1000) + [b(f"{DAY} 09:06:00", 1000, 1070, 1000, 1060)]            # +70 跳 = +700
    day2 = "2026-10-21"
    loss = prev_day_close(1000, DAY) + open_five(day2, "09:01", 970, 1000) + [b(f"{day2} 09:06:00", 1000, 1000, 980, 985)]  # -20 跳 = -200
    r = run(prev + win + loss)
    assert [t["profit"] for t in r["trades"]] == [700.0, -200.0]
    assert r["equity"][-1]["equity"] == be.INITIAL_CAPITAL + 700 - 200
    assert (r["stats"]["tradeCount"], r["stats"]["winCount"], r["stats"]["lossCount"]) == (2, 1, 1)
    assert r["strategy"]["id"] == "open_chase_long" and r["strategy"]["managed"] is True


def test_signal_text_describes_the_setup():
    t = run(entry_bars() + [flat(f"{DAY} 11:30:00", 1000)])["trades"][0]
    assert t["signal"] == "开盘追多·最低970拉起30跳"


def test_bad_prices_are_skipped_without_crashing():
    bars = prev_day_close(1000) + open_five(DAY, "09:01", 970, 1000)
    bars[-1] = b(f"{DAY} 09:05:00", 0, 0, 0, 0)
    assert run(bars)["stats"]["tradeCount"] == 0


# ---------------------------------------------------------------------------
# 变异测试后补的用例：之前这几条规则被改坏了测试也不会失败
# ---------------------------------------------------------------------------
def test_exact_boundaries_hold_for_every_price_on_a_fractional_tick():
    """AU 每 1 跳 0.02。恰好 30 跳的拉起、恰好 50 跳的下探，在浮点除法下 (a-b)/0.02 会得到 29.999999999998 / 30.000000000001
    之类的值：扫一遍一大段价格，每一组恰好踩线的都必须按「>= 30 / <= 50」被接受，多 1 跳 / 差 1 跳都必须被拒绝。"""
    tick = 0.02
    for lo_i in range(49000, 49100):                     # 最低价 490.00 ~ 490.99
        lo = round(lo_i / 100, 2)
        prev_exact50 = round(lo + 50 * tick, 2)          # 昨收：恰好比最低点高 50 跳
        buy_exact30 = round(lo + 30 * tick, 2)           # 买入价：恰好比最低点高 30 跳
        ok = prev_day_close(prev_exact50) + open_five(DAY, "09:01", lo, buy_exact30) + [flat(f"{DAY} 11:30:00", buy_exact30)]
        assert len(run(ok, "AU2612")["trades"]) == 1, (lo, prev_exact50, buy_exact30)
        too_deep = prev_day_close(round(lo + 51 * tick, 2)) + open_five(DAY, "09:01", lo, buy_exact30)
        assert len(run(too_deep, "AU2612")["trades"]) == 0, ("51 ticks should be rejected", lo)
        too_weak = prev_day_close(prev_exact50) + open_five(DAY, "09:01", lo, round(lo + 29 * tick, 2))
        assert len(run(too_weak, "AU2612")["trades"]) == 0, ("29 ticks should be rejected", lo)


def test_take_profit_and_stop_boundaries_hold_on_a_fractional_tick():
    """AU 的止盈（最低点 + 100 跳）和止损（买入价 - 20 跳）恰好触及，也要在浮点下被判定为触及。"""
    tick = 0.02
    for lo_i in range(49000, 49060, 3):
        lo = round(lo_i / 100, 2)
        prev, buy = round(lo + 30 * tick, 2), round(lo + 30 * tick, 2)
        tp = round(lo + 100 * tick, 2)
        sl = round(buy - 20 * tick, 2)
        base = prev_day_close(prev) + open_five(DAY, "09:01", lo, buy)
        hit_tp = run(base + [b(f"{DAY} 09:06:00", buy, tp, buy, buy)], "AU2612")["trades"][0]
        assert hit_tp["reason"] == "止盈", (lo, tp)
        hit_sl = run(base + [b(f"{DAY} 09:06:00", buy, buy, sl, buy)], "AU2612")["trades"][0]
        assert hit_sl["reason"] == "止损", (lo, sl)


def test_zero_volume_bars_are_skipped_when_looking_for_the_previous_close():
    """日盘最后一根有成交的线收 1000；它之后还有一根 0 成交的线（价格 1010）。昨收必须是 1000：
    最低 955 比 1000 低 45 跳（<= 50）可做；若误取 0 成交线的 1010，则下探 55 跳 > 50 -> 不做。"""
    prev = [flat("2026-10-19 14:58:00", 1000), flat("2026-10-19 14:59:00", 1010, v=0)]
    bars = prev + open_five(DAY, "09:01", 955, 985) + [flat(f"{DAY} 11:30:00", 985)]
    assert len(run(bars)["trades"]) == 1


def test_yesterdays_same_clock_bar_is_not_taken_as_todays_first_bar():
    """第 5 根（今天 09:05）往前 4 根以内有一根「昨天 09:01」：hh:mm 对得上但日期不同，不能当本轮第一根。
    今天的 09:01 缺失，本轮必须因找不到第一根而跳过；否则会把昨天 09:01 的低价 970 算进最低点而误买入。
    序列按时间排列，昨天 09:01 恰好落在 09:05 往前 4 根的窗口里。"""
    bars = [
        flat("2026-10-19 09:01:00", 970),
        flat(f"{DAY} 09:02:00", 985), flat(f"{DAY} 09:03:00", 985), flat(f"{DAY} 09:04:00", 985),
        flat(f"{DAY} 09:05:00", 1000),
    ]
    with_prev_close = [flat("2026-10-18 14:59:00", 1000)] + bars        # 有昨收，只缺今天的第一根
    assert run(with_prev_close)["stats"]["tradeCount"] == 0

def test_position_still_open_at_the_next_rounds_time_blocks_that_round_no_double_holding():
    """每轮仅一轮、不同时持两笔：09:05 买入后 11:30 收盘那根 K 线缺失、价格一直在安全区间，持仓拿过了 13:35。
    13:35 本身满足开仓条件（昨收 1000、最低 985、收 1015），但上一笔还没平仓，这一轮必须跳过；
    只有上一笔出场之后才找下一轮（出场点 15:00 之后再没有轮次）。
    （做过变异测试：把「出场后才找下一轮」改成「每次前进一根」，这条之前没人发现。）"""
    bars = prev_day_close(1000) + open_five(DAY, "09:01", 970, 1000) + [flat(f"{DAY} 10:00:00", 1005)]
    bars += open_five(DAY, "13:31", 985, 1015, hh="13", times=("31", "32", "33", "34", "35"))
    bars += [flat(f"{DAY} 14:00:00", 1005), flat(f"{DAY} 15:00:00", 1010)]
    r = run(bars)
    assert [(t["entryTime"][11:16], t["exitTime"][11:16], t["reason"]) for t in r["trades"]] == [("09:05", "15:00", "强制平仓")]