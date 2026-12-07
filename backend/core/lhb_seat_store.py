"""龙虎榜（席位持仓排名）历史数据的本地数据库（SQLite）：由用户在「数据库管理 -> 龙虎榜」里导入 CSV 得到。

和 lhb_store（futures_lhb.db）是两套独立的数据，刻意分开：
  * lhb_store 是导入行情时联网抓取的「合约 x 交易日 x 会员」，驱动 lhb_eastmoney 回测，删合约时会被一并清理；
  * 本库是用户自己导入的历史龙虎榜原始数据，带「是否汇总 / 数据粒度」，可以是品种级也可以是合约级，
    主键、口径都不同，混在一起会污染回测，也不应该因为删了某个合约的行情就丢掉。

库文件 = %LOCALAPPDATA%\\futures-quantitative\\lhb_seat.db（与 futures_lhb.db 等同目录）。

两张表：
  lhb_seat        一个「交易日 x 交易所 x 合约 x 席位 x 是否汇总 x 数据粒度」一行：多头 / 空头持仓及变动、净持仓。
  lhb_seat_files  导入台账，一份导入的 CSV 一行：文件名、数据范围、行数、导入时间；
                  导入前据此判断「这份文件是不是导过了」，不依赖行表去反推。

原则同 lhb_store / review_store：读返回空、写返回 False / 0，数据库错误只打印不向外抛；
但导入是用户主动操作，需要知道失败原因，所以 import_rows 在 sqlite 出错时抛 SeatStoreError。
"""
import os
import re
import sqlite3
import threading
import time

from backend.core import db

DB_FILENAME = "lhb_seat.db"

_lock = threading.RLock()
_conn = None
_conn_path = None

# 龙虎榜页面的筛选项（有哪些交易日 / 品种）缓存：计算它要全表扫描（82 万行约 340ms），而它只在导入 / 删除数据时才变。
# 键是库文件路径（路径变了，如测试改了 LOCALAPPDATA，旧缓存自然作废）。凡是改动 lhb_seat 行的地方都必须在提交后
# 调 invalidate_cache()：本模块的 import_rows / remove_product，以及绕过本模块直接写库的备份导入（backup_service）。
_options_cache = None       # (db_path, {"dates": [...], "products": [...]}) | None

COLUMNS = ("trade_date", "exchange", "product", "contract", "seat", "is_total", "granularity",
           "long_position", "long_change", "short_position", "short_change", "net_position")


class SeatStoreError(Exception):
    """入库失败（磁盘 / 数据库问题），message 可直接给用户看。"""


def db_path():
    return db.db_path(DB_FILENAME)


def _v1(conn):
    conn.execute(
        "CREATE TABLE IF NOT EXISTS lhb_seat ("
        " trade_date TEXT NOT NULL,"          # 交易日 YYYY-MM-DD
        " exchange TEXT NOT NULL,"            # 交易所：CZCE / SHFE / DCE / CFFEX / INE / GFEX（大写）
        " product TEXT NOT NULL,"             # 品种代码，去掉交易所后缀并大写：MA
        " contract TEXT NOT NULL,"            # 合约代码，去掉交易所后缀并大写：MA004；品种级汇总行可为空串
        " seat TEXT NOT NULL,"                # 席位（期货公司）名称
        " is_total INTEGER NOT NULL,"         # 是否汇总：0 否 / 1 是
        " granularity TEXT NOT NULL,"         # 数据粒度：合约级 / 品种级 ...（原样保存）
        " long_position REAL,"
        " long_change REAL,"
        " short_position REAL,"
        " short_change REAL,"
        " net_position REAL,"
        " PRIMARY KEY (trade_date, exchange, contract, seat, is_total, granularity, product))"
    )
    conn.execute("CREATE INDEX IF NOT EXISTS idx_lhb_seat_product_day ON lhb_seat(product, trade_date)")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_lhb_seat_contract_day ON lhb_seat(contract, trade_date)")
    conn.execute(
        "CREATE TABLE IF NOT EXISTS lhb_seat_files ("
        " file_name TEXT NOT NULL PRIMARY KEY,"   # 原文件名（同名视为同一份）
        " row_count INTEGER NOT NULL,"
        " day_count INTEGER NOT NULL,"
        " start_date TEXT,"
        " end_date TEXT,"
        " products TEXT NOT NULL DEFAULT '',"     # 涉及的品种，逗号分隔
        " imported_at REAL NOT NULL)"
    )


