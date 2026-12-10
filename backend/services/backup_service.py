"""数据整体导出 / 导入：把一台电脑上的用户数据打成一个 zip，在另一台电脑（或本机）上恢复。

导出包（zip）布局：
    manifest.json                    清单：应用版本、导出时间、格式版本、各数据库的表结构版本、包含的数据类别
    db/<名字>.db                     数据库快照（用 SQLite 的 VACUUM INTO 生成：运行中导出也是一致的、不含 -wal / -shm）
    review_files/<文件>              复盘导入的 Excel / CSV 原文件
    depth_files/store/<单元>.npz     行情库（体积大，导出时可选）

【导出什么】（BACKUP_DBS，按「换电脑后仍然有意义」筛选）
    settings.db        自选合约、交易设置、跟单参数
    copy_records.db    跟单记录
    copy_logs.db       跟单运行日志
    recent.db          最近使用
    backtest_config.db 回测各策略的参数设置（详情配置）
    review_trades.db   复盘解析缓存（可由 review_files 重新解析，带上只是省去重新解析）
    lhb_seat.db        龙虎榜席位历史数据（用户手动导入的 CSV，原文件不保留，丢了只能重新导入；导出时可单独取舍）
【不导出什么】
    credentials.db     密码用 Windows DPAPI 加密，只有「同一台电脑的同一个 Windows 用户」能解开，换机器无意义；
                       明文导出又不安全。所以不导出，到新电脑重新登录即可（界面会提示）。
    futures_lhb.db     旧版联网抓取的龙虎榜，已废弃（龙虎榜只依赖用户导入的 lhb_seat.db）；
                       旧导出包里带着它时，导入会直接忽略。
    日志文件 / 崩溃日志 / 交易日历缓存 / .ledger.json   可重新生成。

【导入】
    * 先校验：manifest 合法、格式版本不高于本程序、zip 内每个路径都在白名单目录内（防路径穿越 / zip 炸弹）；
    * 跟单运行中拒绝导入（会改配置 / 记录）；
    * 导入前自动把本机现有的小文件（数据库 + 复盘文件）备份成一个 zip，放在 backups/ 下，导错了可以手动恢复；
    * 冲突策略：merge（合并：两边都保留，重复的以导出包为准）或 replace（覆盖：用导出包替换本机数据）；
    * 数据库不是直接替换文件，而是 ATTACH 导出包里的快照后用 SQL 写进运行中的库——各 store 一直持有着连接，
      替换文件会让它们读到旧文件；用 SQL 写入则对运行中的程序是透明的、受锁保护的。
"""
import json
import os
import re
import shutil
import sqlite3
import tempfile
import threading
import time
import uuid
import zipfile

from backend.core import data_dirs, db
from backend.core import (backtest_config_store, backup_record_store, copy_trading, lhb_seat_store, log_store,
                          recent_store, record_store, review_store, settings_store)

FORMAT_VERSION = 1
APP_NAME = "futures-quantitative"
MANIFEST_NAME = "manifest.json"
BACKUP_DIRNAME = "backups"          # 导入前自动备份放这里（%LOCALAPPDATA%\futures-quantitative\backups）
BACKUPS_KEEP = 5                    # 只保留最近这么多个自动备份

# 导出的数据库：文件名 -> (store 模块, 中文名)
BACKUP_DBS = {
    "settings.db": (settings_store, "设置（自选合约 / 交易设置 / 跟单参数）"),
    "copy_records.db": (record_store, "跟单记录"),
    "copy_logs.db": (log_store, "跟单运行日志"),
    "recent.db": (recent_store, "最近使用"),
    "backtest_config.db": (backtest_config_store, "回测策略参数设置"),
    "review_trades.db": (review_store, "复盘解析缓存"),
    "lhb_seat.db": (lhb_seat_store, "龙虎榜席位历史数据（手动导入的 CSV，无法重新获取）"),
}
# 龙虎榜相关的库：导出时可单独取舍（默认带上）；导入只处理包里实际有的库，不带龙虎榜的包照常能导入
LHB_DBS = ("lhb_seat.db",)
# 已废弃的库：旧导出包里可能还带着，导入时直接忽略（不报错、不写入本机）
OBSOLETE_DBS = ("futures_lhb.db",)
# 明确不导出的数据库（写进 manifest，导入页据此提示）
EXCLUDED_DBS = {
    "credentials.db": "登录凭据（密码与本机 Windows 账户绑定，换电脑无法使用，请在新电脑重新登录）",
}

