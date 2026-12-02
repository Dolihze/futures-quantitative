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
    review_trades.db   复盘解析缓存（可由 review_files 重新解析，带上只是省去重新解析）
【不导出什么】
    credentials.db     密码用 Windows DPAPI 加密，只有「同一台电脑的同一个 Windows 用户」能解开，换机器无意义；
                       明文导出又不安全。所以不导出，到新电脑重新登录即可（界面会提示）。
    copy_rounds.db     未结束的反网格轮次：它对应的是「当前账户里真实存在的仓位」，是运行态不是历史数据；
                       搬到别的电脑 / 别的时间点恢复会去「接管」不存在或已变化的仓位，有害无益。
    日志文件 / 崩溃日志 / 交易日历缓存 / .ledger.json   可重新生成。

【导入】
    * 先校验：manifest 合法、格式版本不高于本程序、zip 内每个路径都在白名单目录内（防路径穿越 / zip 炸弹）；
    * 跟单运行中拒绝导入（会改配置 / 记录，轮次对应着真实仓位）；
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
from backend.core import (copy_trading, log_store, recent_store, record_store, review_store, settings_store)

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
    "review_trades.db": (review_store, "复盘解析缓存"),
}
# 明确不导出的数据库（写进 manifest，导入页据此提示）
EXCLUDED_DBS = {
    "credentials.db": "登录凭据（密码与本机 Windows 账户绑定，换电脑无法使用，请在新电脑重新登录）",
    "copy_rounds.db": "未结束的反网格轮次（对应账户里真实的仓位，属于运行状态）",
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
    for fname, (_store, label) in BACKUP_DBS.items():
        p = db.db_path(fname)
        dbs.append({"name": fname, "label": label, "size": os.path.getsize(p) if os.path.exists(p) else 0})
    return {
        "databases": dbs,
        "reviewFiles": {"count": len(review), "size": sum(os.path.getsize(p) for _n, p in review)},
        "depthFiles": {"count": len(depth), "size": sum(os.path.getsize(p) for _n, p in depth)},
        "excluded": [{"name": k, "reason": v} for k, v in EXCLUDED_DBS.items()],
    }


# ---------------------------------------------------------------------------
# 导出
# ---------------------------------------------------------------------------
def export_backup(dest_path, include_depth=False, progress=None):
    """把数据打成 zip 写到 dest_path（先写 .tmp 再原子改名，中途失败不会留下半个包）。返回 manifest 字典。

    progress(done, total, label)：可选进度回调。"""
    review = _list_review_files()
    depth = _list_depth_units() if include_depth else []
    total = len(BACKUP_DBS) + len(review) + len(depth)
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
            "databases": {}, "excluded": dict(EXCLUDED_DBS),
            "counts": {"reviewFiles": len(review), "depthFiles": len(depth)},
        }
        with zipfile.ZipFile(tmp_zip, "w", zipfile.ZIP_DEFLATED) as zf:
            for fname, (store, label) in BACKUP_DBS.items():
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
