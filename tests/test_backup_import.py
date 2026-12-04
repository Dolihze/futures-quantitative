"""数据导入（backend/services/backup_service.import_backup）：往返、合并 / 覆盖、安全校验、回滚。

用「同一台机器上先导出、清空、再导入」模拟换电脑。全部在 tmp_path 里操作，不碰真实数据。
"""
import io
import json
import os
import sqlite3
import zipfile

import pytest

from backend.core import (copy_trading, credential_store, log_store, recent_store, record_store, review_store,
                          settings_store)
from backend.services import backup_service as bs


@pytest.fixture(autouse=True)
def _isolated(tmp_path, monkeypatch):
    monkeypatch.setenv("DEPTH_FILES_DIR", str(tmp_path / "depth_files"))
    monkeypatch.setenv("REVIEW_FILES_DIR", str(tmp_path / "review_files"))
    (tmp_path / "depth_files" / "store").mkdir(parents=True)
    (tmp_path / "review_files").mkdir()
    copy_trading.engine.running = False
    copy_trading.engine.records.clear()
    yield
    copy_trading.engine.running = False
    copy_trading.engine.records.clear()


def fill_machine_a(tmp_path):
    settings_store.set("depth.watchlist", ["rb2610", "hc2610"])
    settings_store.set("trading.settings", {"confirm": {"order": False, "cancel": True, "reverse": True},
                                            "guard": {"enabled": True, "stopLossTicks": 7, "takeProfitTicks": 9}, "version": 2})
    for i in range(5):
        record_store.add(1000.0 + i, "2026-12-01", "simnow", "u1",
                         {"symbol": "rb2610", "status": "已成交", "message": f"A{i}", "vt_orderids": [f"O{i}"]})
    log_store.add(2000.0, "info", "A 机日志", "simnow", "u1")
    recent_store.touch("backtest_symbol", "rb2610")
    (tmp_path / "review_files" / "a.xlsx").write_bytes(b"EXCEL-A")
    (tmp_path / "depth_files" / "store" / "rb2610_20261001.npz").write_bytes(b"NPZ-A" * 50)


def wipe_machine(tmp_path):
    """模拟一台全新电脑：清掉所有库的数据和文件（保持各 store 的连接可用）。"""
    for store, sql in ((settings_store, "DELETE FROM settings"), (record_store, "DELETE FROM copy_records"),
                       (log_store, "DELETE FROM run_logs"), (recent_store, "DELETE FROM recent_items"),
                       (review_store, "DELETE FROM review_trades")):
        with store._lock:
            c = store._connect()
            c.execute(sql)
            c.commit()
    with review_store._lock:
        c = review_store._connect()
        c.execute("DELETE FROM review_files")
        c.commit()
    for d in ("review_files", "depth_files/store"):
        for f in os.listdir(tmp_path / d):
            os.remove(tmp_path / d / f)
    copy_trading.engine.records.clear()


def make_package(tmp_path, include_depth=True, name="pkg.zip"):
    out = str(tmp_path / name)
    bs.export_backup(out, include_depth=include_depth)
    return out


def rec_messages():
    return sorted(r["message"] for r in record_store.recent(1000))


# ---------------------------------------------------------------------------
# 往返：A 机导出 -> 全新的机器导入 = 数据一致
# ---------------------------------------------------------------------------
def test_roundtrip_restores_everything_on_a_blank_machine(tmp_path):
    fill_machine_a(tmp_path)
    pkg = make_package(tmp_path)
    wipe_machine(tmp_path)
    assert settings_store.get("depth.watchlist") is None and record_store.count() == 0

    result = bs.import_backup(pkg, mode=bs.MERGE)

    assert settings_store.get("depth.watchlist") == ["rb2610", "hc2610"]
    assert settings_store.get("trading.settings")["guard"] == {"enabled": True, "stopLossTicks": 7, "takeProfitTicks": 9}
    assert rec_messages() == [f"A{i}" for i in range(5)]
    assert [r["msg"] for r in log_store.all_logs()] == ["A 机日志"]
    assert recent_store.recent("backtest_symbol") == ["rb2610"]
    assert (tmp_path / "review_files" / "a.xlsx").read_bytes() == b"EXCEL-A"
    assert (tmp_path / "depth_files" / "store" / "rb2610_20261001.npz").read_bytes() == b"NPZ-A" * 50
    assert result["files"] == {"reviewWritten": 1, "reviewSkipped": 0, "depthWritten": 1, "depthSkipped": 0}
    assert os.path.isfile(result["backupPath"])
    assert "credentials.db" in result["manifest"]["excluded"] and result["credentialsNotice"]