def _v2_czce_full_contract(contract, day):
    """郑商所 3 位年月合约补成 4 位（MA707 + 2026-11-04 -> MA2707）。规则说明见 lhb_seat_service._full_contract。
    迁移里自带一份：迁移代码必须固定不变，不能因为 service 以后的修改而改变历史升级的结果。"""
    m = re.fullmatch(r"([A-Z]+)(\d)(\d{2})", contract)
    if not m or not 1 <= int(m.group(3)) <= 12:
        return contract
    year, cur_month = int(day[:4]), int(day[5:7])
    full_year = year - year % 10 + int(m.group(2))
    if (full_year, int(m.group(3))) < (year, cur_month):
        full_year += 10
    return f"{m.group(1)}{full_year % 100:02d}{m.group(3)}"


def normalize_legacy(conn):
    """把 v1 口径的行规整成当前口径，就地改 conn 里的 lhb_seat 表（也用于备份导入前规整旧版快照）：
      * 郑商所 3 位年月合约补成 4 位（MA707 -> MA2707），否则看不出是哪一年的合约；
      * 「是否汇总=1」行的占位合约 <品种>000（品种合计）改存空串，不再冒充一个合约。
    合约代码是主键的一部分，不能直接 UPDATE（改后可能与已有行撞主键）：按旧代码算出新代码，
    写进新表（主键冲突时保留先写入的那行），再替换旧表。没有需要改的行就什么都不做。
    调用方负责事务；表需要已存在且是 v1 及以后的列结构。返回改动的 (合约 x 交易日) 个数。"""
    changes = []
    for exchange, product, contract, day, is_total in conn.execute(
            "SELECT DISTINCT exchange, product, contract, trade_date, is_total FROM lhb_seat").fetchall():
        if is_total == 1 and contract == f"{product}000":
            new = ""
        elif exchange == "CZCE":
            new = _v2_czce_full_contract(contract, day)
        else:
            new = contract
        if new != contract:
            changes.append((exchange, product, contract, day, is_total, new))
    if not changes:
        return 0
    conn.execute("CREATE TEMP TABLE _seat_fix (exchange TEXT, product TEXT, contract TEXT, trade_date TEXT,"
                 " is_total INTEGER, new_contract TEXT)")
    conn.executemany("INSERT INTO _seat_fix VALUES (?, ?, ?, ?, ?, ?)", changes)
    conn.execute("CREATE INDEX _seat_fix_k ON _seat_fix(exchange, product, contract, trade_date, is_total)")
    conn.execute(
        "CREATE TABLE lhb_seat_v2 ("
        " trade_date TEXT NOT NULL, exchange TEXT NOT NULL, product TEXT NOT NULL, contract TEXT NOT NULL,"
        " seat TEXT NOT NULL, is_total INTEGER NOT NULL, granularity TEXT NOT NULL,"
        " long_position REAL, long_change REAL, short_position REAL, short_change REAL, net_position REAL,"
        " PRIMARY KEY (trade_date, exchange, contract, seat, is_total, granularity, product))")
    conn.execute(
        "INSERT OR IGNORE INTO lhb_seat_v2 (trade_date, exchange, product, contract, seat, is_total, granularity,"
        " long_position, long_change, short_position, short_change, net_position)"
        " SELECT s.trade_date, s.exchange, s.product, COALESCE(f.new_contract, s.contract), s.seat, s.is_total,"
        " s.granularity, s.long_position, s.long_change, s.short_position, s.short_change, s.net_position"
        " FROM lhb_seat s LEFT JOIN _seat_fix f ON f.exchange = s.exchange AND f.product = s.product"
        " AND f.contract = s.contract AND f.trade_date = s.trade_date AND f.is_total = s.is_total")
    conn.execute("DROP TABLE lhb_seat")
    conn.execute("ALTER TABLE lhb_seat_v2 RENAME TO lhb_seat")
    conn.execute("CREATE INDEX idx_lhb_seat_product_day ON lhb_seat(product, trade_date)")
    conn.execute("CREATE INDEX idx_lhb_seat_contract_day ON lhb_seat(contract, trade_date)")
    conn.execute("DROP TABLE _seat_fix")
    return len(changes)


def _v2(conn):
    normalize_legacy(conn)


MIGRATIONS = [_v1, _v2]


def _connect():
    """取得（必要时建立）连接。调用方须持有 _lock。路径变化（如测试改了 LOCALAPPDATA）时重连。"""
    global _conn, _conn_path
    _conn, _conn_path = db.open_connection(DB_FILENAME, MIGRATIONS, _conn, _conn_path)
    return _conn


