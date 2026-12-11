"""龙虎榜（席位持仓排名）历史数据的本地数据库（SQLite）：由用户在「数据库管理 -> 龙虎榜」里导入 CSV 得到。

这是龙虎榜数据的唯一来源（驱动 lhb_eastmoney 等回测策略）：程序不联网抓取龙虎榜，旧版联网抓取的
futures_lhb.db 已废弃。数据带「是否汇总 / 数据粒度」，可以是品种级也可以是合约级，
也不会因为删了某个合约的行情就被清掉。

库文件 = %LOCALAPPDATA%\\futures-quantitative\\lhb_seat.db。

一张表：
  lhb_seat        一个「交易日 x 交易所 x 合约 x 席位 x 是否汇总 x 数据粒度」一行：多头 / 空头持仓及变动、净持仓。
不记「导入过哪些文件」：行表不记来源文件，文件台账既不能据以删数据，也不比「品种 x 合约 x 交易日是否已有数据」
更准确地判重（见 lhb_seat_service.overlap），只是多一份要同步维护的状态（v3 迁移已删除 lhb_seat_files 表）。

原则同 review_store：读返回空、写返回 False / 0，数据库错误只打印不向外抛；
但导入是用户主动操作，需要知道失败原因，所以 import_rows 在 sqlite 出错时抛 SeatStoreError。
"""
import os
import re
import sqlite3
import threading

from backend.core import db

DB_FILENAME = "lhb_seat.db"

_lock = threading.RLock()
_conn = None
_conn_path = None

# 派生小表（v4）：页面的品种汇总 / 合约明细 / 筛选项都要对 lhb_seat 全表聚合（500 万行级别要 2~4 秒），
# 所以改成写入时维护：lhb_seat_contract（品种 x 合约的行数 / 起止 / 交易日数）、lhb_seat_day（品种有数据的交易日）、
# lhb_seat_member（品种出现过的席位）。读取只查这几张小表，毫秒级且与数据量无关。
# 凡是改动 lhb_seat 行的地方都必须在同一事务里维护它们：本模块的 import_rows / remove_product 已做；
# 绕过本模块直接写库的备份导入（backup_service）事后调 rebuild_all_derived()。

# 写入后 WAL 超过这个大小就做一次 TRUNCATE checkpoint：批量导入会写出几百 MB 的 WAL，
# 自动 checkpoint 不会截断文件，WAL 比主库还大会拖慢之后所有读取。
WAL_TRUNCATE_BYTES = 64 * 1024 * 1024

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
    # v1 建过导入台账表，v3 已删除；这里保持 v1 原样（迁移必须固定不变），升级时会先建后删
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


def _v3(conn):
    """导入台账表不再使用：删掉（它只记「导入过哪些文件」，席位行在 lhb_seat 里，不受影响）。"""
    conn.execute("DROP TABLE IF EXISTS lhb_seat_files")


def _v4(conn):
    """加三张派生小表，把「全表聚合」挪到写入时维护（见 rebuild_derived / refresh_scopes）：
      * lhb_seat_contract  品种 x 交易所 x 合约 -> 交易日数 / 起止日期 / 行数（合约为空串 = 品种级汇总行）
      * lhb_seat_day       品种 x 交易所 x 交易日（有数据的日子）
      * lhb_seat_member    品种 x 交易所 x 席位（出现过的席位，用于「席位数」）
    读取页面汇总 / 合约明细 / 筛选项只读这几张小表，不再扫 lhb_seat 全表。已有数据在这里一次性回填。"""
    conn.execute(
        "CREATE TABLE IF NOT EXISTS lhb_seat_contract ("
        " product TEXT NOT NULL, exchange TEXT NOT NULL, contract TEXT NOT NULL,"
        " days INTEGER NOT NULL, start_date TEXT NOT NULL, end_date TEXT NOT NULL, rows INTEGER NOT NULL,"
        " PRIMARY KEY (product, exchange, contract))")
    conn.execute(
        "CREATE TABLE IF NOT EXISTS lhb_seat_day ("
        " product TEXT NOT NULL, exchange TEXT NOT NULL, trade_date TEXT NOT NULL,"
        " PRIMARY KEY (product, exchange, trade_date))")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_lhb_seat_day_date ON lhb_seat_day(trade_date)")
    conn.execute(
        "CREATE TABLE IF NOT EXISTS lhb_seat_member ("
        " product TEXT NOT NULL, exchange TEXT NOT NULL, seat TEXT NOT NULL,"
        " PRIMARY KEY (product, exchange, seat))")
    rebuild_derived(conn)


MIGRATIONS = [_v1, _v2, _v3, _v4]


