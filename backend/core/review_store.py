"""交易记录（Excel 导入）的本地数据库（SQLite）。

导入的 Excel / CSV 解析后，成交明细和文件台账一起入库，之后复盘 / 总览 / 数据库管理直接读库，
应用重启也不用重新解析 Excel。原始 Excel 仍原样保存在 review_files 文件夹里（用户可以手动查看 / 备份）。

库文件 = %LOCALAPPDATA%\\futures-quantitative\\review_trades.db（与 recent.db / copy_logs.db 同目录，
不放在 review_files 文件夹里，免得和用户的 Excel 混在一起）。

两张表：
  review_files   台账，一个导入文件一行：文件名、大小 / 修改时间（版本签名）、品种、交易日、成交手数、起止、
                 是否有手续费、解析提示、导入时间。
  review_trades  成交明细，一笔成交一行，按 file_name 关联；删除文件时一并删除。

版本签名 (size, mtime_ns)：磁盘上的文件被改动（覆盖 / 手动替换）后签名对不上，库里的旧数据视为失效，重新解析并覆盖。

原则：数据库只是解析结果的持久化缓存，任何数据库错误都只打印、不向外抛（读返回 None / {}，写返回 False），
调用方回退到直接解析 Excel，不能因为库坏了就让复盘不可用。
"""
import json
import os
import sqlite3
import threading
import time

import pandas as pd

DB_FILENAME = "review_trades.db"

# 读库时的成交明细列，与 review.analyze 产出的 records 列一致。pnl 已补全；seq 可能为 NaN；is_close 是布尔值
TRADE_COLUMNS = ("time", "symbol", "direction", "price", "volume", "offset", "fee", "pnl", "seq", "product", "is_close")

_lock = threading.RLock()
_conn = None
_conn_path = None


def db_path():
    base = os.environ.get("LOCALAPPDATA") or os.path.join(os.path.expanduser("~"), ".local", "share")
    return os.path.join(base, "futures-quantitative", DB_FILENAME)


def _connect():
    """取得（必要时建立）连接。调用方须持有 _lock。路径变化（如测试改了 LOCALAPPDATA）时重连。"""
    global _conn, _conn_path
    path = db_path()
    if _conn is not None and _conn_path == path:
        return _conn
    if _conn is not None:
        try:
            _conn.close()
        except sqlite3.Error:
            pass
        _conn = None
    os.makedirs(os.path.dirname(path), exist_ok=True)
    conn = sqlite3.connect(path, check_same_thread=False, timeout=5)
    conn.execute(
        "CREATE TABLE IF NOT EXISTS review_files ("
        " name TEXT PRIMARY KEY,"
        " size INTEGER NOT NULL,"
        " mtime_ns INTEGER NOT NULL,"
        " products TEXT NOT NULL,"
        " days TEXT NOT NULL,"
        " trade_count INTEGER NOT NULL,"
        " start TEXT NOT NULL,"
        " end TEXT NOT NULL,"
        " has_fee INTEGER NOT NULL,"
        " warnings TEXT NOT NULL,"
        " imported_at REAL NOT NULL)"
    )
    conn.execute(
        "CREATE TABLE IF NOT EXISTS review_trades ("
        " file_name TEXT NOT NULL,"
        " row_no INTEGER NOT NULL,"
        " time TEXT NOT NULL,"
        " symbol TEXT NOT NULL,"
        " product TEXT NOT NULL,"
        " direction TEXT NOT NULL,"
        " offset TEXT NOT NULL,"
        " price REAL NOT NULL,"
        " volume REAL NOT NULL,"
        " fee REAL NOT NULL,"
        " pnl REAL NOT NULL,"
        " seq REAL,"
        " is_close INTEGER NOT NULL,"
        " PRIMARY KEY (file_name, row_no))"
    )
    conn.execute("CREATE INDEX IF NOT EXISTS idx_review_trades_time ON review_trades(time)")
    conn.commit()
    _conn, _conn_path = conn, path
    return conn


def _num(v):
    """pandas 标量 -> sqlite 能存的 float；NaN -> None。"""
    return None if pd.isna(v) else float(v)