DB_DIR = "db"
REVIEW_DIR = "review_files"
DEPTH_DIR = "depth_files"
DEPTH_STORE_DIR = "depth_files/store"
REVIEW_EXTS = (".xlsx", ".xls", ".csv")

MAX_MANIFEST_BYTES = 1024 * 1024
MAX_MEMBER_BYTES = 2 * 1024 * 1024 * 1024        # 单个成员解压后的上限（行情 npz 单个远小于此）
MAX_TOTAL_BYTES = 64 * 1024 * 1024 * 1024        # 整个包解压后的上限
MAX_MEMBERS = 200000

MERGE, REPLACE = "merge", "replace"
MODES = (MERGE, REPLACE)


class BackupError(Exception):
    """导出 / 导入无法继续：message 直接展示给用户。"""


# ---------------------------------------------------------------------------
# 小工具
# ---------------------------------------------------------------------------
def app_version():
    """应用版本号（读 package.json 旁的 tauri.conf.json；读不到就是 unknown，不影响功能）。"""
    try:
        from backend import config
        for cand in (os.path.join(config.PROJECT_ROOT, "package.json"),
                     os.path.join(config.BASE_DIR, "package.json")):
            if os.path.isfile(cand):
                with open(cand, encoding="utf-8") as f:
                    return str(json.load(f).get("version", "unknown"))
    except (OSError, ValueError):
        pass
    return "unknown"


def backup_dir():
    return os.path.join(db.data_dir(), BACKUP_DIRNAME)


def _store_lock(store):
    return store._lock


def snapshot_db(store, dest):
    """把 store 当前的库做一份一致的快照到 dest（单个 .db 文件，不含 -wal / -shm）。

    用 VACUUM INTO：在持有该 store 的锁、且 WAL 模式的前提下，快照是事务一致的，运行中的程序不受影响。
    store 的库还没创建（从没用过）时，先让它创建（_connect 会跑建表 / 迁移）。"""
    with _store_lock(store):
        conn = store._connect()
        if os.path.exists(dest):
            os.remove(dest)
        conn.execute("VACUUM INTO ?", (dest,))


def _schema_version(path):
    conn = sqlite3.connect(path)
    try:
        return conn.execute("PRAGMA user_version").fetchone()[0]
    finally:
        conn.close()


def _list_review_files():
    root = data_dirs.review_dir()
    out = []
    if os.path.isdir(root):
        for name in sorted(os.listdir(root)):
            p = os.path.join(root, name)
            if os.path.isfile(p) and name.lower().endswith(REVIEW_EXTS) and not name.startswith(("~$", ".")):
                out.append((name, p))
    return out


def _list_depth_units():
    sdir = os.path.join(data_dirs.depth_dir(), "store")
    out = []
    if os.path.isdir(sdir):
        for name in sorted(os.listdir(sdir)):
            p = os.path.join(sdir, name)
            if os.path.isfile(p) and name.lower().endswith(".npz") and not name.startswith("."):
                out.append((name, p))
    return out


def estimate_export():
    """导出前给界面看的概况：各类数据的数量和大小（不真正打包）。"""
    review = _list_review_files()
    depth = _list_depth_units()
    dbs = []
    lhb = {"count": 0, "size": 0}
    for fname, (_store, label) in BACKUP_DBS.items():
        p = db.db_path(fname)
        size = os.path.getsize(p) if os.path.exists(p) else 0
        if fname in LHB_DBS:
            lhb["count"] += 1
            lhb["size"] += size
            continue            # 龙虎榜库单独成一项，不计入「设置与跟单数据」
        dbs.append({"name": fname, "label": label, "size": size})
    return {
        "databases": dbs,
        "lhb": lhb,
        "reviewFiles": {"count": len(review), "size": sum(os.path.getsize(p) for _n, p in review)},
        "depthFiles": {"count": len(depth), "size": sum(os.path.getsize(p) for _n, p in depth)},
        "excluded": [{"name": k, "reason": v} for k, v in EXCLUDED_DBS.items()],
    }


