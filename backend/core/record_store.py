"""跟单记录的本地数据库（SQLite）：关闭软件后，「跟单监控」页的跟单记录仍然保留。

以前跟单记录只在内存里（最多 500 条，时间只有时分秒），重启就没了。现在每产生一条就入库，
之后状态变化（已委托 -> 已成交 / 已撤单…）同步更新，重启后能完整查到「对方做了什么、我跟了什么、结果如何」。

存放位置：%LOCALAPPDATA%\\futures-quantitative\\copy_records.db（与 copy_logs.db 同目录）。

永久保留：不做自动清理（用户的决定），需要时可按日期手动清理（purge_before）。
按交易账号区分（broker + username），换账号登录后互不混淆；还没登录交易账号时 broker / username 为空串。

原则同 log_store：这是审计 / 辅助信息，任何数据库错误只打印、绝不向外抛，不能影响跟单本身。
"""
import json
import sqlite3
import threading

from backend.core import db

DB_FILENAME = "copy_records.db"

_lock = threading.Lock()
_conn = None
_conn_path = None


def db_path():
    return db.db_path(DB_FILENAME)


def _v1(conn):
    conn.execute(
        "CREATE TABLE IF NOT EXISTS copy_records ("
        " id INTEGER PRIMARY KEY AUTOINCREMENT,"
        " ts REAL NOT NULL,"                       # 产生时间（epoch 秒）
        " day TEXT NOT NULL,"                      # 本地日期 YYYY-MM-DD，按天筛选用
        " broker TEXT NOT NULL DEFAULT '',"
        " username TEXT NOT NULL DEFAULT '',"
        " symbol TEXT NOT NULL DEFAULT '',"
        " src_action TEXT NOT NULL DEFAULT '',"
        " src_volume REAL NOT NULL DEFAULT 0,"
        " src_price REAL NOT NULL DEFAULT 0,"
        " action TEXT NOT NULL DEFAULT '',"
        " volume REAL NOT NULL DEFAULT 0,"
        " price REAL,"
        " status TEXT NOT NULL DEFAULT '',"
        " message TEXT NOT NULL DEFAULT '',"
        " vt_orderids TEXT NOT NULL DEFAULT '[]',"
        " traded REAL NOT NULL DEFAULT 0,"
        " cancel_by_close INTEGER NOT NULL DEFAULT 0)"
    )
    conn.execute("CREATE INDEX IF NOT EXISTS idx_copy_records_day ON copy_records(day, id)")


def _v2(conn):
    # 平仓盈亏：只有平仓类记录才有值（委托成交后按成交回报估算），开仓 / 算不出来为 NULL，界面显示 -
    conn.execute("ALTER TABLE copy_records ADD COLUMN close_pnl REAL")


MIGRATIONS = [_v1, _v2]


def _connect():
    """取得（必要时建立）连接。调用方须持有 _lock。路径变化（如测试改了 LOCALAPPDATA）时重连。"""
    global _conn, _conn_path
    _conn, _conn_path = db.open_connection(DB_FILENAME, MIGRATIONS, _conn, _conn_path)
    return _conn


def _num(v, default=0):
    """记录里的数值字段可能是 None / 字符串，统一成 float；转不了用默认值，保证一条脏数据不会让入库失败。"""
    try:
        return float(v)
    except (TypeError, ValueError):
        return default


def _price(v):
    try:
        return None if v is None else float(v)
    except (TypeError, ValueError):
        return None


def _row_to_record(r):
    return {
        "id": r[0], "ts": r[1], "day": r[2], "broker": r[3], "username": r[4],
        "symbol": r[5], "src_action": r[6], "src_volume": _intish(r[7]), "src_price": r[8],
        "action": r[9], "volume": _intish(r[10]), "price": r[11],
        "status": r[12], "message": r[13], "vt_orderids": _loads(r[14]), "traded": _intish(r[15]),
        "cancel_by_close": bool(r[16]), "close_pnl": r[17],
    }


