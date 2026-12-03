"""「数据备份与迁移」导入记录的本地数据库（SQLite）。

每次导入（成功或失败）记一条，写进 %LOCALAPPDATA%\\futures-quantitative\\backup_records.db，
关闭客户端后不会丢失，界面「导入记录」表据此展示。

这个库故意不放进导出包（backup_service.BACKUP_DBS）：它记的是「这台电脑上发生过的导入操作」，
换电脑导入后应当从空白开始记录，而不是混入另一台电脑的历史。

原则同 log_store：记录只是辅助信息，任何数据库错误都只打印，绝不向外抛，不能影响导入本身。
"""
import json
import sqlite3
import threading
import time

from backend.core import db

DB_FILENAME = "backup_records.db"
MAX_RECORDS = 200            # 只保留最近这么多条，超出的最旧记录自动删除

STATUS_DONE = "done"
STATUS_ERROR = "error"

_lock = threading.Lock()
_conn = None
_conn_path = None


def db_path():
    return db.db_path(DB_FILENAME)


def _v1(conn):
    conn.execute(
        "CREATE TABLE IF NOT EXISTS import_records ("
        " id INTEGER PRIMARY KEY AUTOINCREMENT,"
        " started_at REAL NOT NULL,"       # 开始导入的时间（秒）
        " finished_at REAL NOT NULL,"      # 结束时间（秒）
        " file_name TEXT NOT NULL,"        # 导出包文件名
        " mode TEXT NOT NULL,"             # merge / replace
        " status TEXT NOT NULL,"           # done / error
        " summary TEXT NOT NULL DEFAULT '',"      # 成功：结果摘要；失败：原因
        " backup_path TEXT NOT NULL DEFAULT '',"  # 导入前自动备份的位置
        " detail TEXT NOT NULL DEFAULT '{}')"     # 其余统计（JSON）：包的导出时间 / 版本、各类文件新增跳过数
    )
    conn.execute("CREATE INDEX IF NOT EXISTS idx_import_records_started ON import_records(started_at)")


MIGRATIONS = [_v1]


def _connect():
    """取得（必要时建立）连接。调用方须持有 _lock。路径变化（如测试改了 LOCALAPPDATA）时重连。"""
    global _conn, _conn_path
    _conn, _conn_path = db.open_connection(DB_FILENAME, MIGRATIONS, _conn, _conn_path)
    return _conn


def add(started_at, finished_at, file_name, mode, status, summary="", backup_path="", detail=None):
    """写入一条导入记录，并裁剪到最近 MAX_RECORDS 条。失败返回 False（只打印）。"""
    try:
        with _lock:
            conn = _connect()
            conn.execute(
                "INSERT INTO import_records (started_at, finished_at, file_name, mode, status, summary, backup_path, detail)"
                " VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                (float(started_at), float(finished_at), str(file_name or ""), str(mode or ""), str(status),
                 str(summary or ""), str(backup_path or ""), json.dumps(detail or {}, ensure_ascii=False)),
            )
            conn.execute(
                "DELETE FROM import_records WHERE id NOT IN ("
                " SELECT id FROM import_records ORDER BY started_at DESC, id DESC LIMIT ?)",
                (MAX_RECORDS,),
            )
            conn.commit()
        return True
    except (sqlite3.Error, OSError, TypeError, ValueError) as e:
        print(f"[BackupRecord] 导入记录写入失败: {e}")
        return False


def _row(r):
    try:
        detail = json.loads(r[8]) if r[8] else {}
    except ValueError:
        detail = {}
    return {"id": r[0], "startedAt": r[1], "finishedAt": r[2], "fileName": r[3], "mode": r[4],
            "status": r[5], "summary": r[6], "backupPath": r[7], "detail": detail}


def recent(limit=MAX_RECORDS):
    """最近 limit 条导入记录，最新在前。失败返回 []。"""
    try:
        with _lock:
            rows = _connect().execute(
                "SELECT id, started_at, finished_at, file_name, mode, status, summary, backup_path, detail"
                " FROM import_records ORDER BY started_at DESC, id DESC LIMIT ?", (int(limit),)
            ).fetchall()
        return [_row(r) for r in rows]
    except (sqlite3.Error, OSError) as e:
        print(f"[BackupRecord] 导入记录读取失败: {e}")
        return []


def delete(record_ids):
    """删除指定 id 的记录，返回删除条数。失败返回 0。"""
    ids = [int(i) for i in record_ids if isinstance(i, int) and not isinstance(i, bool)]
    if not ids:
        return 0
    try:
        with _lock:
            conn = _connect()
            cur = conn.execute(
                f"DELETE FROM import_records WHERE id IN ({','.join('?' * len(ids))})", ids
            )
            conn.commit()
            return cur.rowcount
    except (sqlite3.Error, OSError) as e:
        print(f"[BackupRecord] 删除导入记录失败: {e}")
        return 0


def clear():
    """清空全部导入记录，返回删除条数。失败返回 0。"""
    try:
        with _lock:
            conn = _connect()
            cur = conn.execute("DELETE FROM import_records")
            conn.commit()
            return cur.rowcount
    except (sqlite3.Error, OSError) as e:
        print(f"[BackupRecord] 清空导入记录失败: {e}")
        return 0