def rebuild_derived(conn):
    """用 lhb_seat 全表重建三张派生小表（迁移回填、备份导入后调用）。调用方负责事务；表需已存在。

    一次全表聚合要几秒（500 万行级别），只在这两个低频场景下做；日常导入 / 删除走增量（refresh_scopes）。"""
    for t in ("lhb_seat_contract", "lhb_seat_day", "lhb_seat_member"):
        conn.execute(f"DELETE FROM {t}")
    conn.execute(
        "INSERT INTO lhb_seat_contract (product, exchange, contract, days, start_date, end_date, rows)"
        " SELECT product, exchange, contract, COUNT(DISTINCT trade_date), MIN(trade_date), MAX(trade_date), COUNT(*)"
        " FROM lhb_seat GROUP BY product, exchange, contract")
    conn.execute(
        "INSERT INTO lhb_seat_day (product, exchange, trade_date)"
        " SELECT DISTINCT product, exchange, trade_date FROM lhb_seat")
    conn.execute(
        "INSERT INTO lhb_seat_member (product, exchange, seat)"
        " SELECT DISTINCT product, exchange, seat FROM lhb_seat")


def refresh_derived(conn, contracts=(), products=()):
    """数据写入 / 删除之后，在同一个事务内重算受影响范围的派生表。

    contracts: 触及的 (品种, 合约) 集合：合约表只重算这几行（走 idx_lhb_seat_contract_day，每个合约毫秒级）；
    products:  触及的品种集合：交易日表 / 席位表按品种重算（覆盖导入、删除都可能让某个日子 / 席位彻底消失，
               增量加减不可靠；单品种几十万行，走 idx_lhb_seat_product_day，约 0.1~0.3 秒）。"""
    for product, contract in sorted(contracts):
        conn.execute("DELETE FROM lhb_seat_contract WHERE product = ? AND contract = ?", (product, contract))
        conn.execute(
            "INSERT INTO lhb_seat_contract (product, exchange, contract, days, start_date, end_date, rows)"
            " SELECT product, exchange, contract, COUNT(DISTINCT trade_date), MIN(trade_date), MAX(trade_date),"
            " COUNT(*) FROM lhb_seat WHERE product = ? AND contract = ? GROUP BY product, exchange, contract",
            (product, contract))
    for product in sorted(products):
        conn.execute("DELETE FROM lhb_seat_day WHERE product = ?", (product,))
        conn.execute(
            "INSERT INTO lhb_seat_day (product, exchange, trade_date)"
            " SELECT DISTINCT product, exchange, trade_date FROM lhb_seat WHERE product = ?", (product,))
        conn.execute("DELETE FROM lhb_seat_member WHERE product = ?", (product,))
        conn.execute(
            "INSERT INTO lhb_seat_member (product, exchange, seat)"
            " SELECT DISTINCT product, exchange, seat FROM lhb_seat WHERE product = ?", (product,))


def _connect():
    """取得（必要时建立）连接。调用方须持有 _lock。路径变化（如测试改了 LOCALAPPDATA）时重连。"""
    global _conn, _conn_path
    _conn, _conn_path = db.open_connection(DB_FILENAME, MIGRATIONS, _conn, _conn_path)
    return _conn


def import_rows(file_name, rows, replace=False):
    """把一份 CSV 解析出的行写进库，一个事务。返回 {rows, days, start, end, products}。

    file_name 只用于错误日志（库里不记来源文件）。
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
    contracts = {(r["product"], r["contract"]) for r in rows}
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
                refresh_derived(conn, contracts, products)      # 同一事务：行和派生表要么一起生效要么一起回滚
    except (sqlite3.Error, OSError) as e:
        print(f"[LhbSeatStore] 入库失败 {file_name}: {e}")
        raise SeatStoreError(f"写入龙虎榜库失败：{e}")
    _shrink_wal()
    return {"rows": len(out), "days": len(days), "start": days[0] if days else None,
            "end": days[-1] if days else None, "products": products}


def _shrink_wal(force=False):
    """WAL 超过 WAL_TRUNCATE_BYTES（force=True 则只要有内容）时做一次 TRUNCATE checkpoint，把它写回主库并截断文件。
    尽力而为：别的连接正在读时 checkpoint 做不完，不算错，下次写入后还会再试。"""
    base = db_path()
    try:
        wal = os.path.getsize(base + "-wal")
    except OSError:
        return
    if wal <= (0 if force else WAL_TRUNCATE_BYTES):
        return
    try:
        with _lock:
            _connect().execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchall()
    except (sqlite3.Error, OSError) as e:
        print(f"[LhbSeatStore] WAL checkpoint 失败: {e}")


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

    contractCount 只数真合约（空合约 = 品种级汇总行不算）。库不可用返回 []。
    一个品种理论上只属于一个交易所，万一代码相同交易所不同（极少见）也分开成两行。
    只读派生小表（lhb_seat_contract / _day / _member），不扫 lhb_seat 全表；这几张表由导入 / 删除 / 备份导入同事务维护。
    """
    try:
        with _lock:
            conn = _connect()
            rows = conn.execute(
                "SELECT c.product, c.exchange, SUM(c.contract <> ''), SUM(c.rows), MIN(c.start_date), MAX(c.end_date),"
                " (SELECT COUNT(*) FROM lhb_seat_day d WHERE d.product = c.product AND d.exchange = c.exchange),"
                " (SELECT COUNT(*) FROM lhb_seat_member m WHERE m.product = c.product AND m.exchange = c.exchange)"
                " FROM lhb_seat_contract c GROUP BY c.product, c.exchange ORDER BY c.product, c.exchange").fetchall()
        return [{"product": r[0], "exchange": r[1], "contractCount": r[2], "days": r[6], "start": r[4],
                 "end": r[5], "rows": r[3], "seatCount": r[7]} for r in rows]
    except (sqlite3.Error, OSError) as e:
        print(f"[LhbSeatStore] 读取概况失败: {e}")
        return []