# ---------------------------------------------------------------------------
# 导出
# ---------------------------------------------------------------------------
def export_backup(dest_path, include_depth=False, progress=None, include_lhb=True, include_review=True):
    """把数据打成 zip 写到 dest_path（先写 .tmp 再原子改名，中途失败不会留下半个包）。返回 manifest 字典。

    include_lhb=False 时不导出龙虎榜数据（默认带上）；include_review=False 时不导出复盘原文件（默认带上）。
    progress(done, total, label)：可选进度回调。"""
    review = _list_review_files() if include_review else []
    depth = _list_depth_units() if include_depth else []
    dbs = {k: v for k, v in BACKUP_DBS.items() if include_lhb or k not in LHB_DBS}
    total = len(dbs) + len(review) + len(depth)
    done = 0

    def tick(label):
        nonlocal done
        done += 1
        if progress:
            progress(done, total, label)

    tmp_dir = tempfile.mkdtemp(prefix="backup_export_")
    tmp_zip = dest_path + ".tmp"
    try:
        os.makedirs(os.path.dirname(os.path.abspath(dest_path)), exist_ok=True)
        manifest = {
            "app": APP_NAME, "formatVersion": FORMAT_VERSION, "appVersion": app_version(),
            "exportedAt": time.strftime("%Y-%m-%d %H:%M:%S"), "includesDepth": bool(include_depth),
            "includesLhb": bool(include_lhb), "includesReview": bool(include_review),
            "databases": {}, "excluded": dict(EXCLUDED_DBS),
            "counts": {"reviewFiles": len(review), "depthFiles": len(depth)},
        }
        with zipfile.ZipFile(tmp_zip, "w", zipfile.ZIP_DEFLATED) as zf:
            for fname, (store, label) in dbs.items():
                snap = os.path.join(tmp_dir, fname)
                snapshot_db(store, snap)
                manifest["databases"][fname] = {"label": label, "schemaVersion": _schema_version(snap),
                                                "size": os.path.getsize(snap)}
                zf.write(snap, f"{DB_DIR}/{fname}")
                tick(fname)
            for name, path in review:
                zf.write(path, f"{REVIEW_DIR}/{name}")
                tick(name)
            # npz 本身已经是压缩格式，再压一遍只会白白耗时：行情用「仅存储」
            for name, path in depth:
                zf.write(path, f"{DEPTH_STORE_DIR}/{name}", compress_type=zipfile.ZIP_STORED)
                tick(name)
            zf.writestr(MANIFEST_NAME, json.dumps(manifest, ensure_ascii=False, indent=2))
        os.replace(tmp_zip, dest_path)
        return manifest
    except BaseException:
        try:
            os.remove(tmp_zip)
        except OSError:
            pass
        raise
    finally:
        shutil.rmtree(tmp_dir, ignore_errors=True)


# ---------------------------------------------------------------------------
# 导入：校验
# ---------------------------------------------------------------------------
_SAFE_MEMBER = re.compile(
    r"^(manifest\.json"
    r"|db/[A-Za-z0-9_.\-]+\.db"
    r"|review_files/[^/\\]+"
    r"|depth_files/store/[^/\\]+\.npz)$")


def _check_member_name(name):
    """zip 成员路径必须落在白名单布局内：不允许绝对路径、盘符、.. 、反斜杠、多余层级（防路径穿越）。"""
    if (name.startswith("/") or "\\" in name or ":" in name or ".." in name.split("/")
            or not _SAFE_MEMBER.match(name)):
        raise BackupError(f"导出包里有不认识的内容（{name[:80]}），已拒绝导入")


