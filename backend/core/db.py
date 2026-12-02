"""本地 SQLite 的统一底座：路径、连接、PRAGMA、表结构版本迁移。

为什么要有它：log_store / round_store / recent_store / review_store / credential_store 以前各自复制了一份
「算路径 -> 建连接 -> 路径变了就重连 -> 建表」的代码，而且都没开 WAL、没有统一的升级机制。
现在这些公共动作集中在这里，各 store 只负责自己的表结构和读写。

约定（各 store 保持不变的部分）：
  * 每个 store 仍持有自己的模块级 _lock / _conn / _conn_path，并通过 open_connection() 取得连接；
  * 路径随 LOCALAPPDATA 变化（测试会改它），变化后重连；
  * 表结构版本记在 PRAGMA user_version，升级步骤按顺序写成 migrations 列表。

连接参数说明：
  * journal_mode=WAL：写入不再每次都等整库落盘，读写互不阻塞；对每条跟单日志都要提交一次的场景明显更快；
  * synchronous=NORMAL：WAL 模式下的推荐值，断电最多丢最后几次提交，但数据库不会损坏；
  * busy_timeout：别的连接占着库时先等一会儿，而不是立刻报 database is locked。
"""
import os
import sqlite3

APP_DIRNAME = "futures-quantitative"
BUSY_TIMEOUT_MS = 5000


def data_dir():
    """应用数据目录：%LOCALAPPDATA%\\futures-quantitative（非 Windows 回退到 ~/.local/share）。"""
    base = os.environ.get("LOCALAPPDATA") or os.path.join(os.path.expanduser("~"), ".local", "share")
    return os.path.join(base, APP_DIRNAME)


def db_path(filename):
    return os.path.join(data_dir(), filename)


def close_quietly(conn):
    """关闭连接，已经坏了 / 已关闭也不抛。"""
    if conn is None:
        return
    try:
        conn.close()
    except sqlite3.Error:
        pass


def migrate(conn, migrations):
    """按 PRAGMA user_version 依次执行升级步骤。

    migrations 是函数列表，第 i 个函数把库从版本 i 升到 i+1，参数是 conn。
    每一步在自己的事务里执行：成功才把 user_version 写成新值，失败则回滚、保持原版本，下次启动重试。
    已经是最新版本的库什么都不做。库的版本比代码还新（用了更新版软件后又降级）时不动它。
    """
    version = conn.execute("PRAGMA user_version").fetchone()[0]
    for target in range(version + 1, len(migrations) + 1):
        try:
            conn.execute("BEGIN IMMEDIATE")
            migrations[target - 1](conn)
            conn.execute(f"PRAGMA user_version = {int(target)}")
            conn.execute("COMMIT")
        except BaseException:
            if conn.in_transaction:
                conn.execute("ROLLBACK")
            raise


def open_connection(filename, migrations, current=None, current_path=None, after_migrate=None):
    """取得 filename 对应数据库的连接。

    current / current_path 是调用方缓存的旧连接及其路径：路径没变直接复用，变了先关掉旧的再新建。
    返回 (conn, path)，调用方把它们存回自己的 _conn / _conn_path。调用方须持有自己的锁。

    after_migrate(conn) 在表结构升级完成之后调用（例如导入旧版文件）；它抛异常时连接会被关闭并向上抛出。
    """
    path = db_path(filename)
    if current is not None and current_path == path:
        return current, path
    close_quietly(current)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    conn = sqlite3.connect(path, check_same_thread=False, timeout=BUSY_TIMEOUT_MS / 1000)
    try:
        conn.execute(f"PRAGMA busy_timeout = {BUSY_TIMEOUT_MS}")
        conn.execute("PRAGMA journal_mode = WAL")
        conn.execute("PRAGMA synchronous = NORMAL")
        conn.commit()
        _migrate_with_explicit_tx(conn, migrations)
        if after_migrate is not None:
            after_migrate(conn)
    except BaseException:
        close_quietly(conn)
        raise
    return conn, path


def _migrate_with_explicit_tx(conn, migrations):
    """在默认的隐式事务模式下安全地执行 migrate()（先把 isolation_level 临时切成手动控制）。"""
    old = conn.isolation_level
    conn.isolation_level = None
    try:
        migrate(conn, migrations)
    finally:
        conn.isolation_level = old