def contracts_of(product, exchange=None):
    """某品种名下的合约明细：[{contract, days, start, end, rows}]，合约由新到旧。合约为空串（品种级行）排最后。
    读派生表 lhb_seat_contract，每个品种几十到上百行。"""
    sql = "SELECT contract, days, start_date, end_date, rows FROM lhb_seat_contract WHERE product = ?"
    args = [product]
    if exchange:
        sql += " AND exchange = ?"
        args.append(exchange)
    try:
        with _lock:
            rows = _connect().execute(sql, args).fetchall()
        out = [{"contract": r[0], "days": r[1], "start": r[2], "end": r[3], "rows": r[4]} for r in rows]
        named = sorted((x for x in out if x["contract"]), key=lambda x: x["contract"], reverse=True)
        return named + [x for x in out if not x["contract"]]
    except (sqlite3.Error, OSError) as e:
        print(f"[LhbSeatStore] 读取合约明细失败 {product}: {e}")
        return []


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


def rebuild_all_derived():
    """备份导入这类绕过本模块直接写 lhb_seat 的操作之后调用：全量重建派生表（一个事务）。失败只打印。"""
    try:
        with _lock:
            conn = _connect()
            with conn:
                rebuild_derived(conn)
    except (sqlite3.Error, OSError) as e:
        print(f"[LhbSeatStore] 重建派生表失败: {e}")


def ranking_options():
    """龙虎榜页面的筛选项：{dates: [有数据的交易日，新到旧], products: [{product, exchange, start, end}]}。

    products 按品种排序；库不可用返回空。只读派生表 lhb_seat_day / lhb_seat_contract，不扫 lhb_seat 全表。"""
    try:
        with _lock:
            conn = _connect()
            dates = [r[0] for r in conn.execute(
                "SELECT DISTINCT trade_date FROM lhb_seat_day ORDER BY trade_date DESC").fetchall()]
            prods = conn.execute(
                "SELECT product, exchange, MIN(start_date), MAX(end_date) FROM lhb_seat_contract"
                " GROUP BY product, exchange ORDER BY product, exchange").fetchall()
        return {"dates": dates,
                "products": [{"product": r[0], "exchange": r[1], "start": r[2], "end": r[3]} for r in prods]}
    except (sqlite3.Error, OSError) as e:
        print(f"[LhbSeatStore] 读取龙虎榜筛选项失败: {e}")
        return {"dates": [], "products": []}


def ranking(trade_date, product=None):
    """某个交易日的龙虎榜明细：一行 = 品种 x 合约 x 席位。

    product 为空 = 当天全部品种。排序：品种、汇总行（品种级）在前、合约，再按多头持仓降序、席位名。
    返回 dict 列表（键同 COLUMNS，net_position 按展示口径重算，另加 net_change）；库不可用返回 []。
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

    净持仓 = 多头持仓 - 空头持仓、净持仓变动 = 多头变动 - 空头变动：任一侧未上榜就无法得出，为 None
    （不直接用库里的 net_position：未上榜一侧被填成 0，算出来的净持仓不是真实值）。
    只改返回值，不动库里的数据（库里没有区分，也不需要重导 CSV）。"""
    for side in ("long", "short"):
        if not row[f"{side}_position"]:     # 0 或 None
            row[f"{side}_position"] = row[f"{side}_change"] = None
    lp, sp = row["long_position"], row["short_position"]
    lc, sc = row["long_change"], row["short_change"]
    row["net_position"] = None if lp is None or sp is None else lp - sp
    row["net_change"] = None if lc is None or sc is None else lc - sc
    return row


def remove_product(product, exchange=None):
    """删除某品种全部龙虎榜数据。返回删除的行数；失败抛 SeatStoreError。"""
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
                # 删的是整个品种（可能限定交易所）：派生表里该品种的行直接删，不用重算
                for t in ("lhb_seat_contract", "lhb_seat_day", "lhb_seat_member"):
                    conn.execute(f"DELETE FROM {t} WHERE product = ?" + (" AND exchange = ?" if exchange else ""), args)
    except (sqlite3.Error, OSError) as e:
        print(f"[LhbSeatStore] 删除失败 {product}: {e}")
        raise SeatStoreError(f"删除失败：{e}")
    _shrink_wal()
    return n