def test_imported_records_keep_content_and_order_with_fresh_ids(tmp_path):
    fill_machine_a(tmp_path)
    pkg = make_package(tmp_path)
    wipe_machine(tmp_path)
    record_store.add(5.0, "2026-11-01", "x", "y", {"symbol": "pre-existing", "status": "ok", "message": "B0"})
    bs.import_backup(pkg, mode=bs.MERGE)
    got = record_store.recent(100)
    assert len(got) == 6
    assert len({r["id"] for r in got}) == 6                                     # id 不撞车
    a = [r for r in got if r["message"].startswith("A")]
    assert [r["message"] for r in sorted(a, key=lambda r: r["id"])] == [f"A{i}" for i in range(5)]
    assert all(r["vt_orderids"] == [f"O{i}"] for i, r in enumerate(sorted(a, key=lambda r: r["id"])))


def test_engine_memory_is_refreshed_after_import(tmp_path, as_account):
    as_account()
    fill_machine_a(tmp_path)
    pkg = make_package(tmp_path)
    wipe_machine(tmp_path)
    assert copy_trading.engine.get_records() == []
    bs.import_backup(pkg)
    assert sorted(r["message"] for r in copy_trading.engine.get_records()) == [f"A{i}" for i in range(5)]


# ---------------------------------------------------------------------------
# 合并 / 覆盖
# ---------------------------------------------------------------------------
def test_merge_keeps_local_only_data_and_package_wins_on_conflict(tmp_path):
    fill_machine_a(tmp_path)
    pkg = make_package(tmp_path)
    settings_store.set("depth.watchlist", ["LOCAL-NEWER"])                     # 冲突：同一个键
    settings_store.set("local.only", {"keep": True})                           # 本机独有
    record_store.add(9000.0, "2026-12-02", "b", "u", {"symbol": "L", "status": "ok", "message": "LOCAL-REC"})
    (tmp_path / "review_files" / "local_only.xlsx").write_bytes(b"MINE")
    bs.import_backup(pkg, mode=bs.MERGE)
    assert settings_store.get("depth.watchlist") == ["rb2610", "hc2610"]       # 冲突以导出包为准
    assert settings_store.get("local.only") == {"keep": True}                  # 本机独有的保留
    assert "LOCAL-REC" in rec_messages() and "A0" in rec_messages()
    assert (tmp_path / "review_files" / "local_only.xlsx").read_bytes() == b"MINE"


def test_merge_never_overwrites_an_existing_file_with_the_same_name(tmp_path):
    fill_machine_a(tmp_path)
    pkg = make_package(tmp_path)
    (tmp_path / "review_files" / "a.xlsx").write_bytes(b"LOCAL-EDITED")
    (tmp_path / "depth_files" / "store" / "rb2610_20261001.npz").write_bytes(b"LOCAL-NPZ")
    r = bs.import_backup(pkg, mode=bs.MERGE)
    assert (tmp_path / "review_files" / "a.xlsx").read_bytes() == b"LOCAL-EDITED"
    assert (tmp_path / "depth_files" / "store" / "rb2610_20261001.npz").read_bytes() == b"LOCAL-NPZ"
    assert r["files"]["reviewSkipped"] == 1 and r["files"]["depthSkipped"] == 1


def test_replace_makes_database_tables_match_the_package(tmp_path):
    fill_machine_a(tmp_path)
    pkg = make_package(tmp_path)
    settings_store.set("local.only", 1)
    record_store.add(9000.0, "2026-12-02", "b", "u", {"symbol": "L", "status": "ok", "message": "LOCAL-REC"})
    log_store.add(3000.0, "warn", "本机日志")
    bs.import_backup(pkg, mode=bs.REPLACE)
    assert settings_store.get("local.only") is None                            # 覆盖：本机独有的被替换掉
    assert rec_messages() == [f"A{i}" for i in range(5)]
    assert [r["msg"] for r in log_store.all_logs()] == ["A 机日志"]