def save(name, size, mtime_ns, result):
    """把一个文件的解析结果（ReviewResult）入库，同名的旧记录整体替换。成功返回 True。"""
    try:
        df = result.records
        rows = [
            (
                name, i, t.strftime("%Y-%m-%d %H:%M:%S"), str(sym), str(prod), str(d), str(off),
                float(price), float(vol), float(fee), float(pnl), _num(seq), 1 if close else 0,
            )
            for i, (t, sym, d, price, vol, off, fee, pnl, seq, prod, close) in enumerate(
                zip(*(df[c] for c in TRADE_COLUMNS))
            )
        ]
        with _lock:
            conn = _connect()
            with conn:   # 一个事务：台账和明细要么都写进去，要么都不写
                conn.execute("DELETE FROM review_trades WHERE file_name = ?", (name,))
                conn.execute("DELETE FROM review_files WHERE name = ?", (name,))
                conn.execute(
                    "INSERT INTO review_files (name, size, mtime_ns, products, days, trade_count, start, end,"
                    " has_fee, warnings, imported_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    (name, int(size), int(mtime_ns), json.dumps(result.products, ensure_ascii=False),
                     json.dumps(result.days), len(rows), result.start, result.end,
                     1 if result.has_fee else 0, json.dumps(result.warnings, ensure_ascii=False), time.time()),
                )
                conn.executemany(
                    "INSERT INTO review_trades (file_name, row_no, time, symbol, product, direction, offset, price,"
                    " volume, fee, pnl, seq, is_close) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    rows,
                )
        return True
    except (sqlite3.Error, OSError, KeyError, ValueError, TypeError) as e:
        print(f"[ReviewStore] 入库失败 {name}: {e}")
        return False


_META_SQL = ("SELECT name, size, mtime_ns, products, days, trade_count, start, end, has_fee, warnings, imported_at"
             " FROM review_files")


def _row_to_meta(r):
    return {
        "name": r[0], "size": r[1], "mtimeNs": r[2],
        "products": json.loads(r[3]), "days": json.loads(r[4]), "tradeCount": r[5],
        "start": r[6], "end": r[7], "hasFee": bool(r[8]), "warnings": json.loads(r[9]), "importedAt": r[10],
    }


def get_meta(name):
    """台账里一个文件的元信息；没有记录 / 库不可用返回 None。"""
    try:
        with _lock:
            row = _connect().execute(_META_SQL + " WHERE name = ?", (name,)).fetchone()
        return _row_to_meta(row) if row else None
    except (sqlite3.Error, OSError, ValueError) as e:
        print(f"[ReviewStore] 读取台账失败 {name}: {e}")
        return None


def all_meta():
    """全部台账 -> {name: meta}。库不可用返回 {}。"""
    try:
        with _lock:
            rows = _connect().execute(_META_SQL).fetchall()
        return {r[0]: _row_to_meta(r) for r in rows}
    except (sqlite3.Error, OSError, ValueError) as e:
        print(f"[ReviewStore] 读取台账失败: {e}")
        return {}


def load(name, size, mtime_ns):
    """读出一个文件已入库的解析结果 -> ReviewResult；没入库 / 签名对不上（文件被改过）/ 出错返回 None。"""
    from backend.core.review import ReviewResult   # 延迟导入：review 不依赖本模块，避免循环

    meta = get_meta(name)
    if meta is None or meta["size"] != size or meta["mtimeNs"] != mtime_ns:
        return None
    try:
        with _lock:
            rows = _connect().execute(
                "SELECT time, symbol, direction, price, volume, offset, fee, pnl, seq, product, is_close"
                " FROM review_trades WHERE file_name = ? ORDER BY row_no", (name,)
            ).fetchall()
        if len(rows) != meta["tradeCount"]:   # 明细和台账对不上：当作没入库，重新解析
            return None
        df = pd.DataFrame(rows, columns=list(TRADE_COLUMNS))
        df["time"] = pd.to_datetime(df["time"])
        for c in ("price", "fee", "pnl"):
            df[c] = df[c].astype(float)
        if (df["volume"] == df["volume"].round()).all():   # 手数一般是整数（解析结果是 int64），存回去保持原样
            df["volume"] = df["volume"].astype("int64")
        df["seq"] = pd.to_numeric(df["seq"], errors="coerce").astype(float)   # None -> NaN
        df["is_close"] = df["is_close"].astype(bool)
        return ReviewResult(records=df, products=meta["products"], start=meta["start"], end=meta["end"],
                            warnings=meta["warnings"], has_fee=meta["hasFee"], days=meta["days"])
    except (sqlite3.Error, OSError, ValueError, KeyError) as e:
        print(f"[ReviewStore] 读取成交明细失败 {name}: {e}")
        return None


def remove(name):
    """删除一个文件的台账和成交明细（不存在也安全）。失败只打印。"""
    try:
        with _lock:
            conn = _connect()
            with conn:
                conn.execute("DELETE FROM review_trades WHERE file_name = ?", (name,))
                conn.execute("DELETE FROM review_files WHERE name = ?", (name,))
    except (sqlite3.Error, OSError) as e:
        print(f"[ReviewStore] 删除失败 {name}: {e}")