def import_rows(file_name, rows, replace=False):
    """把一份 CSV 解析出的行写进库并登记台账，一个事务。返回 {rows, days, start, end, products}。

    rows: dict 列表，键见 COLUMNS（long_* / short_* / net_position 可为 None）。
    同主键的行以新数据为准（INSERT OR REPLACE）；replace=True 时先删掉「这份文件实际包含的
    品种 x 合约 x 交易日」的旧行，用于覆盖导入时清掉旧数据里多出来的席位。
    删除范围只到文件里出现过的合约：行表不记来源文件，如果按「品种 x 日期」整体删，
    一份只含部分合约的文件会把同一天其它合约（可能来自别的文件）的数据一起删掉，且原 CSV 不保留、无法找回。
    sqlite 出错抛 SeatStoreError。
    """
    products = sorted({r["product"] for r in rows})
    days = sorted({r["trade_date"] for r in rows})
    scopes = sorted({(r["product"], r["contract"], r["trade_date"]) for r in rows})
    out = [tuple(r.get(c) for c in COLUMNS) for r in rows]
    try:
        with _lock:
            conn = _connect()
            with conn:
                if replace:
                    conn.executemany(
                        "DELETE FROM lhb_seat WHERE product = ? AND contract = ? AND trade_date = ?", scopes)
                conn.executemany(
                    "INSERT OR REPLACE INTO lhb_seat (" + ", ".join(COLUMNS) + ") VALUES ("
                    + ", ".join("?" * len(COLUMNS)) + ")", out)
                conn.execute(
                    "INSERT OR REPLACE INTO lhb_seat_files"
                    " (file_name, row_count, day_count, start_date, end_date, products, imported_at)"
                    " VALUES (?, ?, ?, ?, ?, ?, ?)",
                    (file_name, len(out), len(days), days[0] if days else None, days[-1] if days else None,
                     ",".join(products), time.time()))
    except (sqlite3.Error, OSError) as e:
        print(f"[LhbSeatStore] 入库失败 {file_name}: {e}")
        raise SeatStoreError(f"写入龙虎榜库失败：{e}")
    finally:
        invalidate_cache()      # 成功固然要清；失败（回滚）时清一下也无害，只是多算一次
    return {"rows": len(out), "days": len(days), "start": days[0] if days else None,
            "end": days[-1] if days else None, "products": products}


def file_imported(file_name):
    """台账里是否已有同名文件，有则返回它的登记信息 dict，没有返回 None。库不可用返回 None。"""
    try:
        with _lock:
            r = _connect().execute(
                "SELECT file_name, row_count, day_count, start_date, end_date, products, imported_at"
                " FROM lhb_seat_files WHERE file_name = ?", (file_name,)).fetchone()
    except (sqlite3.Error, OSError) as e:
        print(f"[LhbSeatStore] 读取台账失败 {file_name}: {e}")
        return None
    if r is None:
        return None
    return {"name": r[0], "rows": r[1], "days": r[2], "start": r[3], "end": r[4],
            "products": [p for p in r[5].split(",") if p], "importedAt": int(r[6])}


def existing_scopes(product, days):
    """某品种在给定日期里，库里已有数据的 (合约, 日期) 集合（用于导入前提示覆盖）。库不可用返回空集合。

    粒度和覆盖导入的删除范围一致（品种 x 合约 x 日期）：只是给已导入的日期补充新合约，不算冲突。"""
    days = list(days)
    if not days:
        return set()
    found = set()
    try:
        with _lock:
            conn = _connect()
            for i in range(0, len(days), 500):    # SQLite 默认最多 999 个参数，分批查
                chunk = days[i:i + 500]
                q = ("SELECT DISTINCT contract, trade_date FROM lhb_seat WHERE product = ? AND trade_date IN ("
                     + ",".join("?" * len(chunk)) + ")")
                found.update((r[0], r[1]) for r in conn.execute(q, [product, *chunk]).fetchall())
    except (sqlite3.Error, OSError) as e:
        print(f"[LhbSeatStore] 查询已有数据失败 {product}: {e}")
        return set()
    return found


def summary():
    """按品种汇总：[{product, exchange, contractCount, days, start, end, rows, seatCount}]，按品种排序。

    contractCount 只数真合约（空合约 = 品种级汇总行不算）。库不可用返回 []。一个品种理论上只属于一个交易所，万一代码相同交易所不同（极少见）也分开成两行。
    """
    try:
        with _lock:
            rows = _connect().execute(
                "SELECT product, exchange, COUNT(DISTINCT NULLIF(contract, '')), COUNT(DISTINCT trade_date),"
                " MIN(trade_date), MAX(trade_date), COUNT(*), COUNT(DISTINCT seat)"
                " FROM lhb_seat GROUP BY product, exchange ORDER BY product, exchange").fetchall()
    except (sqlite3.Error, OSError) as e:
        print(f"[LhbSeatStore] 读取概况失败: {e}")
        return []
    return [{"product": r[0], "exchange": r[1], "contractCount": r[2], "days": r[3], "start": r[4], "end": r[5],
             "rows": r[6], "seatCount": r[7]} for r in rows]


