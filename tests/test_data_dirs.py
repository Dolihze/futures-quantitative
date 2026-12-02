"""数据目录位置与自动搬迁（backend/core/data_dirs.py）。

这里的每个测试都只在 tmp_path 里操作：BASE_DIR（旧位置）和 LOCALAPPDATA（新位置）都被指到临时目录，
绝不碰真实数据。重点是「数据安全」：不覆盖、不半成品、失败能回退、重复启动幂等。
"""
import os

import pytest

from backend import config
from backend.core import data_dirs


@pytest.fixture(autouse=True)
def _dirs(tmp_path, monkeypatch):
    base = tmp_path / "exe_dir"          # 旧位置：后端 exe 所在目录
    local = tmp_path / "localappdata"    # 新位置的根
    base.mkdir()
    local.mkdir()
    monkeypatch.setattr(config, "BASE_DIR", str(base))
    monkeypatch.setenv("LOCALAPPDATA", str(local))
    for name in ("DEPTH_FILES_DIR", "REVIEW_FILES_DIR", "TRADING_CALENDAR_FILE"):
        monkeypatch.delenv(name, raising=False)
    data_dirs.reset()
    yield
    data_dirs.reset()


def make_tree(root, files):
    """files: {相对路径: 内容(bytes)}"""
    for rel, content in files.items():
        p = os.path.join(root, rel)
        os.makedirs(os.path.dirname(p), exist_ok=True)
        with open(p, "wb") as f:
            f.write(content)


def read_tree(root):
    """目录内容 -> {相对路径: 字节}。键统一用 /，Windows 和其它系统写法一致。"""
    out = {}
    for cur, _d, files in os.walk(root):
        for f in files:
            full = os.path.join(cur, f)
            with open(full, "rb") as fh:
                out[os.path.relpath(full, root).replace(os.sep, "/")] = fh.read()
    return out


DEPTH = {"store/fu2611_20261102.npz": b"A" * 1000, "store/rb2610_20261008.npz": b"B" * 2000,
         ".ledger.json": b'{"version": 1, "units": {}}'}


# ---------------------------------------------------------------------------
# 路径解析
# ---------------------------------------------------------------------------
def test_default_locations_are_under_localappdata():
    root = os.path.join(os.environ["LOCALAPPDATA"], "futures-quantitative")
    assert data_dirs.depth_dir() == os.path.join(root, "depth_files")
    assert data_dirs.review_dir() == os.path.join(root, "review_files")
    assert data_dirs.calendar_file() == os.path.join(root, ".trading_calendar.json")


def test_environment_variables_override_everything(monkeypatch, tmp_path):
    monkeypatch.setenv("DEPTH_FILES_DIR", str(tmp_path / "d"))
    monkeypatch.setenv("REVIEW_FILES_DIR", str(tmp_path / "r"))
    monkeypatch.setenv("TRADING_CALENDAR_FILE", str(tmp_path / "c.json"))
    assert data_dirs.depth_dir() == str(tmp_path / "d")
    assert data_dirs.review_dir() == str(tmp_path / "r")
    assert data_dirs.calendar_file() == str(tmp_path / "c.json")


def test_old_locations_are_next_to_the_backend_exe():
    assert data_dirs.old_depth_dir() == os.path.join(config.BASE_DIR, "depth_files")
    assert data_dirs.old_review_dir() == os.path.join(config.BASE_DIR, "review_files")
    assert data_dirs.old_calendar_file() == os.path.join(config.BASE_DIR, ".trading_calendar.json")


# ---------------------------------------------------------------------------
# migrate_dir：成功路径
# ---------------------------------------------------------------------------
def test_data_is_moved_intact_and_old_dir_is_renamed_not_deleted():
    make_tree(data_dirs.old_depth_dir(), DEPTH)
    status, msg = data_dirs.migrate_dir(data_dirs.old_depth_dir(), data_dirs.new_depth_dir())
    assert status == "migrated", msg
    assert read_tree(data_dirs.new_depth_dir()) == DEPTH                       # 新位置内容完全一致
    assert not os.path.exists(data_dirs.old_depth_dir())
    backup = data_dirs.old_depth_dir() + ".migrated"
    assert read_tree(backup) == DEPTH                                          # 旧数据完整保留作备份
    assert not os.path.exists(data_dirs.new_depth_dir() + ".migrating")        # 没有残留临时目录


