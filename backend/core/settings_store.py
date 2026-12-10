"""用户设置的本地数据库（SQLite）：自选合约、交易确认 / 止损保护设置、跟单参数等「键 -> JSON」配置。

为什么要有它：这些设置以前有的存在浏览器 localStorage（清理 WebView 数据就丢、不在后端数据目录里，
整体导出 / 备份也带不走），有的存在单独的 copy_config.json。统一放进数据库后，备份只需要管一个地方。

存放位置：%LOCALAPPDATA%\\futures-quantitative\\settings.db（与其它数据库同目录）。

只存「值得保留的用户设置」：主题、大单阈值、最后查看的合约这类无关紧要的界面偏好仍留在前端。

原则同 log_store：数据库错误只打印、绝不向外抛；读失败返回默认值，写失败返回 False，调用方自行降级。
"""
import json
import sqlite3
import threading
import time

from backend.core import db

DB_FILENAME = "settings.db"

# 允许通过接口读写的键（白名单）：避免这个接口变成任意写入口，新增设置时在这里登记
KEY_DEPTH_WATCHLIST = "depth.watchlist"        # 深度行情：自选合约代码列表 list[str]
KEY_TRADING_SETTINGS = "trading.settings"      # 下单交易：委托确认 / 开仓自动止损止盈 dict
KEY_BACKTEST_FAVORITES = "backtest.favorites"  # 策略回测：收藏（置顶）的策略 id 列表 list[str]，顺序 = 收藏先后
KEY_COPY_CONFIG = "copy.config"                # 量化监控：跟单策略参数 dict（引擎内部读写，不开放给前端接口）
API_KEYS = (KEY_DEPTH_WATCHLIST, KEY_TRADING_SETTINGS, KEY_BACKTEST_FAVORITES)

# 单个值序列化后的最大长度，防止异常数据撑大数据库
MAX_VALUE_BYTES = 256 * 1024

_lock = threading.Lock()
_conn = None
_conn_path = None


def db_path():
    return db.db_path(DB_FILENAME)


def _v1(conn):
    conn.execute(
        "CREATE TABLE IF NOT EXISTS settings ("
        " key TEXT PRIMARY KEY,"
        " value TEXT NOT NULL,"       # JSON 文本
        " updated REAL NOT NULL)"
    )


MIGRATIONS = [_v1]


def _connect():
    """取得（必要时建立）连接。调用方须持有 _lock。路径变化（如测试改了 LOCALAPPDATA）时重连。"""
    global _conn, _conn_path
    _conn, _conn_path = db.open_connection(DB_FILENAME, MIGRATIONS, _conn, _conn_path)
    return _conn


def get(key, default=None):
    """读取一个设置的值（已反序列化）；没有记录、数据损坏或数据库不可用都返回 default。"""
    try:
        with _lock:
            row = _connect().execute("SELECT value FROM settings WHERE key = ?", (key,)).fetchone()
    except (sqlite3.Error, OSError) as e:
        print(f"[Settings] 读取失败 {key}: {e}")
        return default
    if row is None:
        return default
    try:
        return json.loads(row[0])
    except ValueError as e:
        print(f"[Settings] {key} 的数据已损坏，当作没有: {e}")
        return default


def has(key):
    """库里是否已有这个设置（区分「没设置过」和「设置成了空列表 / 假值」）。数据库不可用返回 False。"""
    try:
        with _lock:
            return _connect().execute("SELECT 1 FROM settings WHERE key = ?", (key,)).fetchone() is not None
    except (sqlite3.Error, OSError) as e:
        print(f"[Settings] 查询失败 {key}: {e}")
        return False


def set(key, value):  # noqa: A001  与内置 set 同名是有意的：settings_store.set(key, value) 读起来最自然
    """写入（覆盖）一个设置。成功返回 True；值无法序列化 / 太大 / 数据库出错返回 False（只打印）。"""
    try:
        blob = json.dumps(value, ensure_ascii=False)
    except (TypeError, ValueError) as e:
        print(f"[Settings] {key} 的值无法序列化: {e}")
        return False
    if len(blob.encode("utf-8")) > MAX_VALUE_BYTES:
        print(f"[Settings] {key} 的值过大（超过 {MAX_VALUE_BYTES} 字节），已拒绝")
        return False
    try:
        with _lock:
            conn = _connect()
            conn.execute(
                "INSERT INTO settings (key, value, updated) VALUES (?, ?, ?)"
                " ON CONFLICT(key) DO UPDATE SET value = excluded.value, updated = excluded.updated",
                (key, blob, time.time()))
            conn.commit()
        return True
    except (sqlite3.Error, OSError) as e:
        print(f"[Settings] 写入失败 {key}: {e}")
        return False


def delete(key):
    """删除一个设置（不存在也安全）。成功返回 True。"""
    try:
        with _lock:
            conn = _connect()
            conn.execute("DELETE FROM settings WHERE key = ?", (key,))
            conn.commit()
        return True
    except (sqlite3.Error, OSError) as e:
        print(f"[Settings] 删除失败 {key}: {e}")
        return False
