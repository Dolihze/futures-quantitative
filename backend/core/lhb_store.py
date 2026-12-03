"""期货龙虎榜（交易所公布的会员成交 / 持仓排名）的本地数据库（SQLite）。

数据来自东方财富数据中心 RPT_FUTU_DAILYPOSITION（见 services/lhb_service.py）。
在「数据库管理」导入某合约的历史行情时，会按该合约和导入的交易日区间把龙虎榜一起抓下来存在这里。

库文件 = %LOCALAPPDATA%\\futures-quantitative\\futures_lhb.db（与 review_trades.db 等同目录）。

两张表：
  futures_lhb       一个「合约 x 交易日 x 会员」一行：成交量及增减、多单 / 空单持仓及增减、净持仓及增减。
  futures_lhb_days  抓取台账，一个「合约 x 交易日」一行：记录这一天抓过了、抓到几个会员。
                    交易所只披露活跃合约的排名，非活跃合约 / 当日未发布会抓到 0 行；有台账就知道「抓过了，确实没有」，
                    不会每次导入都重新联网去问一遍。

净持仓口径（东财自带的 NET_LONG_* / NET_SHORT_* 只在会员进了净多 / 净空榜时才有值，不能直接当净持仓）：
    net_position = 多单持仓 - 空单持仓；net_change = 多单增减 - 空单增减
交易所只披露多头 / 空头各前 20 名，某会员只在一侧上榜时另一侧按 0 算，所以是「榜内可见部分」的净持仓。
多单 / 空单某一侧不在榜内时存 NULL（和「持仓为 0」区分开）。

原则同 review_store：数据库错误只打印、不向外抛（写返回 False / 0，读返回空），不能因为龙虎榜库有问题影响行情导入。
"""
import sqlite3
import threading
import time

from backend.core import db

DB_FILENAME = "futures_lhb.db"

_lock = threading.RLock()
_conn = None
_conn_path = None

COLUMNS = ("symbol", "trade_date", "member", "volume", "volume_change",
           "long_position", "long_change", "short_position", "short_change",
           "net_position", "net_change", "settle_price", "exchange", "fetched_at")


def db_path():
    return db.db_path(DB_FILENAME)


def _v1(conn):
    conn.execute(
        "CREATE TABLE IF NOT EXISTS futures_lhb ("
        " symbol TEXT NOT NULL,"            # 合约代码，统一小写：fu2701
        " trade_date TEXT NOT NULL,"        # 交易日 YYYY-MM-DD
        " member TEXT NOT NULL,"            # 会员（期货公司）简称
        " volume REAL,"                     # 成交量
        " volume_change REAL,"
        " long_position REAL,"              # 多单持仓
        " long_change REAL,"
        " short_position REAL,"             # 空单持仓
        " short_change REAL,"
        " net_position REAL NOT NULL,"      # 净持仓 = 多 - 空（缺失一侧按 0）
        " net_change REAL NOT NULL,"        # 净持仓变化 = 多增减 - 空增减
        " settle_price REAL,"
        " exchange TEXT NOT NULL DEFAULT '',"
        " fetched_at REAL NOT NULL,"
        " PRIMARY KEY (symbol, trade_date, member))"
    )
    conn.execute("CREATE INDEX IF NOT EXISTS idx_futures_lhb_day ON futures_lhb(symbol, trade_date)")
    conn.execute(
        "CREATE TABLE IF NOT EXISTS futures_lhb_days ("
        " symbol TEXT NOT NULL,"
        " trade_date TEXT NOT NULL,"
        " member_count INTEGER NOT NULL,"
        " fetched_at REAL NOT NULL,"
        " PRIMARY KEY (symbol, trade_date))"
    )


MIGRATIONS = [_v1]


def _connect():
    """取得（必要时建立）连接。调用方须持有 _lock。路径变化（如测试改了 LOCALAPPDATA）时重连。"""
    global _conn, _conn_path
    _conn, _conn_path = db.open_connection(DB_FILENAME, MIGRATIONS, _conn, _conn_path)
    return _conn


def normalize_symbol(symbol):
    """'SHFE.FU2701' / 'FU2701' -> 'fu2701'。"""
    return str(symbol or "").strip().split(".")[-1].lower()


