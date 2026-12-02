"""统一 SQLite 底座（backend/core/db.py）：连接参数、版本迁移、旧库原地升级。"""
import sqlite3

import pytest

from backend.core import db, log_store, review_store


def _open(name, migrations, **kw):
    conn, _ = db.open_connection(name, migrations, **kw)
    return conn


def _version(conn):
    return conn.execute("PRAGMA user_version").fetchone()[0]


def test_connection_uses_wal_and_busy_timeout():
    conn = _open("t.db", [lambda c: c.execute("CREATE TABLE a (x)")])
    assert conn.execute("PRAGMA journal_mode").fetchone()[0].lower() == "wal"
    assert conn.execute("PRAGMA busy_timeout").fetchone()[0] == db.BUSY_TIMEOUT_MS
    assert conn.execute("PRAGMA synchronous").fetchone()[0] == 1      # NORMAL
    conn.close()


def test_migrations_run_in_order_and_record_version():
    steps = []
    conn = _open("t.db", [lambda c: steps.append(1), lambda c: steps.append(2)])
    assert steps == [1, 2] and _version(conn) == 2
    conn.close()


def test_already_current_database_is_not_migrated_again():
    steps = []
    migs = [lambda c: steps.append("v1")]
    _open("t.db", migs).close()
    _open("t.db", migs).close()
    assert steps == ["v1"]


def test_new_step_only_runs_the_missing_part():
    steps = []
    m1 = lambda c: steps.append("v1")   # noqa: E731
    m2 = lambda c: steps.append("v2")   # noqa: E731
    _open("t.db", [m1]).close()
    conn = _open("t.db", [m1, m2])
    assert steps == ["v1", "v2"] and _version(conn) == 2
    conn.close()


def test_failed_step_rolls_back_and_keeps_old_version():
    def v1(c):
        c.execute("CREATE TABLE a (x)")

    def v2(c):
        c.execute("CREATE TABLE b (x)")
        raise RuntimeError("boom")

    _open("t.db", [v1]).close()
    with pytest.raises(RuntimeError):
        _open("t.db", [v1, v2])
    raw = sqlite3.connect(db.db_path("t.db"))
    assert _version(raw) == 1                                    # 版本没被推进
    assert raw.execute("SELECT name FROM sqlite_master WHERE name='b'").fetchone() is None   # 半截改动已回滚
    raw.close()


def test_database_newer_than_code_is_left_alone():
    _open("t.db", [lambda c: None, lambda c: None, lambda c: None]).close()
    conn = _open("t.db", [lambda c: None])
    assert _version(conn) == 3                                    # 不会被降级
    conn.close()


def test_connection_is_reused_while_path_is_unchanged_and_reopened_when_it_changes(monkeypatch, tmp_path):
    migs = [lambda c: None]
    conn, path = db.open_connection("t.db", migs)
    again, _ = db.open_connection("t.db", migs, conn, path)
    assert again is conn
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "other"))
    moved, new_path = db.open_connection("t.db", migs, conn, path)
    assert moved is not conn and new_path != path
    with pytest.raises(sqlite3.ProgrammingError):                 # 旧连接已被关闭
        conn.execute("SELECT 1")
    moved.close()


def test_after_migrate_failure_closes_connection_and_propagates():
    def bad(conn):
        raise OSError("legacy import failed")

    with pytest.raises(OSError):
        db.open_connection("t.db", [lambda c: None], after_migrate=bad)
    # 库本身已升级完成，下次可以正常打开
    conn = _open("t.db", [lambda c: None])
    assert _version(conn) == 1
    conn.close()


# ---------------------------------------------------------------------------
# 老用户的库（升级前创建：没有 WAL、没有 user_version）要能原地升级且数据不丢
# ---------------------------------------------------------------------------
def _make_legacy_log_db():
    path = log_store.db_path()
    import os
    os.makedirs(os.path.dirname(path), exist_ok=True)
    raw = sqlite3.connect(path)
    raw.execute("CREATE TABLE run_logs (id INTEGER PRIMARY KEY AUTOINCREMENT, ts REAL NOT NULL,"
                " level TEXT NOT NULL, msg TEXT NOT NULL)")
    raw.execute("CREATE INDEX idx_run_logs_ts ON run_logs(ts)")
    raw.execute("INSERT INTO run_logs (ts, level, msg) VALUES (1.0, 'INFO', '旧日志')")
    raw.commit()
    raw.close()
    return path


def test_legacy_log_database_is_upgraded_in_place_without_losing_rows():
    path = _make_legacy_log_db()
    assert log_store.recent(10) == [{"ts": 1.0, "level": "INFO", "msg": "旧日志"}]
    log_store.add(2.0, "INFO", "新日志")
    raw = sqlite3.connect(path)
    assert raw.execute("PRAGMA journal_mode").fetchone()[0].lower() == "wal"
    assert _version(raw) == len(log_store.MIGRATIONS)
    raw.close()
    assert [r["msg"] for r in log_store.all_logs()] == ["旧日志", "新日志"]


def test_review_store_drops_unused_time_index_on_existing_database():
    path = review_store.db_path()
    import os
    os.makedirs(os.path.dirname(path), exist_ok=True)
    raw = sqlite3.connect(path)
    review_store._v1(raw)                                         # 模拟升级前的库：v1 结构 + 无版本号
    raw.commit()
    raw.close()
    with review_store._lock:
        review_store._connect()
    raw = sqlite3.connect(path)
    names = {r[0] for r in raw.execute("SELECT name FROM sqlite_master WHERE type='index'")}
    assert "idx_review_trades_time" not in names
    assert _version(raw) == 2
    raw.close()

def test_existing_credentials_database_at_version_1_keeps_rows():
    import os
    from backend.core import credential_store as cs
    path = cs.db_path()
    os.makedirs(os.path.dirname(path), exist_ok=True)
    raw = sqlite3.connect(path)
    cs._v1(raw)
    raw.execute("INSERT INTO credentials VALUES ('', 'simnow', '111', 'enc', 1.0)")
    raw.execute("PRAGMA user_version = 1")
    raw.commit()
    raw.close()
    assert [(a["broker"], a["username"]) for a in cs.load_all()] == [("simnow", "111")]
    cs._conn.close()
    cs._conn = None
    cs._conn_path = None
