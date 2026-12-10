"""各策略「参数设置」（详情配置）的本地数据库（SQLite）。

用户在回测详情页的「参数设置」里改的取值（策略 options，如 {"min_score": 2}）按策略 id 入库，
下次打开该策略的详情页自动带出。每个策略一行，保存即覆盖。
写进 %LOCALAPPDATA%\\futures-quantitative\\backtest_config.db（与其它数据库同目录），参与整体导出 / 导入。

原则同 recent_store：这只是辅助体验，任何数据库错误都只打印，绝不向外抛，不能影响回测本身。
读失败返回 None / {}，写失败返回 False。
"""
import json
import sqlite3
import threading
import time

from backend.core import db

DB_FILENAME = "backtest_config.db"
MAX_VALUE_BYTES = 16 * 1024      # 单个策略配置序列化后的上限，防异常数据撑大数据库

_lock = threading.Lock()
_conn = None
_conn_path = None


def db_path():
    return db.db_path(DB_FILENAME)


def _v1(conn):
    conn.execute(
        "CREATE TABLE IF NOT EXISTS strategy_configs ("
        " strategy_id TEXT PRIMARY KEY,"
        " options TEXT NOT NULL,"        # JSON 对象文本
        " updated REAL NOT NULL)"
    )


MIGRATIONS = [_v1]


def _connect():
    """取得（必要时建立）连接。调用方须持有 _lock。路径变化（如测试改了 LOCALAPPDATA）时重连。"""
    global _conn, _conn_path
    _conn, _conn_path = db.open_connection(DB_FILENAME, MIGRATIONS, _conn, _conn_path)
    return _conn


def _loads(blob, strategy_id):
    try:
        value = json.loads(blob)
    except ValueError as e:
        print(f"[BacktestConfig] {strategy_id} 的配置已损坏，当作没有: {e}")
        return None
    return value if isinstance(value, dict) else None


def get(strategy_id):
    """某策略已保存的配置 dict；没保存过、数据损坏或数据库不可用返回 None。"""
    try:
        with _lock:
            row = _connect().execute(
                "SELECT options FROM strategy_configs WHERE strategy_id = ?", (strategy_id,)).fetchone()
    except (sqlite3.Error, OSError) as e:
        print(f"[BacktestConfig] 读取失败 {strategy_id}: {e}")
        return None
    return None if row is None else _loads(row[0], strategy_id)


def get_all():
    """全部策略已保存的配置 {strategy_id: options}。失败返回 {}。"""
    try:
        with _lock:
            rows = _connect().execute("SELECT strategy_id, options FROM strategy_configs").fetchall()
    except (sqlite3.Error, OSError) as e:
        print(f"[BacktestConfig] 读取失败: {e}")
        return {}
    out = {}
    for sid, blob in rows:
        value = _loads(blob, sid)
        if value is not None:
            out[sid] = value
    return out


def save(strategy_id, options):
    """保存（覆盖）某策略的配置。成功返回 True；无法序列化 / 太大 / 数据库出错返回 False（只打印）。"""
    strategy_id = str(strategy_id or "").strip()
    if not strategy_id or not isinstance(options, dict):
        return False
    try:
        blob = json.dumps(options, ensure_ascii=False, sort_keys=True)
    except (TypeError, ValueError) as e:
        print(f"[BacktestConfig] {strategy_id} 的配置无法序列化: {e}")
        return False
    if len(blob.encode("utf-8")) > MAX_VALUE_BYTES:
        print(f"[BacktestConfig] {strategy_id} 的配置过大，已拒绝")
        return False
    try:
        with _lock:
            conn = _connect()
            conn.execute(
                "INSERT INTO strategy_configs (strategy_id, options, updated) VALUES (?, ?, ?)"
                " ON CONFLICT(strategy_id) DO UPDATE SET options = excluded.options, updated = excluded.updated",
                (strategy_id, blob, time.time()))
            conn.commit()
        return True
    except (sqlite3.Error, OSError) as e:
        print(f"[BacktestConfig] 写入失败 {strategy_id}: {e}")
        return False


def delete(strategy_id):
    """删除某策略的已保存配置（不存在也安全）。成功返回 True。"""
    try:
        with _lock:
            conn = _connect()
            conn.execute("DELETE FROM strategy_configs WHERE strategy_id = ?", (strategy_id,))
            conn.commit()
        return True
    except (sqlite3.Error, OSError) as e:
        print(f"[BacktestConfig] 删除失败 {strategy_id}: {e}")
        return False
