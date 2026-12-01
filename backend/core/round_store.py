"""反网格轮次的本地数据库（SQLite）：软件重启后据此恢复对仓位的管理（止损 / 收盘平仓）。

为什么要存：反网格开的仓位在账户里，但「哪几手是反网格的、均价多少、止损价多少、什么时候收盘平仓」
只在内存里。软件一重启这些全丢，仓位就没人管了（没有止损、没有收盘平仓）。

存放位置：%LOCALAPPDATA%\\futures-quantitative\\copy_rounds.db（与 copy_logs.db、copy_config.json 同目录）。

按交易账号隔离（broker + username）：换了账号登录，绝不能把别的账号的轮次恢复到当前账号上。

原则（与 log_store 一致，但更严格）：
  * 数据库错误只打印、绝不向外抛，不能影响下单 / 止损；
  * 写入失败返回 False，调用方只记日志，不能因为存不进去就中断风控动作；
  * 只存「未结束」的轮次；轮次结束（止损 / 收盘 / 手动平掉）时删除对应记录。
"""
import json
import os
import sqlite3
import threading
import time

DB_FILENAME = "copy_rounds.db"
# 超过这么多天没更新的记录视为遗留垃圾（正常轮次最长跨一个夜盘 + 周末），启动时清理
RETENTION_DAYS = 10

_lock = threading.Lock()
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
        "CREATE TABLE IF NOT EXISTS anti_grid_rounds ("
        " broker TEXT NOT NULL,"
        " username TEXT NOT NULL,"
        " vt_symbol TEXT NOT NULL,"
        " sign INTEGER NOT NULL,"
        " data TEXT NOT NULL,"
        " updated REAL NOT NULL,"
        " PRIMARY KEY (broker, username, vt_symbol, sign))"
    )
    conn.commit()
    _conn, _conn_path = conn, path
    return conn


def save(broker, username, vt_symbol, sign, data):
    """写入 / 更新一个轮次（同账号同合约同方向只有一条）。失败返回 False（只打印）。"""
    try:
        blob = json.dumps(data, ensure_ascii=False)
        with _lock:
            conn = _connect()
            conn.execute(
                "INSERT OR REPLACE INTO anti_grid_rounds (broker, username, vt_symbol, sign, data, updated)"
                " VALUES (?, ?, ?, ?, ?, ?)",
                (broker, username, vt_symbol, int(sign), blob, time.time()))
            conn.commit()
        return True
    except (sqlite3.Error, OSError, TypeError, ValueError) as e:
        print(f"[Copy] 反网格轮次写入数据库失败: {e}")
        return False


def remove(broker, username, vt_symbol, sign):
    """删除一个轮次（轮次已结束）。失败返回 False（只打印）。"""
    try:
        with _lock:
            conn = _connect()
            conn.execute(
                "DELETE FROM anti_grid_rounds WHERE broker=? AND username=? AND vt_symbol=? AND sign=?",
                (broker, username, vt_symbol, int(sign)))
            conn.commit()
        return True
    except (sqlite3.Error, OSError) as e:
        print(f"[Copy] 反网格轮次删除失败: {e}")
        return False


def load(broker, username):
    """读取某个交易账号的全部未结束轮次：[{"vt_symbol", "sign", "data", "updated"}]。失败返回 []。"""
    try:
        with _lock:
            rows = _connect().execute(
                "SELECT vt_symbol, sign, data, updated FROM anti_grid_rounds"
                " WHERE broker=? AND username=? ORDER BY updated ASC", (broker, username)).fetchall()
    except (sqlite3.Error, OSError) as e:
        print(f"[Copy] 反网格轮次读取失败: {e}")
        return []
    out = []
    for vt_symbol, sign, blob, updated in rows:
        try:
            out.append({"vt_symbol": vt_symbol, "sign": int(sign), "data": json.loads(blob), "updated": updated})
        except (TypeError, ValueError) as e:
            print(f"[Copy] 反网格轮次数据损坏，已忽略（{vt_symbol}）: {e}")
    return out


def purge_old(days=RETENTION_DAYS):
    """删除 days 天未更新的遗留记录，返回删除条数。失败返回 0。"""
    try:
        with _lock:
            conn = _connect()
            cur = conn.execute("DELETE FROM anti_grid_rounds WHERE updated < ?", (time.time() - days * 86400,))
            conn.commit()
            return cur.rowcount
    except (sqlite3.Error, OSError) as e:
        print(f"[Copy] 清理旧反网格轮次失败: {e}")
        return 0