def test_replace_never_deletes_local_files(tmp_path):
    """文件体积大、删了无法恢复：覆盖模式也只覆盖同名的，包里没有的本机文件一律不删。"""
    fill_machine_a(tmp_path)
    pkg = make_package(tmp_path)
    (tmp_path / "review_files" / "local_only.xlsx").write_bytes(b"MINE")
    (tmp_path / "depth_files" / "store" / "local_only.npz").write_bytes(b"MINE")
    bs.import_backup(pkg, mode=bs.REPLACE)
    assert (tmp_path / "review_files" / "local_only.xlsx").exists()
    assert (tmp_path / "depth_files" / "store" / "local_only.npz").exists()


def test_importing_the_same_package_twice_does_not_duplicate_records(tmp_path):
    fill_machine_a(tmp_path)
    pkg = make_package(tmp_path)
    wipe_machine(tmp_path)
    bs.import_backup(pkg)
    bs.import_backup(pkg)
    assert rec_messages() == [f"A{i}" for i in range(5)]
    assert len(log_store.all_logs()) == 1


# ---------------------------------------------------------------------------
# 导入前自动备份
# ---------------------------------------------------------------------------
def test_local_data_is_backed_up_before_import_and_backup_is_restorable(tmp_path):
    fill_machine_a(tmp_path)
    pkg = make_package(tmp_path)
    settings_store.set("depth.watchlist", ["BEFORE-IMPORT"])
    r = bs.import_backup(pkg, mode=bs.REPLACE)
    assert settings_store.get("depth.watchlist") == ["rb2610", "hc2610"]
    m = bs.read_manifest(r["backupPath"])                                      # 备份本身是合法的导出包
    assert not m["includesDepth"]
    with zipfile.ZipFile(r["backupPath"]) as z:
        z.extract("db/settings.db", tmp_path / "bk")
    c = sqlite3.connect(str(tmp_path / "bk" / "db" / "settings.db"))
    assert json.loads(c.execute("SELECT value FROM settings WHERE key='depth.watchlist'").fetchone()[0]) == ["BEFORE-IMPORT"]
    c.close()


def test_import_is_cancelled_and_local_data_untouched_when_backup_fails(tmp_path, monkeypatch):
    fill_machine_a(tmp_path)
    pkg = make_package(tmp_path)
    settings_store.set("depth.watchlist", ["LOCAL"])

    def boom(*a, **k):
        raise OSError("disk full")

    monkeypatch.setattr(bs, "export_backup", boom)
    with pytest.raises(bs.BackupError, match="自动备份失败"):
        bs.import_backup(pkg)
    assert settings_store.get("depth.watchlist") == ["LOCAL"]


def test_old_auto_backups_are_pruned(tmp_path):
    fill_machine_a(tmp_path)
    pkg = make_package(tmp_path)
    for _ in range(bs.BACKUPS_KEEP + 3):
        bs.import_backup(pkg)
    files = [f for f in os.listdir(bs.backup_dir()) if f.startswith("导入前自动备份_")]
    assert len(files) == bs.BACKUPS_KEEP


# ---------------------------------------------------------------------------
# 拒绝导入的情况
# ---------------------------------------------------------------------------
def test_refuses_while_copy_trading_is_running(tmp_path):
    fill_machine_a(tmp_path)
    pkg = make_package(tmp_path)
    wipe_machine(tmp_path)
    copy_trading.engine.running = True
    with pytest.raises(bs.BackupError, match="跟单正在运行"):
        bs.import_backup(pkg)
    assert settings_store.get("depth.watchlist") is None                       # 什么都没动
    assert not os.path.isdir(bs.backup_dir()) or not os.listdir(bs.backup_dir())


def test_rejects_non_zip_and_foreign_zip(tmp_path):
    bad = tmp_path / "x.zip"
    bad.write_bytes(b"not a zip at all")
    with pytest.raises(bs.BackupError, match="不是有效的导出包"):
        bs.read_manifest(str(bad))
    other = tmp_path / "other.zip"
    with zipfile.ZipFile(other, "w") as z:
        z.writestr("hello.txt", "hi")
    with pytest.raises(bs.BackupError):
        bs.read_manifest(str(other))
    nomanifest = tmp_path / "nm.zip"
    with zipfile.ZipFile(nomanifest, "w") as z:
        z.writestr("db/settings.db", b"x")
    with pytest.raises(bs.BackupError, match="缺少 manifest"):
        bs.read_manifest(str(nomanifest))