def test_meta_index_and_tmp_files_are_not_carried_over():
    make_tree(data_dirs.old_depth_dir(), {**DEPTH, ".meta_index.json": b"{}", "store/half.npz.tmp": b"x"})
    status, _ = data_dirs.migrate_dir(data_dirs.old_depth_dir(), data_dirs.new_depth_dir())
    assert status == "migrated"
    assert ".meta_index.json" not in read_tree(data_dirs.new_depth_dir())
    assert "store/half.npz.tmp" not in read_tree(data_dirs.new_depth_dir())
    assert ".meta_index.json" in read_tree(data_dirs.old_depth_dir() + ".migrated")   # 但旧备份里原样还在


def test_empty_existing_new_dir_is_accepted_as_target():
    make_tree(data_dirs.old_depth_dir(), DEPTH)
    os.makedirs(data_dirs.new_depth_dir())
    assert data_dirs.migrate_dir(data_dirs.old_depth_dir(), data_dirs.new_depth_dir())[0] == "migrated"
    assert read_tree(data_dirs.new_depth_dir()) == DEPTH


def test_stale_migrating_leftover_from_an_interrupted_run_is_redone():
    make_tree(data_dirs.old_depth_dir(), DEPTH)
    make_tree(data_dirs.new_depth_dir() + ".migrating", {"junk.bin": b"half-copied"})
    assert data_dirs.migrate_dir(data_dirs.old_depth_dir(), data_dirs.new_depth_dir())[0] == "migrated"
    assert read_tree(data_dirs.new_depth_dir()) == DEPTH                       # 半成品没混进来


def test_existing_backup_is_never_overwritten():
    make_tree(data_dirs.old_depth_dir() + ".migrated", {"older-backup.txt": b"keep me"})
    make_tree(data_dirs.old_depth_dir(), DEPTH)
    assert data_dirs.migrate_dir(data_dirs.old_depth_dir(), data_dirs.new_depth_dir())[0] == "migrated"
    assert read_tree(data_dirs.old_depth_dir() + ".migrated") == {"older-backup.txt": b"keep me"}
    assert read_tree(data_dirs.old_depth_dir() + ".migrated.2") == DEPTH


# ---------------------------------------------------------------------------
# migrate_dir：不该搬的情况
# ---------------------------------------------------------------------------
def test_nothing_to_do_when_old_location_is_missing_or_empty():
    assert data_dirs.migrate_dir(data_dirs.old_depth_dir(), data_dirs.new_depth_dir())[0] == "none"
    os.makedirs(data_dirs.old_depth_dir())
    assert data_dirs.migrate_dir(data_dirs.old_depth_dir(), data_dirs.new_depth_dir())[0] == "none"
    make_tree(data_dirs.old_depth_dir(), {".meta_index.json": b"{}"})          # 只有会被跳过的文件 = 没数据
    assert data_dirs.migrate_dir(data_dirs.old_depth_dir(), data_dirs.new_depth_dir())[0] == "none"
    assert not os.path.exists(data_dirs.new_depth_dir())


def test_existing_new_data_is_never_overwritten():
    make_tree(data_dirs.old_depth_dir(), DEPTH)
    make_tree(data_dirs.new_depth_dir(), {"store/mine.npz": b"precious"})
    status, _ = data_dirs.migrate_dir(data_dirs.old_depth_dir(), data_dirs.new_depth_dir())
    assert status == "skipped"
    assert read_tree(data_dirs.new_depth_dir()) == {"store/mine.npz": b"precious"}
    assert read_tree(data_dirs.old_depth_dir()) == DEPTH                       # 旧位置也原样不动


def test_same_old_and_new_location_does_nothing(monkeypatch, tmp_path):
    p = tmp_path / "same"
    make_tree(str(p), DEPTH)
    assert data_dirs.migrate_dir(str(p), str(p))[0] == "none"
    assert read_tree(str(p)) == DEPTH


def test_second_run_is_a_noop():
    make_tree(data_dirs.old_depth_dir(), DEPTH)
    assert data_dirs.migrate_dir(data_dirs.old_depth_dir(), data_dirs.new_depth_dir())[0] == "migrated"
    assert data_dirs.migrate_dir(data_dirs.old_depth_dir(), data_dirs.new_depth_dir())[0] == "none"
    assert read_tree(data_dirs.new_depth_dir()) == DEPTH