def read_manifest(zip_path):
    """读取并校验导出包的清单。返回 manifest 字典；包不合法抛 BackupError（带给用户看的原因）。"""
    if not zipfile.is_zipfile(zip_path):
        raise BackupError("这不是有效的导出包（不是 zip 文件，或文件已损坏）")
    try:
        with zipfile.ZipFile(zip_path) as zf:
            infos = zf.infolist()
            if len(infos) > MAX_MEMBERS:
                raise BackupError("导出包里的文件数量异常，已拒绝导入")
            total = 0
            for info in infos:
                if info.is_dir():
                    continue
                _check_member_name(info.filename)
                if info.file_size > MAX_MEMBER_BYTES:
                    raise BackupError(f"导出包里的文件过大（{info.filename}），已拒绝导入")
                total += info.file_size
            if total > MAX_TOTAL_BYTES:
                raise BackupError("导出包解压后体积异常，已拒绝导入")
            try:
                mi = zf.getinfo(MANIFEST_NAME)
            except KeyError:
                raise BackupError("这不是本软件的导出包（缺少 manifest.json）")
            if mi.file_size > MAX_MANIFEST_BYTES:
                raise BackupError("导出包清单异常，已拒绝导入")
            manifest = json.loads(zf.read(MANIFEST_NAME).decode("utf-8"))
    except (zipfile.BadZipFile, OSError, ValueError, UnicodeDecodeError) as e:
        raise BackupError(f"导出包无法读取：{e}")
    if not isinstance(manifest, dict) or manifest.get("app") != APP_NAME:
        raise BackupError("这不是本软件的导出包")
    fv = manifest.get("formatVersion")
    if not isinstance(fv, int) or fv < 1:
        raise BackupError("导出包的格式版本无效")
    if fv > FORMAT_VERSION:
        raise BackupError(f"导出包来自更新版本的软件（格式 v{fv}），请先升级本软件再导入")
    dbs = manifest.get("databases")
    if not isinstance(dbs, dict):
        raise BackupError("导出包清单缺少数据库信息")
    # 旧包里带着已废弃的库（如联网抓取的 futures_lhb.db）：从清单里剔除，后面的校验 / 导入都当它不存在
    dbs = {k: v for k, v in dbs.items() if k not in OBSOLETE_DBS}
    manifest["databases"] = dbs
    names = {i.filename for i in infos}
    for fname, info in dbs.items():
        if fname not in BACKUP_DBS:
            raise BackupError(f"导出包里有不认识的数据库：{fname}")
        if f"{DB_DIR}/{fname}" not in names:
            raise BackupError(f"导出包缺少数据库文件：{fname}")
        store = BACKUP_DBS[fname][0]
        sv = info.get("schemaVersion") if isinstance(info, dict) else None
        if not isinstance(sv, int) or sv < 0:
            raise BackupError(f"导出包里 {fname} 的表结构版本无效")
        if sv > len(store.MIGRATIONS):
            raise BackupError(f"导出包里 {fname} 来自更新版本的软件，请先升级本软件再导入")
    return manifest


def describe_package(zip_path):
    """导入前给界面看的概况（不改任何数据）：manifest + 各类数据数量 + 与本机的重叠情况。"""
    manifest = read_manifest(zip_path)
    with zipfile.ZipFile(zip_path) as zf:
        names = zf.namelist()
    review = [n[len(REVIEW_DIR) + 1:] for n in names if n.startswith(REVIEW_DIR + "/")]
    local_review = {n for n, _p in _list_review_files()}
    return {
        "manifest": manifest,
        "reviewFiles": {"count": len(review), "overlap": len([n for n in review if n in local_review])},
        "includesLhb": _manifest_has_lhb(manifest),
        "depthFiles": {"count": len([n for n in names if n.startswith(DEPTH_STORE_DIR + "/")])},
        "running": bool(copy_trading.engine.running),
    }

# ---------------------------------------------------------------------------
# 导入：自动备份
# ---------------------------------------------------------------------------
def auto_backup_before_import():
    """导入前把本机现有的小文件（各数据库 + 复盘文件，不含行情）备份成一个 zip，返回备份路径。

    备份失败就抛 BackupError：宁可不导入，也不能在没有退路的情况下改动本机数据。"""
    folder = backup_dir()
    try:
        os.makedirs(folder, exist_ok=True)
        path = os.path.join(folder, f"导入前自动备份_{time.strftime('%Y%m%d_%H%M%S')}.zip")
        i = 2
        while os.path.exists(path):
            path = os.path.join(folder, f"导入前自动备份_{time.strftime('%Y%m%d_%H%M%S')}_{i}.zip")
            i += 1
        export_backup(path, include_depth=False)
    except Exception as e:  # noqa: BLE001
        raise BackupError(f"导入前自动备份失败，已取消导入（本机数据未改动）：{e}")
    _prune_backups(folder)
    return path


def _prune_backups(folder):
    try:
        files = sorted((f for f in os.listdir(folder) if f.startswith("导入前自动备份_") and f.endswith(".zip")))
        for old in files[:max(0, len(files) - BACKUPS_KEEP)]:
            os.remove(os.path.join(folder, old))
    except OSError:
        pass


# ---------------------------------------------------------------------------
# 导入：数据库合并 / 覆盖
# ---------------------------------------------------------------------------
# 每个库、每张表的合并规则。merge：两边都保留，主键冲突时以导出包为准；replace：先清空本机表，再写入导出包的内容。
# 带自增 id 的表（copy_records / run_logs）不能按 id 合并（两台电脑的 id 会撞车），所以不带 id 写入，由本机重新分配，
# 并用「内容相同」去重，保证同一个包重复导入不会让记录翻倍。
def _cols(conn, schema, table):
    return [r[1] for r in conn.execute(f"PRAGMA {schema}.table_info({table})")]