def _tamper(tmp_path, mutate, name="t.zip"):
    """基于一个合法包，改掉 manifest 后另存。"""
    fill = make_package(tmp_path, include_depth=False, name="base.zip")
    out = tmp_path / name
    with zipfile.ZipFile(fill) as zin, zipfile.ZipFile(out, "w") as zout:
        for item in zin.infolist():
            data = zin.read(item.filename)
            if item.filename == "manifest.json":
                m = json.loads(data)
                mutate(m)
                data = json.dumps(m).encode("utf-8")
            zout.writestr(item, data)
    return str(out)


def test_rejects_package_from_a_newer_format_or_schema(tmp_path):
    with pytest.raises(bs.BackupError, match="更新版本"):
        bs.read_manifest(_tamper(tmp_path, lambda m: m.update(formatVersion=bs.FORMAT_VERSION + 1)))
    with pytest.raises(bs.BackupError, match="更新版本"):
        bs.read_manifest(_tamper(tmp_path, lambda m: m["databases"]["settings.db"].update(schemaVersion=99), "t2.zip"))


def test_rejects_wrong_app_and_unknown_database(tmp_path):
    with pytest.raises(bs.BackupError, match="不是本软件"):
        bs.read_manifest(_tamper(tmp_path, lambda m: m.update(app="other-app")))
    with pytest.raises(bs.BackupError, match="不认识的数据库"):
        bs.read_manifest(_tamper(tmp_path, lambda m: m["databases"].update({"credentials.db": {"schemaVersion": 1}}), "t2.zip"))


@pytest.mark.parametrize("evil", [
    "../evil.txt", "db/../../evil.db", "/etc/passwd", "C:/Windows/evil.dll", "review_files/../../x.xlsx",
    "review_files/sub/dir.xlsx", "db//evil.db", "depth_files/store/../../x.npz", "depth_files/other.txt", "random.txt",
])
def test_rejects_path_traversal_and_unknown_layout(tmp_path, evil):
    pkg = make_package(tmp_path, include_depth=False, name="base.zip")
    out = tmp_path / "evil.zip"
    with zipfile.ZipFile(pkg) as zin, zipfile.ZipFile(out, "w") as zout:
        for item in zin.infolist():
            zout.writestr(item, zin.read(item.filename))
        zout.writestr(evil, b"pwned")
    with pytest.raises(bs.BackupError, match="不认识的内容"):
        bs.import_backup(str(out))
    assert not (tmp_path / "evil.txt").exists() and not (tmp_path.parent / "evil.txt").exists()


def test_rejects_package_missing_a_declared_database(tmp_path):
    pkg = make_package(tmp_path, include_depth=False, name="base.zip")
    out = tmp_path / "cut.zip"
    with zipfile.ZipFile(pkg) as zin, zipfile.ZipFile(out, "w") as zout:
        for item in zin.infolist():
            if item.filename != "db/settings.db":
                zout.writestr(item, zin.read(item.filename))
    with pytest.raises(bs.BackupError, match="缺少数据库文件"):
        bs.read_manifest(str(out))


def test_credentials_in_a_tampered_package_are_ignored(tmp_path):
    """就算有人手工往包里塞 credentials.db，白名单布局也只认 BACKUP_DBS 里的库，不会写进本机凭据库。"""
    pkg = make_package(tmp_path, include_depth=False, name="base.zip")
    out = tmp_path / "cred.zip"
    with zipfile.ZipFile(pkg) as zin, zipfile.ZipFile(out, "w") as zout:
        for item in zin.infolist():
            zout.writestr(item, zin.read(item.filename))
        zout.writestr("db/credentials.db", b"fake")
    bs.import_backup(str(out))                                                  # 不报错、也不会处理它
    assert credential_store.load_all() == []


