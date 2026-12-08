"""合约代码规范化：郑商所 3 位年月合约（MA701）-> 4 位（MA2701），和龙虎榜库的写法一致。

运行：python -m pytest tests/test_symbol_migration.py -q
覆盖：规则函数、导入时（parse / peek_meta）规范化、对已有行情库的一次性迁移（npz / 台账 / 自选 / 最近使用 / 旧龙虎榜）。
"""
import os
import sys

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
from backend.core import depth_market as dm  # noqa: E402
from backend.core import lhb_store, recent_store, settings_store  # noqa: E402
from backend.services import symbol_migration as sm  # noqa: E402
from backend.services import tick_cache, tick_store  # noqa: E402

HEADER = "symbol,name,time,current,volume"


def csv_bytes(symbol, day="20261104", extra=()):
    rows = [f"{symbol},甲醇,{day}090000000,3000,10", f"{symbol},甲醇,{day}090001000,3001,15", *extra]
    return ("\n".join([HEADER] + rows)).encode("utf-8")


@pytest.fixture()
def base(tmp_path, monkeypatch):
    d = tmp_path / "depth_files"
    d.mkdir()
    monkeypatch.setenv("DEPTH_FILES_DIR", str(d))
    tick_store.reset_state()
    tick_cache.clear()
    yield str(d)
    tick_store.reset_state()
    tick_cache.clear()


def put(base, symbol, day="20261104", name=None):
    """用旧规则写一个单元：直接构造 TickData 并把 symbol 改回原样（模拟规范化之前导入的数据）。"""
    td = dm.parse(csv_bytes("X0000", day), "x.csv")
    td.symbol = symbol
    name = name or f"{symbol}_{day}"
    tick_store.import_unit(base, name, td, "test.csv")
    return name


# ---------------------------------------------------------------------------
# 规则函数
# ---------------------------------------------------------------------------
@pytest.mark.parametrize("symbol,day,expect", [
    ("MA701", "2026-09-17", "MA2701"),
    ("ma701", "2026-09-17", "ma2701"),          # 保持大小写
    ("MA607", "2026-06-01", "MA2607"),
    ("AP610", "2026-10-08", "AP2610"),
    ("MA004", "2020-03-18", "MA2004"),
    ("MA001", "2020-12-31", "MA3001"),          # 2020-01 已到期，只能是下一个十年
    ("MA2701", "2026-09-17", "MA2701"),         # 已是 4 位
    ("MA799", "2026-09-17", "MA799"),           # 月份非法，不猜
    ("MA700", "2026-09-17", "MA700"),
])
def test_czce_full_symbol_rule(symbol, day, expect):
    assert dm.czce_full_symbol(symbol, day) == expect


def test_non_czce_products_are_untouched():
    for s in ("fu2701", "FU701", "ag2610", "A2607", "A2607.XDCE", "au2611"):
        assert dm.czce_full_symbol(s, "2026-09-17") == s


def test_bad_day_returns_unchanged():
    assert dm.czce_full_symbol("MA701", "") == "MA701"
    assert dm.czce_full_symbol("MA701", "bad") == "MA701"


def test_same_rule_as_lhb_seat_import():
    from backend.services import lhb_seat_service
    for s, day in (("MA701", "2026-09-17"), ("MA004", "2020-03-18"), ("MA001", "2020-12-31"), ("AP610", "2026-10-08")):
        assert dm.czce_full_symbol(s, day, "CZCE") == lhb_seat_service._full_contract(s, "CZCE", day)


# ---------------------------------------------------------------------------
# 导入时规范化
# ---------------------------------------------------------------------------
def test_parse_and_peek_meta_normalize_czce_symbol():
    content = csv_bytes("MA701", "20260917")
    assert dm.parse(content, "a.csv").symbol == "MA2701"
    meta = dm.peek_meta(content, "a.csv")
    assert meta["symbol"] == "MA2701"
    assert dm.canonical_name(content, "a.csv", ".csv", meta) == "MA2701_20260917.csv"


def test_parse_keeps_other_exchanges_symbol():
    assert dm.parse(csv_bytes("fu2701", "20260917"), "a.csv").symbol == "fu2701"
    assert dm.peek_meta(csv_bytes("fu2701", "20260917"), "a.csv")["symbol"] == "fu2701"


def test_night_session_uses_trading_day_for_year():
    # 周五夜盘（21:00）归属下周一；交易日取最早的那天，月份比较仍然成立
    content = csv_bytes("MA701", "20260918")
    assert dm.parse(content, "a.csv").symbol == "MA2701"


