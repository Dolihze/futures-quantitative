"""跟单运行日志的本地数据库（SQLite）。

日志写进 %LOCALAPPDATA%\\futures-quantitative\\copy_logs.db（与 settings.db 等其它数据库同目录，不在项目目录里），
关闭客户端后不会丢失；启动时自动清理超过保留期的旧日志。

原则：日志只是辅助信息，任何数据库错误都只打印，绝不向外抛，不能影响跟单本身。
"""
import sqlite3
import threading
import time

from backend.core import db

DB_FILENAME = "copy_logs.db"
RETENTION_DAYS = 30

_lock = threading.Lock()
_conn = None
_conn_path = None


def db_path():
    return db.db_path(DB_FILENAME)


def _v1(conn):
    conn.execute(
        "CREATE TABLE IF NOT EXISTS run_logs ("
        " id INTEGER PRIMARY KEY AUTOINCREMENT,"
        " ts REAL NOT NULL,"
        " level TEXT NOT NULL,"
        " msg TEXT NOT NULL)"
    )
    conn.execute("CREATE INDEX IF NOT EXISTS idx_run_logs_ts ON run_logs(ts)")


def _v2(conn):
    # 按交易账号区分（与 copy_records 一致）：旧日志没有账号信息，归到空账号（''），任何账号登录都看不到它们，
    # 但「导出 Excel」不带账号参数时仍然包含（导出是备份用途，见 all_logs）
    conn.execute("ALTER TABLE run_logs ADD COLUMN broker TEXT NOT NULL DEFAULT ''")
    conn.execute("ALTER TABLE run_logs ADD COLUMN username TEXT NOT NULL DEFAULT ''")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_run_logs_acc ON run_logs(broker, username, ts)")


MIGRATIONS = [_v1, _v2]


def _connect():
    """取得（必要时建立）连接。调用方须持有 _lock。路径变化（如测试改了 LOCALAPPDATA）时重连。"""
    global _conn, _conn_path
    _conn, _conn_path = db.open_connection(DB_FILENAME, MIGRATIONS, _conn, _conn_path)
    return _conn


def add(ts, level, msg, broker="", username=""):
    """写入一条日志（broker / username 是当时登录的交易账号，没登录为空串）。失败返回 False（只打印）。"""
    try:
        with _lock:
            conn = _connect()
            conn.execute("INSERT INTO run_logs (ts, level, msg, broker, username) VALUES (?, ?, ?, ?, ?)",
                         (ts, level, msg, broker or "", username or ""))
            conn.commit()
        return True
    except (sqlite3.Error, OSError) as e:
        print(f"[Copy] 日志写入数据库失败: {e}")
        return False


def recent(limit, broker=None, username=None):
    """最近 limit 条日志，最新在前：[{ts, level, msg}]。传了 broker / username 只取该交易账号的。失败返回 []。"""
    sql, args = "SELECT ts, level, msg FROM run_logs", []
    if broker is not None and username is not None:
        sql += " WHERE broker = ? AND username = ?"
        args += [broker, username]
    sql += " ORDER BY ts DESC, id DESC LIMIT ?"
    args.append(int(limit))
    try:
        with _lock:
            rows = _connect().execute(sql, args).fetchall()
        return [{"ts": r[0], "level": r[1], "msg": r[2]} for r in rows]
    except (sqlite3.Error, OSError) as e:
        print(f"[Copy] 日志读取失败: {e}")
        return []


def all_logs(broker=None, username=None):
    """保留期内的全部日志，时间正序（旧 -> 新），用于导出。传了 broker / username 只取该交易账号的。失败返回 []。"""
    sql, args = "SELECT ts, level, msg FROM run_logs", []
    if broker is not None and username is not None:
        sql += " WHERE broker = ? AND username = ?"
        args += [broker, username]
    sql += " ORDER BY ts ASC, id ASC"
    try:
        with _lock:
            rows = _connect().execute(sql, args).fetchall()
        return [{"ts": r[0], "level": r[1], "msg": r[2]} for r in rows]
    except (sqlite3.Error, OSError) as e:
        print(f"[Copy] 日志读取失败: {e}")
        return []


def purge_old(days=RETENTION_DAYS):
    """删除 days 天前的日志，返回删除条数。失败返回 0。"""
    try:
        with _lock:
            conn = _connect()
            cur = conn.execute("DELETE FROM run_logs WHERE ts < ?", (time.time() - days * 86400,))
            conn.commit()
            return cur.rowcount
    except (sqlite3.Error, OSError) as e:
        print(f"[Copy] 清理旧日志失败: {e}")
        return 0