def contracts_of(product, exchange=None):
    """某品种名下的合约明细：[{contract, days, start, end, rows}]，合约由新到旧。合约为空串（品种级行）排最后。"""
    sql = ("SELECT contract, COUNT(DISTINCT trade_date), MIN(trade_date), MAX(trade_date), COUNT(*)"
           " FROM lhb_seat WHERE product = ?")
    args = [product]
    if exchange:
        sql += " AND exchange = ?"
        args.append(exchange)
    sql += " GROUP BY contract"
    try:
        with _lock:
            rows = _connect().execute(sql, args).fetchall()
    except (sqlite3.Error, OSError) as e:
        print(f"[LhbSeatStore] 读取合约明细失败 {product}: {e}")
        return []
    out = [{"contract": r[0], "days": r[1], "start": r[2], "end": r[3], "rows": r[4]} for r in rows]
    named = sorted((x for x in out if x["contract"]), key=lambda x: x["contract"], reverse=True)
    return named + [x for x in out if not x["contract"]]


def files():
    """导入台账：最近导入的在前。库不可用返回 []。"""
    try:
        with _lock:
            rows = _connect().execute(
                "SELECT file_name, row_count, day_count, start_date, end_date, products, imported_at"
                " FROM lhb_seat_files ORDER BY imported_at DESC").fetchall()
    except (sqlite3.Error, OSError) as e:
        print(f"[LhbSeatStore] 读取台账失败: {e}")
        return []
    return [{"name": r[0], "rows": r[1], "days": r[2], "start": r[3], "end": r[4],
             "products": [p for p in r[5].split(",") if p], "importedAt": int(r[6])} for r in rows]


def db_size():
    """库文件占用字节数（含 WAL），库不存在返回 0。"""
    total = 0
    base = db_path()
    for p in (base, base + "-wal"):
        try:
            total += os.path.getsize(p)
        except OSError:
            pass
    return total


def query(product=None, contract=None, start=None, end=None, seat=None, is_total=None, limit=None):
    """查席位行，按交易日升序、净持仓降序。返回 dict 列表；库不可用返回 []。"""
    sql = "SELECT " + ", ".join(COLUMNS) + " FROM lhb_seat WHERE 1 = 1"
    args = []
    for col, val in (("product", product), ("contract", contract), ("seat", seat)):
        if val:
            sql += f" AND {col} = ?"
            args.append(val)
    if start:
        sql += " AND trade_date >= ?"
        args.append(start)
    if end:
        sql += " AND trade_date <= ?"
        args.append(end)
    if is_total is not None:
        sql += " AND is_total = ?"
        args.append(1 if is_total else 0)
    sql += " ORDER BY trade_date ASC, contract ASC, net_position DESC, seat ASC"
    if limit:
        sql += f" LIMIT {int(limit)}"
    try:
        with _lock:
            rows = _connect().execute(sql, args).fetchall()
        return [dict(zip(COLUMNS, r)) for r in rows]
    except (sqlite3.Error, OSError) as e:
        print(f"[LhbSeatStore] 查询失败: {e}")
        return []


def invalidate_cache():
    """丢弃筛选项缓存。改动了 lhb_seat 的行（导入 / 删除 / 备份导入）之后调用，下次读取时重新计算。"""
    global _options_cache
    with _lock:
        _options_cache = None


def ranking_options():
    """龙虎榜页面的筛选项：{dates: [有数据的交易日，新到旧], products: [{product, exchange, start, end}]}。

    products 按品种排序；库不可用返回空（不缓存，恢复后下次能读到）。
    结果带缓存（见 _options_cache），返回的是深拷贝：调用方随便改不会污染缓存。"""
    global _options_cache
    try:
        with _lock:
            conn = _connect()
            path = _conn_path
            if _options_cache is not None and _options_cache[0] == path:
                return _copy_options(_options_cache[1])
            dates = [r[0] for r in conn.execute(
                "SELECT DISTINCT trade_date FROM lhb_seat ORDER BY trade_date DESC").fetchall()]
            prods = conn.execute(
                "SELECT product, exchange, MIN(trade_date), MAX(trade_date) FROM lhb_seat"
                " GROUP BY product, exchange ORDER BY product, exchange").fetchall()
            result = {"dates": dates,
                      "products": [{"product": r[0], "exchange": r[1], "start": r[2], "end": r[3]} for r in prods]}
            _options_cache = (path, result)
            return _copy_options(result)
    except (sqlite3.Error, OSError) as e:
        print(f"[LhbSeatStore] 读取龙虎榜筛选项失败: {e}")
        return {"dates": [], "products": []}