# ---------------------------------------------------------------------------
# 迁移已有行情库
# ---------------------------------------------------------------------------
def test_migrate_renames_npz_meta_ledger_and_files(base):
    put(base, "MA701", "20261104")
    put(base, "MA607", "20260602")
    put(base, "fu2701", "20261104")
    res = sm.migrate_tick_store(base)
    assert res["renamed"] == 2 and res["symbols"] == {"MA701": "MA2701", "MA607": "MA2607"}
    assert res["conflicts"] == [] and res["failed"] == []

    assert sorted(tick_store.entries(base)) == ["MA2607_20260602", "MA2701_20261104", "fu2701_20261104"]
    assert not os.path.exists(os.path.join(base, "store", "MA701_20261104.npz"))
    ent = tick_store.get_entry(base, "MA2701_20261104")
    assert ent["symbol"] == "MA2701"
    assert tick_store.read_unit(base, "MA2701_20261104").symbol == "MA2701"   # npz 里的 _meta 也改了
    assert tick_store.covered_days(base, "MA2701") and not tick_store.covered_days(base, "MA701")
    assert tick_store.get_entry(base, "fu2701_20261104")["symbol"] == "fu2701"


def test_ledger_rebuild_keeps_new_symbol(base):
    put(base, "MA701", "20261104")
    sm.migrate_tick_store(base)
    os.remove(tick_store.ledger_path(base))          # 台账丢了：从 npz 重建，不能又变回 3 位
    tick_store.reset_state()
    assert [e["symbol"] for e in tick_store.entries(base).values()] == ["MA2701"]


def test_migrate_is_idempotent(base):
    put(base, "MA701", "20261104")
    first = sm.migrate_tick_store(base)
    second = sm.migrate_tick_store(base)
    assert first["renamed"] == 1 and second["renamed"] == 0 and second["symbols"] == {}


def test_multi_day_unit_name_is_renamed(base):
    put(base, "MA701", "20261104", name="MA701_20261104-20261105")
    res = sm.migrate_tick_store(base)
    assert res["renamed"] == 1
    assert "MA2701_20261104-20261105" in tick_store.entries(base)


def test_conflict_keeps_old_file_and_reports(base):
    put(base, "MA701", "20261104")
    put(base, "MA2701", "20261104")                  # 新旧写法同时存在
    res = sm.migrate_tick_store(base)
    assert res["renamed"] == 0
    assert res["conflicts"] == [{"from": "MA701_20261104", "to": "MA2701_20261104"}]
    assert os.path.exists(os.path.join(base, "store", "MA701_20261104.npz"))   # 旧数据不丢


def test_failed_rewrite_keeps_source(base, monkeypatch):
    put(base, "MA701", "20261104")

    def boom(*a, **k):
        raise OSError("disk full")
    monkeypatch.setattr(sm, "_rewrite_npz", boom)
    res = sm.migrate_tick_store(base)
    assert res["renamed"] == 0 and len(res["failed"]) == 1
    assert os.path.exists(os.path.join(base, "store", "MA701_20261104.npz"))


def test_migration_clears_parse_cache(base):
    put(base, "MA701", "20261104")
    tick_cache.put_bars("MA701", "1", ("sig",), [{"x": 1}])
    sm.migrate_tick_store(base)
    assert tick_cache.get_bars("MA701", "1", ("sig",)) is None


# ---------------------------------------------------------------------------
# 关联数据
# ---------------------------------------------------------------------------
def test_run_updates_watchlist_recent_and_legacy_lhb(base):
    put(base, "MA701", "20261104")
    settings_store.set(settings_store.KEY_DEPTH_WATCHLIST, ["fu2701", "MA701", "ma701", "au2611"])
    recent_store.touch(recent_store.KIND_BACKTEST_SYMBOL, "bu2701")
    recent_store.touch(recent_store.KIND_BACKTEST_SYMBOL, "MA701")
    row = {"member": "东方财富", "long_position": 100, "short_position": 50, "long_change": 1, "short_change": 2}
    lhb_store.save_day("ma701", "2026-11-04", [row], "CZCE")

    res = sm.run(base)
    assert res["renamed"] == 1 and res["watchlist"] == 2 and res["recent"] == 1 and res["legacyLhb"] >= 1

    assert settings_store.get(settings_store.KEY_DEPTH_WATCHLIST) == ["fu2701", "MA2701", "ma2701", "au2611"]
    assert recent_store.recent(recent_store.KIND_BACKTEST_SYMBOL) == ["MA2701", "bu2701"]    # 最近使用顺序不变
    assert lhb_store.query("ma2701") and not lhb_store.query("ma701")
    assert lhb_store.fetched_days("ma2701") and not lhb_store.fetched_days("ma701")


def test_watchlist_dedup_when_both_forms_present(base):
    put(base, "MA701", "20261104")
    settings_store.set(settings_store.KEY_DEPTH_WATCHLIST, ["MA2701", "MA701"])
    sm.run(base)
    assert settings_store.get(settings_store.KEY_DEPTH_WATCHLIST) == ["MA2701"]


def test_run_without_changes_touches_nothing(base):
    put(base, "fu2701", "20261104")
    settings_store.set(settings_store.KEY_DEPTH_WATCHLIST, ["fu2701"])
    res = sm.run(base)
    assert res["renamed"] == 0 and res["watchlist"] == 0 and res["recent"] == 0 and res["legacyLhb"] == 0