# ---------------------------------------------------------------------------
# 失败时的数据安全
# ---------------------------------------------------------------------------
def test_database_failure_rolls_back_that_database_as_a_whole(tmp_path, monkeypatch):
    fill_machine_a(tmp_path)
    pkg = make_package(tmp_path)
    wipe_machine(tmp_path)
    record_store.add(7.0, "2026-11-01", "b", "u", {"symbol": "L", "status": "ok", "message": "LOCAL"})
    real = bs._merge_autoinc

    def fail_after_replace(conn, table, key_cols, replace):
        if table == "copy_records":
            conn.execute("DELETE FROM main.copy_records")                       # 先做了破坏性操作……
            raise sqlite3.OperationalError("simulated crash mid-import")        # ……然后中途失败
        return real(conn, table, key_cols, replace)

    monkeypatch.setattr(bs, "_merge_autoinc", fail_after_replace)
    with pytest.raises(sqlite3.OperationalError):
        bs.import_backup(pkg, mode=bs.REPLACE)
    assert rec_messages() == ["LOCAL"]                                          # 回滚：本机记录原样还在


def test_truncated_member_is_rejected_and_leaves_no_partial_file(tmp_path):
    fill_machine_a(tmp_path)
    pkg = make_package(tmp_path)
    wipe_machine(tmp_path)
    with zipfile.ZipFile(pkg) as z:
        info = z.getinfo("review_files/a.xlsx")
        with pytest.raises(bs.BackupError, match="不完整"):
            fake = zipfile.ZipInfo("review_files/a.xlsx")
            fake.file_size = info.file_size + 10                                # 声明的大小和真实内容对不上
            bs._extract(_FakeZip(z, fake), fake, str(tmp_path / "review_files" / "a.xlsx"))
    assert not (tmp_path / "review_files" / "a.xlsx").exists()
    assert not (tmp_path / "review_files" / "a.xlsx.tmp").exists()


class _FakeZip:
    def __init__(self, z, info):
        self.z, self.info = z, info

    def open(self, member):
        return self.z.open("review_files/a.xlsx")


def test_concurrent_import_is_refused(tmp_path):
    fill_machine_a(tmp_path)
    pkg = make_package(tmp_path)
    assert bs._import_lock.acquire(blocking=False)
    try:
        with pytest.raises(bs.BackupError, match="已有一个导入正在进行"):
            bs.import_backup(pkg)
    finally:
        bs._import_lock.release()


def test_invalid_mode_is_rejected(tmp_path):
    pkg = make_package(tmp_path, include_depth=False)
    with pytest.raises(bs.BackupError, match="导入方式无效"):
        bs.import_backup(pkg, mode="whatever")


def test_progress_reaches_total(tmp_path):
    fill_machine_a(tmp_path)
    pkg = make_package(tmp_path)
    calls = []
    bs.import_backup(pkg, progress=lambda d, t, label: calls.append((d, t)))
    assert calls and calls[-1][0] == calls[-1][1]
    assert [c[0] for c in calls] == list(range(1, len(calls) + 1))


def test_describe_package_reports_overlap_without_changing_anything(tmp_path):
    fill_machine_a(tmp_path)
    pkg = make_package(tmp_path)
    before = rec_messages()
    d = bs.describe_package(pkg)
    assert d["reviewFiles"] == {"count": 1, "overlap": 1}
    assert d["depthFiles"]["count"] == 1 and d["running"] is False
    assert rec_messages() == before and not os.path.isdir(bs.backup_dir())


@pytest.mark.parametrize("name", ["db\\evil.db", "review_files\\x.xlsx", "..\\x", "db/a\\b.db", "C:\\x", "db/CON:x.db"])
def test_member_name_whitelist_rejects_backslash_and_drive_forms_directly(name):
    """Python 的 zipfile 写入时会把反斜杠规范化成 /，所以这类名字无法用 zipfile 构造出来；
    但别的工具打的包可能带反斜杠，白名单函数本身必须拒绝。"""
    with pytest.raises(bs.BackupError):
        bs._check_member_name(name)


@pytest.mark.parametrize("name", ["manifest.json", "db/settings.db", "review_files/a b（1）.xlsx",
                                  "depth_files/store/rb2610_20261001.npz"])
def test_member_name_whitelist_accepts_legitimate_names(name):
    bs._check_member_name(name)


def test_importing_old_backup_does_not_purge_the_imported_logs(tmp_path):
    """回归：导入后刷新界面时不能触发「清理 30 天前日志」，否则几个月前的备份里的日志会被立刻删掉。"""
    log_store.add(1.0, "info", "very old log")                                   # 1970 年的时间戳
    pkg = make_package(tmp_path, include_depth=False)
    wipe_machine(tmp_path)
    bs.import_backup(pkg)
    assert [r["msg"] for r in log_store.all_logs()] == ["very old log"]