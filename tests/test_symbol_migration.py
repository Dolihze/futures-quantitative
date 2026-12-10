"""合约代码规范化：全大写（fu2701 -> FU2701）+ 郑商所 3 位年月合约（MA701）-> 4 位（MA2701），和龙虎榜库的写法一致。

运行：python -m pytest tests/test_symbol_migration.py -q
覆盖：规则函数、导入时（parse / peek_meta）规范化、对已有行情库的一次性迁移（npz / 台账 / 自选 / 最近使用 / 旧龙虎榜）。
"""
import os
import sys

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
from backend.core import depth_market as dm  # noqa: E402
from backend.core import recent_store, settings_store  # noqa: E402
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


@pytest.mark.parametrize("symbol,day,expect", [
    ("fu2701", "2026-09-17", "FU2701"),
    ("AP2701", "2026-09-17", "AP2701"),
    ("  au2611 ", "2026-09-17", "AU2611"),
    ("ma701", "2026-09-17", "MA2701"),           # 全大写 + 郑商所补 4 位
    ("a2607.xdce", "2026-09-17", "A2607.XDCE"),
    ("", "2026-09-17", ""),
    (None, "2026-09-17", ""),
])
def test_normalize_symbol_uppercases(symbol, day, expect):
    assert dm.normalize_symbol(symbol, day) == expect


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


def test_parse_uppercases_symbol():
    assert dm.parse(csv_bytes("fu2701", "20260917"), "a.csv").symbol == "FU2701"
    assert dm.peek_meta(csv_bytes("fu2701", "20260917"), "a.csv")["symbol"] == "FU2701"
    assert dm.parse(csv_bytes("AP2701", "20260917"), "a.csv").symbol == "AP2701"
    content = csv_bytes("fu2701", "20260917")
    assert dm.canonical_name(content, "a.csv") == "FU2701_20260917.csv"


def test_parse_uppercases_symbol_taken_from_filename():
    """CSV 里没有合约列时，合约代码取自文件名，同样要大写。"""
    content = "time,current,volume\n20260917090000000,3000,10\n20260917090001000,3001,15".encode("utf-8")
    assert dm.parse(content, "fu2701.csv").symbol == "FU2701"
    assert dm.peek_meta(content, "fu2701.csv")["symbol"] == "FU2701"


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
    put(base, "AP2701", "20261104")                  # 已是规范写法，不动
    res = sm.migrate_tick_store(base)
    assert res["renamed"] == 3 and res["symbols"] == {"MA701": "MA2701", "MA607": "MA2607", "fu2701": "FU2701"}
    assert res["conflicts"] == [] and res["failed"] == []

    assert sorted(tick_store.entries(base)) == ["AP2701_20261104", "FU2701_20261104", "MA2607_20260602", "MA2701_20261104"]
    assert sorted(n[:-4] for n in os.listdir(os.path.join(base, "store")) if n.endswith(".npz")) == \
        ["AP2701_20261104", "FU2701_20261104", "MA2607_20260602", "MA2701_20261104"]   # 磁盘上的文件名也是大写
    ent = tick_store.get_entry(base, "MA2701_20261104")
    assert ent["symbol"] == "MA2701"
    assert tick_store.read_unit(base, "MA2701_20261104").symbol == "MA2701"   # npz 里的 _meta 也改了
    assert tick_store.covered_days(base, "MA2701") and not tick_store.covered_days(base, "MA701")
    assert tick_store.get_entry(base, "FU2701_20261104")["symbol"] == "FU2701"
    assert tick_store.read_unit(base, "FU2701_20261104").symbol == "FU2701"
    assert [e["symbol"] for e in tick_store.entries(base).values() if e["symbol"].lower() == "fu2701"] == ["FU2701"]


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
def test_run_updates_watchlist_and_recent(base):
    put(base, "MA701", "20261104")
    settings_store.set(settings_store.KEY_DEPTH_WATCHLIST, ["fu2701", "MA701", "ma701", "au2611"])
    recent_store.touch(recent_store.KIND_BACKTEST_SYMBOL, "bu2701")
    recent_store.touch(recent_store.KIND_BACKTEST_SYMBOL, "MA701")

    res = sm.run(base)
    assert res["renamed"] == 1 and res["watchlist"] == 4 and res["recent"] == 2

    # 全部大写；MA701 / ma701 都指向 MA2701，合并成一个
    assert settings_store.get(settings_store.KEY_DEPTH_WATCHLIST) == ["FU2701", "MA2701", "AU2611"]
    assert recent_store.recent(recent_store.KIND_BACKTEST_SYMBOL) == ["MA2701", "BU2701"]    # 最近使用顺序不变


