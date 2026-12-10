"""数据导出（backend/services/backup_service.export_backup）。全部在 tmp_path 里操作，不碰真实数据。"""
import json
import os
import sqlite3
import zipfile

import pytest

from backend.core import (credential_store, data_dirs, record_store, review_store, settings_store)
from backend.services import backup_service as bs


@pytest.fixture(autouse=True)
def _isolated(tmp_path, monkeypatch):
    monkeypatch.setenv("DEPTH_FILES_DIR", str(tmp_path / "depth_files"))
    monkeypatch.setenv("REVIEW_FILES_DIR", str(tmp_path / "review_files"))
    (tmp_path / "depth_files" / "store").mkdir(parents=True)
    (tmp_path / "review_files").mkdir()
    yield


def seed(tmp_path):
    settings_store.set("depth.watchlist", ["rb2610", "hc2610"])
    record_store.add(1000.0, "2026-12-01", "simnow", "u1", {"symbol": "rb2610", "status": "已成交"})
    (tmp_path / "review_files" / "a.xlsx").write_bytes(b"EXCEL-A")
    (tmp_path / "review_files" / "~$lock.xlsx").write_bytes(b"lock")          # Excel 锁文件：不导出
    (tmp_path / "review_files" / "notes.txt").write_bytes(b"x")                # 非复盘文件：不导出
    (tmp_path / "depth_files" / "store" / "rb2610_20261001.npz").write_bytes(b"NPZ" * 100)
    (tmp_path / "depth_files" / "store" / "bad.tmp").write_bytes(b"x")
    credential_store.save("simnow", "u1", "secret-password")


def names(path):
    with zipfile.ZipFile(path) as z:
        return set(z.namelist())


def test_export_contains_expected_members_and_manifest(tmp_path):
    seed(tmp_path)
    out = str(tmp_path / "out.zip")
    m = bs.export_backup(out)
    n = names(out)
    assert {"manifest.json", "db/settings.db", "db/copy_records.db", "db/copy_logs.db", "db/recent.db",
            "db/review_trades.db", "review_files/a.xlsx"} <= n
    assert not any(x.startswith("depth_files/") for x in n)                    # 默认不含行情
    assert "review_files/~$lock.xlsx" not in n and "review_files/notes.txt" not in n
    with zipfile.ZipFile(out) as z:
        on_disk = json.loads(z.read("manifest.json"))
    assert on_disk == m
    assert m["app"] == "futures-quantitative" and m["formatVersion"] == bs.FORMAT_VERSION
    assert m["includesDepth"] is False and m["counts"] == {"reviewFiles": 1, "depthFiles": 0}
    assert set(m["databases"]) == set(bs.BACKUP_DBS)


def test_credentials_are_never_exported(tmp_path):
    seed(tmp_path)
    out = str(tmp_path / "out.zip")
    m = bs.export_backup(out, include_depth=True)
    n = names(out)
    assert not any("credentials" in x or "copy_rounds" in x for x in n)
    assert set(m["excluded"]) == {"credentials.db"}
    with zipfile.ZipFile(out) as z:                                           # 密码明文 / 密文也不能出现在任何成员里
        blob = b"".join(z.read(x) for x in z.namelist())
    assert b"secret-password" not in blob


def test_depth_is_included_only_when_asked(tmp_path):
    seed(tmp_path)
    out = str(tmp_path / "out.zip")
    m = bs.export_backup(out, include_depth=True)
    n = names(out)
    assert "depth_files/store/rb2610_20261001.npz" in n and "depth_files/store/bad.tmp" not in n
    assert m["includesDepth"] is True and m["counts"]["depthFiles"] == 1
    with zipfile.ZipFile(out) as z:
        assert z.getinfo("depth_files/store/rb2610_20261001.npz").compress_type == zipfile.ZIP_STORED   # npz 不重复压缩


