"""龙虎榜·平安期货反向 / 龙虎榜·徽商期货反向（backtest_engine.strategy_lhb_pingan / strategy_lhb_huishang）：
python -m pytest tests/test_lhb_member_reverse_strategy.py -q

规则与「龙虎榜·东方财富反向」完全一致，只是席位不同：
  信号日 D 该席位净持仓减少 -> 做多；增加 -> 做空；
  有夜盘品种 D 日夜盘开盘买、D+1 日午盘收盘卖；无夜盘品种 D+1 日早盘开盘买、午盘收盘卖；
  多单榜或空单榜任一侧不在前 20 名 -> 不开仓。
"""
import os
import sys

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
from backend.core import backtest_engine as be  # noqa: E402
from backend.core import lhb_seat_store  # noqa: E402

SYMBOL = "FU2611"        # 有夜盘
NO_NIGHT = "JD2701"      # 仅日盘

CASES = [("lhb_pingan", "平安期货", "龙虎榜·平安期货反向"),
         ("lhb_huishang", "徽商期货", "龙虎榜·徽商期货反向")]
ids = [c[0] for c in CASES]


def seat_row(day, seat, contract="FU2611", long_position=100, long_change=None,
             short_position=100, short_change=None):
    return {"trade_date": day, "exchange": "SHFE", "product": "FU", "contract": contract, "seat": seat,
            "is_total": 0, "granularity": "合约级",
            "long_position": long_position, "long_change": long_change,
            "short_position": short_position, "short_change": short_change,
            "net_position": (long_position or 0) - (short_position or 0)}


def save_rows(*rows):
    lhb_seat_store.import_rows("test.csv", list(rows))


def b(time, o, h, l, c, v=1):
    return {"time": time, "open": o, "high": h, "low": l, "close": c, "volume": v}


def day_bars(day, open_price, close_price):
    return [
        b(f"{day} 09:01:00", open_price, max(open_price, close_price) + 5, min(open_price, close_price) - 5, open_price),
        b(f"{day} 11:30:00", open_price, open_price, open_price, open_price),
        b(f"{day} 15:00:00", close_price, close_price, close_price, close_price),
    ]


def night_bars(day, open_price):
    return [b(f"{day} 21:01:00", open_price, open_price + 2, open_price - 2, open_price),
            b(f"{day} 23:00:00", open_price, open_price, open_price, open_price)]


def session(day, day_open, day_close, night_open=None):
    return day_bars(day, day_open, day_close) + (night_bars(day, night_open) if night_open is not None else [])


NIGHT_BARS = session("2026-10-19", 1000, 1000, night_open=1005) + day_bars("2026-10-20", 1010, 1030)
DAY_BARS = day_bars("2026-10-19", 1000, 1000) + day_bars("2026-10-20", 1010, 1030)


def lhb(day, seat, long_change=None, short_change=None, contract="FU2611"):
    save_rows(seat_row(day, seat, contract=contract, long_change=long_change, short_change=short_change))


def run(sid, bars, symbol=SYMBOL):
    return be.run_backtest(bars, sid, symbol, lots=5)


@pytest.mark.parametrize("sid,member,name", CASES, ids=ids)
def test_registered_as_managed_one_minute_lhb_strategy(sid, member, name):
    s = be.STRATEGIES[sid]
    assert s.managed and s.period == "1" and s.category == "龙虎榜" and s.name == name
    text = s.description + " ".join(map(str, (s.params or {}).values()))
    for key in (member, "净持仓", "夜盘", "开盘", "午盘", "收盘"):
        assert key in text, key
    assert "东方财富" not in text                                   # 描述里不能残留别家席位
    assert sid in [x["id"] for x in be.list_strategies()]


@pytest.mark.parametrize("sid,member,name", CASES, ids=ids)
def test_decrease_goes_long_at_same_day_night_open_exits_next_day_close(sid, member, name):
    lhb("2026-10-19", member, long_change=-30, short_change=20)    # -50 -> 做多
    r = run(sid, NIGHT_BARS)
    assert r["stats"]["tradeCount"] == 1
    t = r["trades"][0]
    assert (t["side"], t["entryPrice"], t["exitPrice"], t["lots"]) == ("long", 1005.0, 1030.0, 1)
    assert t["entryTime"] == "2026-10-19 21:01:00" and t["exitTime"] == "2026-10-20 15:00:00"
    assert t["reason"] == "收盘平仓" and member in t["signal"]
    assert t["profit"] == (1030 - 1005) * 10