def test_watchlist_dedup_when_both_forms_present(base):
    put(base, "MA701", "20261104")
    settings_store.set(settings_store.KEY_DEPTH_WATCHLIST, ["MA2701", "MA701"])
    sm.run(base)
    assert settings_store.get(settings_store.KEY_DEPTH_WATCHLIST) == ["MA2701"]


def test_run_without_changes_touches_nothing(base):
    put(base, "FU2701", "20261104")
    settings_store.set(settings_store.KEY_DEPTH_WATCHLIST, ["FU2701"])
    res = sm.run(base)
    assert res["renamed"] == 0 and res["watchlist"] == 0 and res["recent"] == 0


def test_watchlist_uppercased_even_when_store_already_uppercase(base):
    """行情库早就是大写、只有自选里还留着小写（比如只做过一半迁移）：也要改过来。"""
    put(base, "FU2701", "20261104")
    settings_store.set(settings_store.KEY_DEPTH_WATCHLIST, ["fu2701", "ag2607"])
    recent_store.touch(recent_store.KIND_BACKTEST_SYMBOL, "au2611")
    res = sm.run(base)
    assert res["renamed"] == 0 and res["watchlist"] == 2 and res["recent"] == 1
    assert settings_store.get(settings_store.KEY_DEPTH_WATCHLIST) == ["FU2701", "AG2607"]
    assert recent_store.recent(recent_store.KIND_BACKTEST_SYMBOL) == ["AU2611"]


def test_watchlist_dedups_case_variants_without_store_changes(base):
    settings_store.set(settings_store.KEY_DEPTH_WATCHLIST, ["fu2701", "FU2701", "Fu2701"])
    sm.run(base)
    assert settings_store.get(settings_store.KEY_DEPTH_WATCHLIST) == ["FU2701"]


# ---------------------------------------------------------------------------
# 只有大小写不同的改名（大小写不敏感的文件系统上新旧是同一个文件）
# ---------------------------------------------------------------------------
def test_case_only_rename_keeps_data_and_is_idempotent(base):
    name = put(base, "fu2701", "20261104")
    td = tick_store.read_unit(base, name)
    sm.migrate_tick_store(base)
    new = tick_store.read_unit(base, "FU2701_20261104")
    assert new.symbol == "FU2701" and new.count == td.count          # 数据一条没丢
    assert list(new.ts) == list(td.ts)
    files = [n for n in os.listdir(os.path.join(base, "store"))]
    assert files == ["FU2701_20261104.npz"], files                    # 没有残留的 .writing / 旧文件
    again = sm.migrate_tick_store(base)
    assert again["renamed"] == 0 and again["symbols"] == {}


def test_case_only_rename_failure_keeps_original(base, monkeypatch):
    put(base, "fu2701", "20261104")

    def boom(*a, **k):
        raise OSError("disk full")
    monkeypatch.setattr(sm, "_write_with_symbol", boom)
    res = sm.migrate_tick_store(base)
    assert res["renamed"] == 0 and len(res["failed"]) == 1
    assert os.listdir(os.path.join(base, "store")) == ["fu2701_20261104.npz"]
    assert tick_store.read_unit(base, "fu2701_20261104").symbol == "fu2701"   # 原文件完好


def test_case_only_multi_day_unit_renamed(base):
    put(base, "fu2701", "20261104", name="fu2701_20261104-20261105")
    assert sm.migrate_tick_store(base)["renamed"] == 1
    assert "FU2701_20261104-20261105" in tick_store.entries(base)


def test_ledger_rebuild_keeps_uppercase(base):
    put(base, "fu2701", "20261104")
    sm.migrate_tick_store(base)
    os.remove(tick_store.ledger_path(base))
    tick_store.reset_state()
    assert [e["symbol"] for e in tick_store.entries(base).values()] == ["FU2701"]