def _intish(v):
    """手数以前在内存里是 int（或 float，如 0.5 手没有），库里统一存 REAL；读回时整数还原成 int，界面显示不变。"""
    return int(v) if float(v).is_integer() else v


def _loads(s):
    try:
        v = json.loads(s)
        return v if isinstance(v, list) else []
    except (TypeError, ValueError):
        return []


_SELECT = ("SELECT id, ts, day, broker, username, symbol, src_action, src_volume, src_price, action, volume,"
           " price, status, message, vt_orderids, traded, cancel_by_close, close_pnl FROM copy_records")


def add(ts, day, broker, username, rec):
    """插入一条记录，返回数据库分配的 id；失败返回 None（只打印）。rec 是引擎里的记录字典（缺的字段用默认值）。"""
    try:
        with _lock:
            conn = _connect()
            cur = conn.execute(
                "INSERT INTO copy_records (ts, day, broker, username, symbol, src_action, src_volume, src_price,"
                " action, volume, price, status, message, vt_orderids, traded, cancel_by_close, close_pnl)"
                " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (ts, day, broker or "", username or "",
                 str(rec.get("symbol", "")), str(rec.get("src_action", "")),
                 _num(rec.get("src_volume")), _num(rec.get("src_price")),
                 str(rec.get("action", "")), _num(rec.get("volume")), _price(rec.get("price")),
                 str(rec.get("status", "")), str(rec.get("message", "")),
                 json.dumps(list(rec.get("vt_orderids") or []), ensure_ascii=False),
                 _num(rec.get("traded")), 1 if rec.get("cancel_by_close") else 0, _price(rec.get("close_pnl"))))
            conn.commit()
            return cur.lastrowid
    except (sqlite3.Error, OSError, TypeError, ValueError) as e:
        print(f"[Copy] 跟单记录写入数据库失败: {e}")
        return None


def update(record_id, rec):
    """记录的状态 / 成交手数 / 说明 / 平仓盈亏变了（已委托 -> 已成交 …）：把这几个可变字段写回库。失败返回 False（只打印）。"""
    if record_id is None:
        return False
    try:
        with _lock:
            conn = _connect()
            conn.execute(
                "UPDATE copy_records SET status = ?, message = ?, traded = ?, volume = ?, price = ?,"
                " vt_orderids = ?, cancel_by_close = ?, close_pnl = ? WHERE id = ?",
                (str(rec.get("status", "")), str(rec.get("message", "")), _num(rec.get("traded")),
                 _num(rec.get("volume")), _price(rec.get("price")),
                 json.dumps(list(rec.get("vt_orderids") or []), ensure_ascii=False),
                 1 if rec.get("cancel_by_close") else 0, _price(rec.get("close_pnl")), int(record_id)))
            conn.commit()
        return True
    except (sqlite3.Error, OSError, TypeError, ValueError) as e:
        print(f"[Copy] 跟单记录更新数据库失败: {e}")
        return False


def recent(limit, broker=None, username=None):
    """最近 limit 条记录，最新在前。传了 broker / username 只取该账号的。失败返回 []。"""
    sql, args = _SELECT, []
    if broker is not None and username is not None:
        sql += " WHERE broker = ? AND username = ?"
        args += [broker, username]
    sql += " ORDER BY id DESC LIMIT ?"
    args.append(int(limit))
    try:
        with _lock:
            rows = _connect().execute(sql, args).fetchall()
        return [_row_to_record(r) for r in rows]
    except (sqlite3.Error, OSError) as e:
        print(f"[Copy] 跟单记录读取失败: {e}")
        return []