# ---------------------------------------------------------------------------
# migrate_dir：失败路径（数据安全的核心）
# ---------------------------------------------------------------------------
def test_copy_failure_leaves_old_data_intact_and_no_half_result(monkeypatch):
    make_tree(data_dirs.old_depth_dir(), DEPTH)
    real = data_dirs.shutil.copy2
    calls = {"n": 0}

    def flaky(src, dst, *a, **k):
        calls["n"] += 1
        if calls["n"] == 2:
            raise OSError("disk full")
        return real(src, dst, *a, **k)

    monkeypatch.setattr(data_dirs.shutil, "copy2", flaky)
    status, msg = data_dirs.migrate_dir(data_dirs.old_depth_dir(), data_dirs.new_depth_dir())
    assert status == "failed" and "disk full" in msg
    assert read_tree(data_dirs.old_depth_dir()) == DEPTH                       # 旧数据一个字节没动
    assert not os.path.exists(data_dirs.new_depth_dir())                       # 没有留下半成品的正式目录
    assert not os.path.exists(data_dirs.new_depth_dir() + ".migrating")        # 临时目录也清了


def test_verification_failure_is_treated_as_failure(monkeypatch):
    """复制「成功」但内容少了 / 大小不对（静默写坏）：不能当成功，更不能删旧数据。"""
    make_tree(data_dirs.old_depth_dir(), DEPTH)
    real = data_dirs.shutil.copy2

    def truncating(src, dst, *a, **k):
        real(src, dst, *a, **k)
        if dst.endswith("rb2610_20261008.npz"):
            with open(dst, "wb") as f:
                f.write(b"short")

    monkeypatch.setattr(data_dirs.shutil, "copy2", truncating)
    status, msg = data_dirs.migrate_dir(data_dirs.old_depth_dir(), data_dirs.new_depth_dir())
    assert status == "failed" and "校验失败" in msg
    assert read_tree(data_dirs.old_depth_dir()) == DEPTH
    assert not os.path.exists(data_dirs.new_depth_dir())


def test_rename_of_old_dir_failing_still_counts_as_migrated(monkeypatch):
    """数据已完整落在新位置；只是旧目录改名失败（被占用）。这不能算失败，否则会回退去用旧位置而丢掉新写入的数据。"""
    make_tree(data_dirs.old_depth_dir(), DEPTH)
    real = os.replace

    def fail_on_old(src, dst):
        if os.path.realpath(src) == os.path.realpath(data_dirs.old_depth_dir()):
            raise PermissionError("in use")
        return real(src, dst)

    monkeypatch.setattr(data_dirs.os, "replace", fail_on_old)
    status, msg = data_dirs.migrate_dir(data_dirs.old_depth_dir(), data_dirs.new_depth_dir())
    assert status == "migrated" and "手动处理" in msg
    assert read_tree(data_dirs.new_depth_dir()) == DEPTH
    assert read_tree(data_dirs.old_depth_dir()) == DEPTH


def test_verify_detects_missing_extra_and_size_mismatch(tmp_path):
    a, b = str(tmp_path / "a"), str(tmp_path / "b")
    make_tree(a, {"x": b"123", "y": b"45"})
    make_tree(b, {"x": b"123", "y": b"45"})
    assert data_dirs._verify(a, b) == (True, "")
    make_tree(b, {"y": b"4"})
    assert data_dirs._verify(a, b)[0] is False                                 # 大小不一致
    os.remove(os.path.join(b, "y"))
    assert data_dirs._verify(a, b)[0] is False                                 # 缺文件
    make_tree(b, {"y": b"45", "z": b"?"})
    assert data_dirs._verify(a, b)[0] is False                                 # 多文件


# ---------------------------------------------------------------------------
# 日历缓存（单文件）
# ---------------------------------------------------------------------------
def test_calendar_file_is_moved_and_old_renamed():
    make_tree(config.BASE_DIR, {".trading_calendar.json": b'{"days": []}'})
    status, _ = data_dirs.migrate_file(data_dirs.old_calendar_file(), data_dirs.new_calendar_file())
    assert status == "migrated"
    assert read_tree(os.path.dirname(data_dirs.new_calendar_file()))[".trading_calendar.json"] == b'{"days": []}'
    assert os.path.exists(data_dirs.old_calendar_file() + ".migrated")


