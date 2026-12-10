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


def _day_ranges(dates):
    """['YYYY-MM-DD', ...] -> [(当天 0 点时间戳, 次日 0 点时间戳)]（本地时区，与界面显示的日期一致）。忽略格式不对的项。"""
    out = []
    for d in dates or []:
        try:
            start = time.mktime(time.strptime(d, "%Y-%m-%d"))
        except (ValueError, OverflowError):
            continue
        t = time.strptime(d, "%Y-%m-%d")
        # 次日 0 点用 mktime 归一化（月底 / 年底进位、夏令时都由它处理）
        nxt = time.mktime((t.tm_year, t.tm_mon, t.tm_mday + 1, 0, 0, 0, 0, 0, -1))
        out.append((start, nxt))
    return out


def dates_with_logs(broker=None, username=None):
    """有日志的日期 [{date: 'YYYY-MM-DD', count: 条数}]，最新在前（本地时区）。传了 broker / username 只统计该交易账号的。失败返回 []。"""
    sql, args = "SELECT ts FROM run_logs", []
    if broker is not None and username is not None:
        sql += " WHERE broker = ? AND username = ?"
        args += [broker, username]
    try:
        with _lock:
            rows = _connect().execute(sql, args).fetchall()
    except (sqlite3.Error, OSError) as e:
        print(f"[Copy] 日志读取失败: {e}")
        return []
    counts = {}
    for (ts,) in rows:
        d = time.strftime("%Y-%m-%d", time.localtime(ts))
        counts[d] = counts.get(d, 0) + 1
    return [{"date": d, "count": counts[d]} for d in sorted(counts, reverse=True)]


def _range_bounds(date_range):
    """parse_range 的结果 (start, end)（含两端，None = 不限）-> (起始时间戳或 None, 结束时间戳（不含）或 None)。
    ("", "") 这种「无效范围」由调用方先处理。"""
    lo = hi = None
    start, end = date_range
    if start:
        lo = time.mktime(time.strptime(start, "%Y-%m-%d"))
    if end:
        t = time.strptime(end, "%Y-%m-%d")
        hi = time.mktime((t.tm_year, t.tm_mon, t.tm_mday + 1, 0, 0, 0, 0, 0, -1))
    return lo, hi


def all_logs(broker=None, username=None, dates=None, date_range=None):
    """保留期内的全部日志，时间正序（旧 -> 新），用于导出。传了 broker / username 只取该交易账号的。失败返回 []。

    dates：['YYYY-MM-DD', ...] 只取这些天的；None = 不限；传了但没有一项有效 = 空结果（不会退化成「全部」）。
    date_range：app_log.parse_range 的结果 (start, end)，含两端，一端为 None 表示不限；("", "") = 无效范围 = 空结果。
    两者同时给时取交集。"""
    sql, args = "SELECT ts, level, msg FROM run_logs", []
    where = []
    if broker is not None and username is not None:
        where.append("broker = ? AND username = ?")
        args += [broker, username]
    if date_range is not None:
        if date_range == ("", ""):
            return []
        lo, hi = _range_bounds(date_range)
        if lo is not None:
            where.append("ts >= ?")
            args.append(lo)
        if hi is not None:
            where.append("ts < ?")
            args.append(hi)
    if dates is not None:
        ranges = _day_ranges(dates)
        if not ranges:
            return []
        # 离散日期很多时分批会让 SQL 变形；这里直接取出后在内存里按日期筛，避免超过 SQLite 的变量个数上限
        if len(ranges) > 200:
            ranges_all = ranges
            rows = _fetch(sql, where, args)
            return [r for r in rows if any(lo <= r["ts"] < hi for lo, hi in ranges_all)]
        where.append("(" + " OR ".join("(ts >= ? AND ts < ?)" for _ in ranges) + ")")
        for lo, hi in ranges:
            args += [lo, hi]
    return _fetch(sql, where, args)


def _fetch(sql, where, args):
    if where:
        sql += " WHERE " + " AND ".join(where)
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