def _merge_keyed(conn, table, replace):
    """主键表：replace=True 先清空；然后 INSERT OR REPLACE（导出包的行覆盖同主键的本机行，本机独有的行保留）。"""
    cols = [c for c in _cols(conn, "imp", table) if c in set(_cols(conn, "main", table))]
    if not cols:
        return 0
    col_sql = ", ".join(cols)
    if replace:
        conn.execute(f"DELETE FROM main.{table}")
    cur = conn.execute(f"INSERT OR REPLACE INTO main.{table} ({col_sql}) SELECT {col_sql} FROM imp.{table}")
    return cur.rowcount


def _merge_autoinc(conn, table, key_cols, replace):
    """自增 id 表：不带 id 写入；已有「内容完全相同」的行就不重复写（同一个包导入两次不会翻倍）。"""
    local = set(_cols(conn, "main", table))
    cols = [c for c in _cols(conn, "imp", table) if c in local and c != "id"]
    if replace:
        conn.execute(f"DELETE FROM main.{table}")
    col_sql = ", ".join(cols)
    # 去重只比两边都有的列：旧版导出包没有后加的列（如 run_logs 的 broker / username），比较它们会报「没有这一列」
    same = " AND ".join(f"m.{c} IS i.{c}" for c in key_cols if c in cols)
    cur = conn.execute(
        f"INSERT INTO main.{table} ({col_sql}) SELECT {', '.join('i.' + c for c in cols)} FROM imp.{table} i "
        f"WHERE NOT EXISTS (SELECT 1 FROM main.{table} m WHERE {same}) ORDER BY i.id")
    return cur.rowcount


# 库文件名 -> [(表名, 处理函数, 参数)]
_PLAN = {
    "settings.db": [("settings", "keyed")],
    "recent.db": [("recent_items", "keyed")],
    "backtest_config.db": [("strategy_configs", "keyed")],
    "review_trades.db": [("review_files", "keyed"), ("review_trades", "keyed")],
    "lhb_seat.db": [("lhb_seat", "keyed")],
    "copy_records.db": [("copy_records", "autoinc",
                         ("ts", "day", "broker", "username", "symbol", "src_action", "src_volume", "src_price",
                          "action", "volume", "price", "status", "message", "vt_orderids"))],
    "copy_logs.db": [("run_logs", "autoinc", ("ts", "level", "msg", "broker", "username"))],
}


def _upgrade_snapshot(fname, snap_path):
    """旧版导出包里的库快照可能还是旧的存储口径：合并前把它规整成当前口径，否则旧写法会被原样写回本机库。

    目前只有龙虎榜席位库有口径变化（v2：郑商所 3 位合约补成 4 位、汇总占位合约归一）。
    快照是从导出包解压出来的临时文件，就地改它不影响任何用户数据。"""
    if fname != "lhb_seat.db":
        return
    version = _schema_version(snap_path)
    if version is None or version >= 2:
        return
    conn = sqlite3.connect(snap_path)
    try:
        with conn:
            if conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='lhb_seat'").fetchone():
                lhb_seat_store.normalize_legacy(conn)
    finally:
        conn.close()


def _import_one_db(fname, snap_path, mode):
    """把导出包里的一个库快照写进运行中的本机库（SQL 方式，不替换文件）。返回写入的行数 {表: 行数}。

    整个库在一个事务里：中途出错整体回滚，本机库保持导入前的样子。"""
    store = BACKUP_DBS[fname][0]
    replace = mode == REPLACE
    counts = {}
    _upgrade_snapshot(fname, snap_path)
    with _store_lock(store):
        conn = store._connect()
        conn.execute("ATTACH DATABASE ? AS imp", (snap_path,))
        try:
            old = conn.isolation_level
            conn.isolation_level = None
            try:
                conn.execute("BEGIN IMMEDIATE")
                try:
                    for entry in _PLAN[fname]:
                        table, kind = entry[0], entry[1]
                        if not conn.execute("SELECT 1 FROM imp.sqlite_master WHERE type='table' AND name=?",
                                            (table,)).fetchone():
                            continue
                        if kind == "keyed":
                            counts[table] = _merge_keyed(conn, table, replace)
                        else:
                            counts[table] = _merge_autoinc(conn, table, entry[2], replace)
                    conn.execute("COMMIT")
                except BaseException:
                    if conn.in_transaction:
                        conn.execute("ROLLBACK")
                    raise
            finally:
                conn.isolation_level = old
        finally:
            conn.execute("DETACH DATABASE imp")
            # 绕过了 store 的写入接口直接改表：store 若维护着派生数据（如龙虎榜的汇总小表），必须在这里重建
            rebuild = getattr(store, "rebuild_all_derived", None)
            if rebuild:
                rebuild()
    return counts