def save_day(symbol, trade_date, rows, exchange=""):
    """写入一个合约一个交易日的全部会员行，并登记台账；该日已有的旧数据整体替换。成功返回 True。

    rows: dict 列表，键见 COLUMNS 里的 member / volume / volume_change / long_position / long_change /
    short_position / short_change / settle_price；net_* 在这里按口径算好。rows 可以是空列表（登记「抓过了，没有数据」）。
    """
    symbol = normalize_symbol(symbol)
    try:
        now = time.time()
        out = []
        seen = set()
        for r in rows:
            member = str(r["member"]).strip()
            if not member or member in seen:    # 主键 (symbol, trade_date, member)：同名只留第一行
                continue
            seen.add(member)
            lp, lc = r.get("long_position"), r.get("long_change")
            sp, sc = r.get("short_position"), r.get("short_change")
            out.append((
                symbol, trade_date, member, r.get("volume"), r.get("volume_change"),
                lp, lc, sp, sc,
                (lp or 0) - (sp or 0), (lc or 0) - (sc or 0),
                r.get("settle_price"), exchange, now,
            ))
        with _lock:
            conn = _connect()
            with conn:    # 一个事务：明细和台账要么都写进去，要么都不写
                conn.execute("DELETE FROM futures_lhb WHERE symbol = ? AND trade_date = ?", (symbol, trade_date))
                conn.executemany(
                    "INSERT INTO futures_lhb (symbol, trade_date, member, volume, volume_change, long_position,"
                    " long_change, short_position, short_change, net_position, net_change, settle_price,"
                    " exchange, fetched_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)", out)
                conn.execute(
                    "INSERT OR REPLACE INTO futures_lhb_days (symbol, trade_date, member_count, fetched_at)"
                    " VALUES (?, ?, ?, ?)", (symbol, trade_date, len(out), now))
        return True
    except (sqlite3.Error, OSError, KeyError, ValueError, TypeError) as e:
        print(f"[LhbStore] 入库失败 {symbol} {trade_date}: {e}")
        return False


def fetched_days(symbol, start=None, end=None):
    """台账里该合约已抓取过的交易日 -> {trade_date: member_count}（含「抓过但当天没数据」的）。库不可用返回 {}。"""
    symbol = normalize_symbol(symbol)
    sql = "SELECT trade_date, member_count FROM futures_lhb_days WHERE symbol = ?"
    args = [symbol]
    if start:
        sql += " AND trade_date >= ?"
        args.append(start)
    if end:
        sql += " AND trade_date <= ?"
        args.append(end)
    try:
        with _lock:
            rows = _connect().execute(sql, args).fetchall()
        return {r[0]: r[1] for r in rows}
    except (sqlite3.Error, OSError) as e:
        print(f"[LhbStore] 读取台账失败 {symbol}: {e}")
        return {}


def query(symbol, start=None, end=None, member=None):
    """按合约 + 日期区间（含两端）查会员行，按交易日升序、净持仓变化降序。返回 dict 列表；库不可用返回 []。"""
    symbol = normalize_symbol(symbol)
    sql = "SELECT " + ", ".join(COLUMNS) + " FROM futures_lhb WHERE symbol = ?"
    args = [symbol]
    if start:
        sql += " AND trade_date >= ?"
        args.append(start)
    if end:
        sql += " AND trade_date <= ?"
        args.append(end)
    if member:
        sql += " AND member = ?"
        args.append(member)
    sql += " ORDER BY trade_date ASC, net_change DESC, member ASC"
    try:
        with _lock:
            rows = _connect().execute(sql, args).fetchall()
        return [dict(zip(COLUMNS, r)) for r in rows]
    except (sqlite3.Error, OSError) as e:
        print(f"[LhbStore] 查询失败 {symbol}: {e}")
        return []


def summary():
    """库里已有的龙虎榜概况：[{symbol, days, start, end, rows}]，按合约排序。库不可用返回 []。"""
    try:
        with _lock:
            conn = _connect()
            rows = conn.execute(
                "SELECT d.symbol, COUNT(*), MIN(d.trade_date), MAX(d.trade_date), SUM(d.member_count)"
                " FROM futures_lhb_days d GROUP BY d.symbol ORDER BY d.symbol").fetchall()
        return [{"symbol": r[0], "days": r[1], "start": r[2], "end": r[3], "rows": r[4] or 0} for r in rows]
    except (sqlite3.Error, OSError) as e:
        print(f"[LhbStore] 读取概况失败: {e}")
        return []


def remove_symbol(symbol):
    """删除某合约全部龙虎榜数据（行情库里删除该合约时一并清理）。返回删除的会员行数；失败返回 0。"""
    symbol = normalize_symbol(symbol)
    try:
        with _lock:
            conn = _connect()
            with conn:
                n = conn.execute("DELETE FROM futures_lhb WHERE symbol = ?", (symbol,)).rowcount
                conn.execute("DELETE FROM futures_lhb_days WHERE symbol = ?", (symbol,))
        return n
    except (sqlite3.Error, OSError) as e:
        print(f"[LhbStore] 删除失败 {symbol}: {e}")
        return 0