def test_database_snapshots_are_valid_standalone_sqlite_files(tmp_path):
    seed(tmp_path)
    out = str(tmp_path / "out.zip")
    bs.export_backup(out)
    extract = tmp_path / "x"
    with zipfile.ZipFile(out) as z:
        z.extractall(extract)
    assert not [f for f in os.listdir(extract / "db") if f.endswith(("-wal", "-shm"))]
    c = sqlite3.connect(str(extract / "db" / "settings.db"))
    assert c.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
    assert json.loads(c.execute("SELECT value FROM settings WHERE key='depth.watchlist'").fetchone()[0]) == ["rb2610", "hc2610"]
    c.close()
    c = sqlite3.connect(str(extract / "db" / "copy_records.db"))
    assert c.execute("SELECT symbol, status FROM copy_records").fetchall() == [("rb2610", "已成交")]
    c.close()


def test_manifest_records_each_database_schema_version(tmp_path):
    out = str(tmp_path / "out.zip")
    m = bs.export_backup(out)                                                  # 全新环境：库还没建，导出会先建好
    assert m["databases"]["review_trades.db"]["schemaVersion"] == len(review_store.MIGRATIONS)
    assert m["databases"]["copy_records.db"]["schemaVersion"] == len(record_store.MIGRATIONS)
    assert m["databases"]["settings.db"]["schemaVersion"] == len(settings_store.MIGRATIONS)


def test_export_works_on_an_empty_installation(tmp_path):
    out = str(tmp_path / "out.zip")
    m = bs.export_backup(out)
    assert m["counts"] == {"reviewFiles": 0, "depthFiles": 0}
    assert "manifest.json" in names(out)


def test_export_is_consistent_while_the_app_keeps_writing(tmp_path):
    """导出期间程序仍在写库：快照必须是完整有效的（VACUUM INTO 的事务一致性），写入也不能被卡死。"""
    import threading
    import time
    for i in range(300):
        record_store.add(float(i), "2026-12-01", "b", "u", {"symbol": "x", "status": "ok"})
    stop = threading.Event()
    written = [0]

    def writer():
        while not stop.is_set():
            record_store.add(time.time(), "2026-12-01", "b", "u", {"symbol": "w", "status": "ok"})
            written[0] += 1

    t = threading.Thread(target=writer)
    t.start()
    try:
        out = str(tmp_path / "out.zip")
        bs.export_backup(out)
    finally:
        stop.set()
        t.join()
    with zipfile.ZipFile(out) as z:
        z.extract("db/copy_records.db", tmp_path / "x")
    c = sqlite3.connect(str(tmp_path / "x" / "db" / "copy_records.db"))
    assert c.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
    assert c.execute("SELECT COUNT(*) FROM copy_records").fetchone()[0] >= 300
    c.close()
    assert written[0] > 0


def test_progress_callback_reports_every_item(tmp_path):
    seed(tmp_path)
    calls = []
    bs.export_backup(str(tmp_path / "out.zip"), include_depth=True, progress=lambda d, t, label: calls.append((d, t, label)))
    assert calls[-1][0] == calls[-1][1] == len(bs.BACKUP_DBS) + 1 + 1
    assert [c[0] for c in calls] == list(range(1, len(calls) + 1))


def test_failed_export_leaves_no_partial_zip(tmp_path, monkeypatch):
    seed(tmp_path)
    out = tmp_path / "out.zip"

    def boom(store, dest):
        raise sqlite3.OperationalError("disk I/O error")

    monkeypatch.setattr(bs, "snapshot_db", boom)
    with pytest.raises(sqlite3.OperationalError):
        bs.export_backup(str(out))
    assert not out.exists() and not (tmp_path / "out.zip.tmp").exists()


def test_existing_file_is_replaced_atomically(tmp_path):
    out = tmp_path / "out.zip"
    out.write_bytes(b"old content")
    bs.export_backup(str(out))
    assert zipfile.is_zipfile(out)