# ---------------------------------------------------------------------------
# 导入：文件（复盘原文件 / 行情库）
# ---------------------------------------------------------------------------
def _extract(zf, member, dest):
    """把一个成员流式解压到 dest（先写 .tmp 再改名，中途失败不留半个文件），并校验写出的字节数 = 声明的大小。"""
    os.makedirs(os.path.dirname(dest), exist_ok=True)
    tmp = dest + ".tmp"
    size = 0
    try:
        with zf.open(member) as src, open(tmp, "wb") as out:
            while True:
                chunk = src.read(1024 * 1024)
                if not chunk:
                    break
                size += len(chunk)
                if size > MAX_MEMBER_BYTES:
                    raise BackupError(f"导出包里的文件过大（{member.filename}），已中止导入")
                out.write(chunk)
        if size != member.file_size:
            raise BackupError(f"导出包里的文件不完整（{member.filename}）")
        os.replace(tmp, dest)
    except BaseException:
        try:
            os.remove(tmp)
        except OSError:
            pass
        raise


def _import_files(zf, prefix, target_dir, mode, progress, stats, label):
    """把包里 prefix/ 下的文件放进 target_dir。

    merge：本机已有同名文件就保留本机的（行情 npz / 复盘文件同名即同一份数据，不重复覆盖）；
    replace：先收集再整体写入，同名覆盖；包里没有的本机文件保持不动——文件类数据体积大、
            删除不可恢复，覆盖模式只对「数据库」做整表替换，文件一律不删。"""
    members = [i for i in zf.infolist() if not i.is_dir() and i.filename.startswith(prefix + "/")]
    for info in members:
        rel = info.filename[len(prefix) + 1:]
        dest = os.path.join(target_dir, *rel.split("/"))
        if os.path.exists(dest) and mode == MERGE:
            stats[label + "Skipped"] += 1
        else:
            _extract(zf, info, dest)
            stats[label + "Written"] += 1
        progress(label)


def _refresh_runtime_state():
    """导入完成后让运行中的程序读到新数据：丢弃进程内缓存、让引擎重新载入配置 / 记录 / 日志。"""
    from backend.services import kline_store, review_service, symbol_migration, tick_store
    tick_store.reset_state()                       # 行情台账：下次访问时与目录对账、自动补全新增的 npz
    try:
        # 旧备份里的郑商所行情还是 3 位合约（MA701），导入后统一成 4 位，和龙虎榜库一致
        symbol_migration.run(data_dirs.depth_dir())
    except Exception as e:  # noqa: BLE001 规范化失败不能让整个导入报错
        print(f"[Backup] 合约代码规范化失败：{e}")
    try:
        kline_store.clear_cache()
    except Exception:  # noqa: BLE001
        pass
    review_service._PARSED_CACHE.clear()
    review_service._REVIEW_ALL_CACHE.update(sig=None, id=None, warnings=[], skipped=[], fileCount=0)
    review_service.REVIEW_CACHE.clear()
    eng = copy_trading.engine
    eng.load_saved_config()                        # 未运行时才生效（导入时本来就要求未运行）
    eng.load_saved_logs(purge=False)               # 只重新载入：清理是启动时的事，不能顺手删掉刚导入的日志
    eng.load_saved_records()


# ---------------------------------------------------------------------------
# 导入：主流程
# ---------------------------------------------------------------------------
_import_lock = threading.Lock()      # 同一时刻只允许一个导入；也和导入前备份、写库互斥