def query(page=1, page_size=20, start=None, end=None, status=None, keyword=None, broker=None, username=None):
    """分页查询历史记录（最新在前）。start / end 是 YYYY-MM-DD（含两端）；status 精确匹配；keyword 匹配合约 / 说明；
    传了 broker / username 只查该交易账号的。
    返回 {"total": 总条数, "records": [...]}；失败返回 {"total": 0, "records": []}。"""
    where, args = [], []
    if broker is not None and username is not None:
        where.append("broker = ? AND username = ?")
        args += [broker, username]
    if start:
        where.append("day >= ?")
        args.append(str(start))
    if end:
        where.append("day <= ?")
        args.append(str(end))
    if status:
        where.append("status = ?")
        args.append(str(status))
    if keyword:
        like = "%" + str(keyword).replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"
        where.append("(symbol LIKE ? ESCAPE '\\' OR message LIKE ? ESCAPE '\\')")
        args += [like, like]
    cond = (" WHERE " + " AND ".join(where)) if where else ""
    page = max(1, int(page))
    page_size = max(1, min(int(page_size), 500))
    try:
        with _lock:
            conn = _connect()
            total = conn.execute("SELECT COUNT(*) FROM copy_records" + cond, args).fetchone()[0]
            rows = conn.execute(_SELECT + cond + " ORDER BY id DESC LIMIT ? OFFSET ?",
                                args + [page_size, (page - 1) * page_size]).fetchall()
        return {"total": total, "records": [_row_to_record(r) for r in rows]}
    except (sqlite3.Error, OSError) as e:
        print(f"[Copy] 跟单记录查询失败: {e}")
        return {"total": 0, "records": []}


def stats_since(since_ts, broker=None, username=None):
    """从 since_ts（epoch 秒）起的统计，直接在库里聚合，不受界面内存列表的 500 条上限影响。

    orders：成功成交的【开仓】单数（状态为「已成交」/「部分成交」；平仓单不算，已跳过 / 已撤单 / 已拒绝 / 失败 /
            仅已委托未成交的也不算）。开仓用来计笔数，平仓用来计胜率；
    closed：平仓单里已算出平仓盈亏的笔数；wins：这些里盈利（> 0）的笔数。
    传了 broker / username 只统计该交易账号的。失败返回全 0（只打印）。"""
    where, args = ["ts >= ?"], [float(since_ts)]
    if broker is not None and username is not None:
        where += ["broker = ?", "username = ?"]
        args += [broker, username]
    sql = ("SELECT"
           " COALESCE(SUM(CASE WHEN action LIKE 'open%' AND status IN ('已成交', '部分成交') THEN 1 ELSE 0 END), 0),"
           " COALESCE(SUM(CASE WHEN action LIKE 'close%' AND close_pnl IS NOT NULL THEN 1 ELSE 0 END), 0),"
           " COALESCE(SUM(CASE WHEN action LIKE 'close%' AND close_pnl > 0 THEN 1 ELSE 0 END), 0)"
           " FROM copy_records WHERE " + " AND ".join(where))
    try:
        with _lock:
            orders, closed, wins = _connect().execute(sql, args).fetchone()
        return {"orders": int(orders), "closed": int(closed), "wins": int(wins)}
    except (sqlite3.Error, OSError, TypeError, ValueError) as e:
        print(f"[Copy] 跟单记录统计失败: {e}")
        return {"orders": 0, "closed": 0, "wins": 0}


def purge_before(day, broker=None, username=None):
    """手动清理：删除 day（YYYY-MM-DD）之前（不含当天）的记录，返回删除条数。失败返回 0。
    传了 broker / username 只删该交易账号的（界面上只看得到当前账号的记录，不能顺手把别的账号的删了）。"""
    sql, args = "DELETE FROM copy_records WHERE day < ?", [str(day)]
    if broker is not None and username is not None:
        sql += " AND broker = ? AND username = ?"
        args += [broker, username]
    try:
        with _lock:
            conn = _connect()
            cur = conn.execute(sql, args)
            conn.commit()
            return cur.rowcount
    except (sqlite3.Error, OSError) as e:
        print(f"[Copy] 清理跟单记录失败: {e}")
        return 0


def count():
    """库里的记录总数；失败返回 0。"""
    try:
        with _lock:
            return _connect().execute("SELECT COUNT(*) FROM copy_records").fetchone()[0]
    except (sqlite3.Error, OSError):
        return 0