def test_estimate_reports_sizes_and_excluded(tmp_path):
    seed(tmp_path)
    e = bs.estimate_export()
    assert e["reviewFiles"] == {"count": 1, "size": len(b"EXCEL-A")}
    assert e["depthFiles"]["count"] == 1 and e["depthFiles"]["size"] == 300
    assert {x["name"] for x in e["excluded"]} == {"credentials.db"}
    # 龙虎榜库单独成一项（lhb），不计入「设置与跟单数据」
    assert {d["name"] for d in e["databases"]} == set(bs.BACKUP_DBS) - set(bs.LHB_DBS)
    assert e["lhb"]["count"] == len(bs.LHB_DBS) and e["lhb"]["size"] >= 0


def test_export_can_exclude_lhb(tmp_path):
    seed(tmp_path)
    out = str(tmp_path / "no_lhb.zip")
    m = bs.export_backup(out, include_lhb=False)
    n = names(out)
    assert not any(f"db/{f}" in n for f in bs.LHB_DBS)
    assert set(m["databases"]) == set(bs.BACKUP_DBS) - set(bs.LHB_DBS)
    assert m["includesLhb"] is False and not bs._manifest_has_lhb(m)
    assert bs.read_manifest(out)["databases"].keys() == m["databases"].keys()   # 不带龙虎榜的包照样合法


def test_export_can_exclude_review_files(tmp_path):
    seed(tmp_path)
    out = str(tmp_path / "no_review.zip")
    m = bs.export_backup(out, include_review=False)
    assert not any(x.startswith("review_files/") for x in names(out))
    assert m["includesReview"] is False and m["counts"]["reviewFiles"] == 0
    assert "db/settings.db" in names(out)                                      # 数据库照常导出
    assert bs.read_manifest(out)["includesReview"] is False                     # 不带复盘文件的包照样合法


def test_export_includes_review_files_by_default(tmp_path):
    seed(tmp_path)
    out = str(tmp_path / "with_review.zip")
    m = bs.export_backup(out)
    assert "review_files/a.xlsx" in names(out) and m["includesReview"] is True


def test_futures_lhb_db_is_obsolete_and_never_exported(tmp_path):
    seed(tmp_path)
    out = str(tmp_path / "out.zip")
    m = bs.export_backup(out)
    assert "futures_lhb.db" not in m["databases"] and "db/futures_lhb.db" not in names(out)
    assert "futures_lhb.db" not in bs.BACKUP_DBS and "futures_lhb.db" in bs.OBSOLETE_DBS


def test_old_package_with_futures_lhb_db_still_imports(tmp_path):
    """旧导出包里带着已废弃的 futures_lhb.db：校验通过、导入时直接忽略，不报错也不写进本机。"""
    seed(tmp_path)
    out = str(tmp_path / "base.zip")
    m = bs.export_backup(out)
    old = str(tmp_path / "old.zip")
    snap = str(tmp_path / "futures_lhb.db")
    conn = sqlite3.connect(snap)
    conn.execute("CREATE TABLE futures_lhb (symbol TEXT)")
    conn.execute("PRAGMA user_version = 1")
    conn.commit()
    conn.close()
    with zipfile.ZipFile(out) as src, zipfile.ZipFile(old, "w") as dst:
        for info in src.infolist():
            if info.filename != "manifest.json":
                dst.writestr(info, src.read(info.filename))
        m["databases"]["futures_lhb.db"] = {"label": "期货龙虎榜", "schemaVersion": 1, "size": 1}
        dst.write(snap, "db/futures_lhb.db")
        dst.writestr("manifest.json", json.dumps(m))
    got = bs.read_manifest(old)
    assert "futures_lhb.db" not in got["databases"]
    result = bs.import_backup(old, mode=bs.MERGE)
    assert "futures_lhb.db" not in result["databases"]


def test_export_includes_lhb_by_default(tmp_path):
    seed(tmp_path)
    out = str(tmp_path / "with_lhb.zip")
    m = bs.export_backup(out)
    assert all(f"db/{f}" in names(out) for f in bs.LHB_DBS)
    assert m["includesLhb"] is True and bs._manifest_has_lhb(m)