def import_backup(zip_path, mode=MERGE, progress=None):
    """把导出包导入本机。返回结果字典（给界面展示）；任何校验 / 备份失败抛 BackupError，且本机数据未被改动。

    步骤：校验包 -> 拒绝跟单运行中 -> 导入前自动备份 -> 文件（复盘 / 行情）-> 各数据库 -> 刷新缓存。
    数据库是整库事务（失败整体回滚）；文件逐个原子写入（失败时已写入的文件保留，它们是同名即同数据，无害）。"""
    if mode not in MODES:
        raise BackupError("导入方式无效")
    if not _import_lock.acquire(blocking=False):
        raise BackupError("已有一个导入正在进行，请等它完成")
    try:
        manifest = read_manifest(zip_path)
        if copy_trading.engine.running:
            raise BackupError("跟单正在运行，请先停止跟单再导入（导入会改动跟单配置和记录）")
        report = lambda d, t, label: progress(d, t, label) if progress else None   # noqa: E731

        with zipfile.ZipFile(zip_path) as zf:
            names = zf.namelist()
            n_review = len([n for n in names if n.startswith(REVIEW_DIR + "/") and not n.endswith("/")])
            n_depth = len([n for n in names if n.startswith(DEPTH_STORE_DIR + "/") and not n.endswith("/")])
            total = 1 + n_review + n_depth + len(manifest["databases"]) + 1
            state = {"done": 0}

            def tick(label):
                state["done"] += 1
                report(state["done"], total, label)

            backup_path = auto_backup_before_import()
            tick("已备份本机现有数据")

            stats = {"reviewWritten": 0, "reviewSkipped": 0, "depthWritten": 0, "depthSkipped": 0}
            _import_files(zf, REVIEW_DIR, data_dirs.review_dir(), mode, lambda _l: tick("复盘文件"), stats, "review")
            _import_files(zf, DEPTH_STORE_DIR, os.path.join(data_dirs.depth_dir(), "store"), mode,
                          lambda _l: tick("行情数据"), stats, "depth")

            tmp_dir = tempfile.mkdtemp(prefix="backup_import_")
            db_counts = {}
            try:
                for fname in manifest["databases"]:
                    snap = os.path.join(tmp_dir, fname)
                    _extract(zf, zf.getinfo(f"{DB_DIR}/{fname}"), snap)
                    db_counts[fname] = _import_one_db(fname, snap, mode)
                    tick(fname)
            finally:
                shutil.rmtree(tmp_dir, ignore_errors=True)

        _refresh_runtime_state()
        tick("刷新缓存")
        result = {"mode": mode, "backupPath": backup_path, "manifest": manifest, "files": stats, "databases": db_counts,
                  "credentialsNotice": EXCLUDED_DBS["credentials.db"]}
        result["summary"] = import_summary(result)
        return result
    finally:
        _import_lock.release()

# ---------------------------------------------------------------------------
# 后台任务：导出 / 导入都可能要几十秒（行情几百 MB），接口立即返回 taskId，前端轮询进度
# ---------------------------------------------------------------------------
_TASKS = {}                    # taskId -> dict
_TASKS_LOCK = threading.Lock()
_TASKS_KEEP = 10               # 只保留最近的任务记录（导出任务的临时 zip 会随之清理）


def _task_dir():
    return os.path.join(tempfile.gettempdir(), "futures_quantitative_backup")


def _prune_tasks():
    """调用方须持有 _TASKS_LOCK。结束的任务只留最近 _TASKS_KEEP 个；被淘汰的导出任务顺手删掉它的临时 zip。"""
    finished = [k for k, v in _TASKS.items() if v["status"] != "running"]
    for k in finished[:max(0, len(finished) - _TASKS_KEEP)]:
        old = _TASKS.pop(k, None)
        if old and old.get("path"):
            try:
                os.remove(old["path"])
            except OSError:
                pass


def _new_task(kind, **extra):
    task = {"id": uuid.uuid4().hex, "kind": kind, "status": "running", "done": 0, "total": 0, "current": "",
            "message": "", "result": None, "startedAt": time.time(), **extra}
    with _TASKS_LOCK:
        _prune_tasks()
        _TASKS[task["id"]] = task
    return task


def has_running_task():
    with _TASKS_LOCK:
        return any(t["status"] == "running" for t in _TASKS.values())


def get_task(task_id):
    with _TASKS_LOCK:
        return _TASKS.get(task_id or "")


def public_task(task):
    """给接口返回的任务视图（不暴露服务器上的临时文件路径）。"""
    return {k: v for k, v in task.items() if k != "path"}