def _copy_options(opts):
    return {"dates": list(opts["dates"]), "products": [dict(p) for p in opts["products"]]}


def ranking(trade_date, product=None):
    """某个交易日的龙虎榜明细：一行 = 品种 x 合约 x 席位。

    product 为空 = 当天全部品种。排序：品种、汇总行（品种级）在前、合约，再按多头持仓降序、席位名。
    返回 dict 列表（键同 COLUMNS，但去掉 net_position、另加 net_change）；库不可用返回 []。
    「未上榜」口径见 _mark_unlisted。"""
    sql = "SELECT " + ", ".join(COLUMNS) + " FROM lhb_seat WHERE trade_date = ?"
    args = [trade_date]
    if product:
        sql += " AND product = ?"
        args.append(product)
    sql += (" ORDER BY product ASC, is_total DESC, contract ASC,"
            " COALESCE(long_position, -1) DESC, seat ASC")
    try:
        with _lock:
            rows = _connect().execute(sql, args).fetchall()
        return [_mark_unlisted(dict(zip(COLUMNS, r))) for r in rows]
    except (sqlite3.Error, OSError) as e:
        print(f"[LhbSeatStore] 查询龙虎榜失败 {trade_date}: {e}")
        return []


def _mark_unlisted(row):
    """龙虎榜展示口径：交易所每个合约只公布多头 / 空头各前 20 名，席位只上了一侧时另一侧的持仓和变动，
    导入的数据里被填成了 0，和「真的是 0」分不清。这里把「持仓 = 0」的一侧视为「未上榜」，该侧的
    持仓和变动一起置为 None（界面显示 --）；持仓不为 0 则持仓和变动都照常返回。

    净持仓变动 = 多头变动 - 空头变动：任一侧未上榜就无法得出，为 None。
    不再返回 net_position（净持仓）：它在任一侧未上榜时无意义，展示层也不需要。
    只改返回值，不动库里的数据（库里没有区分，也不需要重导 CSV）。"""
    for side in ("long", "short"):
        if not row[f"{side}_position"]:     # 0 或 None
            row[f"{side}_position"] = row[f"{side}_change"] = None
    lc, sc = row["long_change"], row["short_change"]
    row["net_change"] = None if lc is None or sc is None else lc - sc
    del row["net_position"]
    return row


def remove_product(product, exchange=None):
    """删除某品种全部龙虎榜数据，并清掉涉及的品种已经一个都不剩的导入记录。返回删除的行数；失败抛 SeatStoreError。"""
    sql = "DELETE FROM lhb_seat WHERE product = ?"
    args = [product]
    if exchange:
        sql += " AND exchange = ?"
        args.append(exchange)
    try:
        with _lock:
            conn = _connect()
            with conn:
                n = conn.execute(sql, args).rowcount
                _prune_files(conn)
        return n
    except (sqlite3.Error, OSError) as e:
        print(f"[LhbSeatStore] 删除失败 {product}: {e}")
        raise SeatStoreError(f"删除失败：{e}")
    finally:
        invalidate_cache()


def remove_file(file_name):
    """只删台账里的一份文件登记，不删数据（行表不记来源文件，无法区分哪些行属于哪份文件；数据按品种删除）。
    删掉登记后同名文件可以再次导入而不被提示「已导入过」。返回是否删到了登记。"""
    try:
        with _lock:
            conn = _connect()
            with conn:
                return conn.execute("DELETE FROM lhb_seat_files WHERE file_name = ?", (file_name,)).rowcount > 0
    except (sqlite3.Error, OSError) as e:
        print(f"[LhbSeatStore] 删除登记失败 {file_name}: {e}")
        raise SeatStoreError(f"删除失败：{e}")


def _prune_files(conn):
    """清掉「它涉及的品种在库里已经一个都不剩」的导入记录（否则会提示「已导入过」却查不到数据）。

    只要记录里还有任一品种有数据就保留：行表不记来源文件，无法判断该文件的数据是否还在。"""
    present = {r[0] for r in conn.execute("SELECT DISTINCT product FROM lhb_seat")}
    stale = [name for name, products in conn.execute("SELECT file_name, products FROM lhb_seat_files")
             if not ({p for p in products.split(",") if p} & present)]
    conn.executemany("DELETE FROM lhb_seat_files WHERE file_name = ?", [(n,) for n in stale])