@pytest.mark.parametrize("sid,member,name", CASES, ids=ids)
def test_increase_goes_short(sid, member, name):
    lhb("2026-10-19", member, long_change=40, short_change=-10)    # +50 -> 做空
    t = run(sid, NIGHT_BARS)["trades"][0]
    assert (t["side"], t["entryPrice"], t["exitPrice"]) == ("short", 1005.0, 1030.0)
    assert t["profit"] == (1005 - 1030) * 10


@pytest.mark.parametrize("sid,member,name", CASES, ids=ids)
def test_no_night_product_enters_next_day_morning_open(sid, member, name):
    lhb("2026-10-19", member, long_change=-30, short_change=20, contract="JD2701")
    t = run(sid, DAY_BARS, symbol=NO_NIGHT)["trades"][0]
    assert (t["side"], t["entryTime"], t["entryPrice"], t["exitTime"], t["exitPrice"]) == (
        "long", "2026-10-20 09:01:00", 1010.0, "2026-10-20 15:00:00", 1030.0)


@pytest.mark.parametrize("sid,member,name", CASES, ids=ids)
def test_night_product_without_night_bars_does_not_trade(sid, member, name):
    lhb("2026-10-19", member, long_change=-30, short_change=20)
    assert run(sid, DAY_BARS)["stats"]["tradeCount"] == 0


@pytest.mark.parametrize("sid,member,name", CASES, ids=ids)
def test_zero_change_missing_data_no_trade(sid, member, name):
    assert run(sid, NIGHT_BARS)["stats"]["tradeCount"] == 0        # 没有龙虎榜数据
    lhb("2026-10-19", member, long_change=10, short_change=10)     # 变化 0
    assert run(sid, NIGHT_BARS)["stats"]["tradeCount"] == 0


@pytest.mark.parametrize("sid,member,name", CASES, ids=ids)
def test_missing_one_side_means_no_trade(sid, member, name):
    row = seat_row("2026-10-19", member, long_position=None, long_change=None, short_change=50)
    save_rows(row)                                                 # 只在空单榜
    assert run(sid, NIGHT_BARS)["stats"]["tradeCount"] == 0
    lhb("2026-10-19", member, long_change=-30, short_change=20)    # 两侧都在榜
    assert run(sid, NIGHT_BARS)["stats"]["tradeCount"] == 1


def test_each_strategy_only_reads_its_own_member():
    # 只有徽商有信号：平安策略不交易，徽商策略交易；反之亦然；东方财富 / 代客席位也不串
    lhb("2026-10-19", "徽商期货", long_change=-50, short_change=0)
    lhb("2026-10-19", "东方财富", long_change=50, short_change=0)
    lhb("2026-10-19", "平安期货（代客）", long_change=50, short_change=0)
    assert run("lhb_pingan", NIGHT_BARS)["stats"]["tradeCount"] == 0
    r = run("lhb_huishang", NIGHT_BARS)
    assert [t["side"] for t in r["trades"]] == ["long"]
    lhb("2026-10-19", "平安期货", long_change=50, short_change=0)
    assert [t["side"] for t in run("lhb_pingan", NIGHT_BARS)["trades"]] == ["short"]
    assert [t["side"] for t in run("lhb_huishang", NIGHT_BARS)["trades"]] == ["long"]
    assert [t["side"] for t in run("lhb_eastmoney", NIGHT_BARS)["trades"]] == ["short"]


@pytest.mark.parametrize("sid,member,name", CASES, ids=ids)
def test_same_result_as_eastmoney_reverse_for_same_data(sid, member, name):
    lhb("2026-10-19", member, long_change=-30, short_change=20)
    lhb("2026-10-19", "东方财富", long_change=-30, short_change=20)
    a, e = run(sid, NIGHT_BARS), run("lhb_eastmoney", NIGHT_BARS)
    strip = lambda r: [(t["side"], t["entryTime"], t["entryPrice"], t["exitTime"], t["exitPrice"], t["profit"])
                       for t in r["trades"]]
    assert strip(a) == strip(e) and len(strip(a)) == 1