def start_export_task(include_depth, include_lhb=True, include_review=True):
    """后台导出：先打包到临时 zip，完成后前端用 taskId 下载。返回任务。"""
    os.makedirs(_task_dir(), exist_ok=True)
    name = f"futures-quantitative-backup_{time.strftime('%Y%m%d_%H%M%S')}.zip"
    task = _new_task("export", includeDepth=bool(include_depth), includeLhb=bool(include_lhb),
                     includeReview=bool(include_review), fileName=name,
                     path=os.path.join(_task_dir(), f"{uuid.uuid4().hex}.zip"))

    def on_progress(done, total, label):
        task["done"], task["total"], task["current"] = done, total, label

    def run():
        try:
            manifest = export_backup(task["path"], include_depth=include_depth, progress=on_progress,
                                     include_lhb=include_lhb, include_review=include_review)
            task["result"] = {"manifest": manifest, "size": os.path.getsize(task["path"])}
            task["status"] = "done"
        except Exception as e:  # noqa: BLE001
            print(f"[Backup] 导出失败: {e}")
            task["status"], task["message"] = "error", f"导出失败：{e}"

    threading.Thread(target=run, name=f"backup-export-{task['id'][:6]}", daemon=True).start()
    return task


def _manifest_has_lhb(manifest):
    """导出包里是否带龙虎榜库（以实际包含的库为准，旧版没有 includesLhb 字段的包也能判断）。"""
    return any(k in LHB_DBS for k in (manifest.get("databases") or {}))


def import_summary(result):
    """导入结果的一句话摘要（界面「导入完成」提示和导入记录表共用）。"""
    f = result["files"]
    text = f"复盘文件新增 {f['reviewWritten']} 个" + (f"、跳过已有 {f['reviewSkipped']} 个" if f["reviewSkipped"] else "")
    if result["manifest"].get("includesDepth"):
        text += f"；行情数据新增 {f['depthWritten']} 份" + (f"、跳过已有 {f['depthSkipped']} 份" if f["depthSkipped"] else "")
    return text


def _record_import(task, original_name, mode):
    """把一次导入（成功或失败）写进导入记录库；记录失败不影响导入本身（store 内部只打印）。"""
    ok = task["status"] == "done"
    result = task.get("result") or {}
    manifest = result.get("manifest") or {}
    detail = {}
    if ok:
        detail = {"exportedAt": manifest.get("exportedAt", ""), "appVersion": manifest.get("appVersion", ""),
                  "includesDepth": bool(manifest.get("includesDepth")),
                  "includesLhb": _manifest_has_lhb(manifest), "files": result.get("files", {})}
    backup_record_store.add(
        started_at=task["startedAt"], finished_at=time.time(), file_name=original_name, mode=mode,
        status=backup_record_store.STATUS_DONE if ok else backup_record_store.STATUS_ERROR,
        summary=import_summary(result) if ok else task.get("message", ""),
        backup_path=result.get("backupPath", "") if ok else "", detail=detail)


def start_import_task(zip_path, mode, original_name):
    """后台导入：zip_path 是上传后保存的临时文件，任务结束（成功或失败）后删除。返回任务。"""
    task = _new_task("import", mode=mode, originalName=original_name)

    def on_progress(done, total, label):
        task["done"], task["total"], task["current"] = done, total, label

    def run():
        try:
            task["result"] = import_backup(zip_path, mode=mode, progress=on_progress)
            task["status"] = "done"
        except BackupError as e:
            task["status"], task["message"] = "error", str(e)
        except Exception as e:  # noqa: BLE001
            print(f"[Backup] 导入失败: {e}")
            task["status"], task["message"] = "error", f"导入失败：{e}"
        finally:
            try:
                os.remove(zip_path)
            except OSError:
                pass
            _record_import(task, original_name, mode)

    threading.Thread(target=run, name=f"backup-import-{task['id'][:6]}", daemon=True).start()
    return task


def save_upload_to_temp(file_storage):
    """把上传的导出包流式写到临时文件（不整体读入内存），返回路径；调用方负责删除。"""
    os.makedirs(_task_dir(), exist_ok=True)
    fd, path = tempfile.mkstemp(prefix="upload_", suffix=".zip", dir=_task_dir())
    try:
        with os.fdopen(fd, "wb") as out:
            shutil.copyfileobj(file_storage.stream, out, length=1024 * 1024)
    except BaseException:
        try:
            os.remove(path)
        except OSError:
            pass
        raise
    return path


def cleanup_stale_temp(max_age_seconds=24 * 3600):
    """启动时清理上次运行遗留的临时文件（崩溃 / 强退时没来得及删的上传包和导出包）。"""
    folder = _task_dir()
    now = time.time()
    try:
        for name in os.listdir(folder):
            p = os.path.join(folder, name)
            if os.path.isfile(p) and now - os.path.getmtime(p) > max_age_seconds:
                os.remove(p)
    except OSError:
        pass