def test_calendar_not_overwritten_and_missing_is_none():
    assert data_dirs.migrate_file(data_dirs.old_calendar_file(), data_dirs.new_calendar_file())[0] == "none"
    make_tree(config.BASE_DIR, {".trading_calendar.json": b"old"})
    make_tree(os.path.dirname(data_dirs.new_calendar_file()), {".trading_calendar.json": b"new"})
    assert data_dirs.migrate_file(data_dirs.old_calendar_file(), data_dirs.new_calendar_file())[0] == "skipped"
    assert read_tree(os.path.dirname(data_dirs.new_calendar_file()))[".trading_calendar.json"] == b"new"


# ---------------------------------------------------------------------------
# migrate_all：整体行为与生效目录
# ---------------------------------------------------------------------------
def test_migrate_all_moves_everything_and_points_to_new_locations():
    make_tree(data_dirs.old_depth_dir(), DEPTH)
    make_tree(data_dirs.old_review_dir(), {"a.xlsx": b"excel"})
    make_tree(config.BASE_DIR, {".trading_calendar.json": b"{}"})
    rep = data_dirs.migrate_all()
    assert {k: v["status"] for k, v in rep.items()} == {"depth": "migrated", "review": "migrated", "calendar": "migrated"}
    assert data_dirs.depth_dir() == data_dirs.new_depth_dir()
    assert read_tree(data_dirs.new_review_dir()) == {"a.xlsx": b"excel"}


def test_failed_migration_keeps_using_old_location_for_this_run(monkeypatch):
    make_tree(data_dirs.old_depth_dir(), DEPTH)
    monkeypatch.setattr(data_dirs.shutil, "copy2", lambda *a, **k: (_ for _ in ()).throw(OSError("boom")))
    rep = data_dirs.migrate_all()
    assert rep["depth"]["status"] == "failed"
    assert data_dirs.depth_dir() == data_dirs.old_depth_dir()                  # 数据照常可用，不会「消失」
    assert read_tree(data_dirs.old_depth_dir()) == DEPTH


def test_failed_then_next_start_retries_and_succeeds(monkeypatch):
    make_tree(data_dirs.old_depth_dir(), DEPTH)
    real = data_dirs.shutil.copy2
    monkeypatch.setattr(data_dirs.shutil, "copy2", lambda *a, **k: (_ for _ in ()).throw(OSError("boom")))
    assert data_dirs.migrate_all()["depth"]["status"] == "failed"
    monkeypatch.setattr(data_dirs.shutil, "copy2", real)
    data_dirs.reset()                                                          # 模拟下次启动
    assert data_dirs.migrate_all()["depth"]["status"] == "migrated"
    assert data_dirs.depth_dir() == data_dirs.new_depth_dir()
    assert read_tree(data_dirs.new_depth_dir()) == DEPTH


def test_env_override_disables_migration_for_that_item(monkeypatch, tmp_path):
    make_tree(data_dirs.old_depth_dir(), DEPTH)
    make_tree(data_dirs.old_review_dir(), {"a.xlsx": b"excel"})
    monkeypatch.setenv("DEPTH_FILES_DIR", str(tmp_path / "custom_depth"))
    rep = data_dirs.migrate_all()
    assert rep["depth"]["status"] == "none" and "环境变量" in rep["depth"]["message"]
    assert read_tree(data_dirs.old_depth_dir()) == DEPTH                       # 指定了位置就不动旧数据
    assert not os.path.exists(data_dirs.new_depth_dir())
    assert rep["review"]["status"] == "migrated"                               # 其它项不受影响


def test_migrate_all_never_raises(monkeypatch):
    monkeypatch.setattr(data_dirs, "migrate_dir", lambda o, n: ("failed", "x"))
    monkeypatch.setattr(data_dirs, "migrate_file", lambda o, n: ("failed", "y"))
    assert all(r["status"] == "failed" for r in data_dirs.migrate_all().values())


def test_report_is_a_copy():
    data_dirs.migrate_all()
    data_dirs.report()["depth"]["status"] = "tampered"
    assert data_dirs.report()["depth"]["status"] != "tampered"
