#!/usr/bin/env python3
"""
「记住账号」凭据存储

  * 记住的内容：期货公司、交易账号、交易密码
  * 密码用 Windows DPAPI（CryptProtectData）加密后存到本机文件，只有「当前 Windows 用户」能解开；
    复制到别的电脑 / 别的 Windows 账户都无法还原。
  * 存放位置：%LOCALAPPDATA%\\futures-quantitative\\credentials.db（SQLite，与 recent.db 同目录）。
    不在项目目录里、不提交 git：DPAPI 密文只有本机本用户能解开，换机器没有意义，
    且数据一旦进了 git 历史就无法撤回。换机器 / 备份请用导出导入，不要拷这个文件。
  * 可保存多个账号：按 (用途 slot, 期货公司, 账号) 区分，最近登录的在前；可单独删除某个账号。
  * 表结构版本记在 PRAGMA user_version，以后改表在 _migrate_schema 里追加升级分支即可。
  * 首次打开数据库时自动导入旧版 credentials*.dat（密文原样搬），导入后改名 .migrated 留作备份。
  * 非 Windows 环境（没有 DPAPI）不保存密码，只保存账号 / 期货公司，不会退化成明文存储。

注意：密码「预填」到登录页意味着前端会拿到明文密码（本机 127.0.0.1 回环接口），
这是「记住密码」功能本身的性质；因此只在用户主动勾选「记住账号」时才保存，
取消勾选或退出时可随时清除。

原则同 recent_store / log_store：数据库错误只打印，不向外抛，不能影响登录本身。
"""
import base64
import ctypes
import json
import os
import re
import sqlite3
import sys
import threading
import time
from ctypes import wintypes

APP_DIRNAME = "futures-quantitative"
DB_FILENAME = "credentials.db"
FILENAME = "credentials.dat"   # 旧版 JSON 文件名，仅用于一次性导入
# DPAPI 附加熵：不同用途的数据互不通用，也避免被其它程序直接用 CryptUnprotectData 解开
_ENTROPY = b"futures-quantitative/login-credentials/v1"

_IS_WINDOWS = sys.platform == "win32"


def db_path():
    base = os.environ.get("LOCALAPPDATA") or os.path.join(os.path.expanduser("~"), ".local", "share")
    return os.path.join(base, APP_DIRNAME, DB_FILENAME)


# ----------------------------------------------------------------------------
# DPAPI
# ----------------------------------------------------------------------------

class _DataBlob(ctypes.Structure):
    _fields_ = [("cbData", wintypes.DWORD), ("pbData", ctypes.POINTER(ctypes.c_char))]


def _blob(data):
    buf = ctypes.create_string_buffer(data, len(data))
    return _DataBlob(len(data), ctypes.cast(buf, ctypes.POINTER(ctypes.c_char))), buf


def _protect(plain):
    """bytes -> 加密 bytes；失败返回 None。"""
    if not _IS_WINDOWS:
        return None
    crypt32, kernel32 = ctypes.windll.crypt32, ctypes.windll.kernel32
    src, _keep1 = _blob(plain)
    ent, _keep2 = _blob(_ENTROPY)
    out = _DataBlob()
    # CRYPTPROTECT_UI_FORBIDDEN = 0x1：任何情况下都不弹系统对话框
    ok = crypt32.CryptProtectData(ctypes.byref(src), "futures-quantitative", ctypes.byref(ent),
                                  None, None, 0x1, ctypes.byref(out))
    if not ok:
        return None
    try:
        return ctypes.string_at(out.pbData, out.cbData)
    finally:
        kernel32.LocalFree(out.pbData)


def _unprotect(cipher):
    """加密 bytes -> 明文 bytes；不是本机本用户加密的 / 数据损坏返回 None。"""
    if not _IS_WINDOWS:
        return None
    crypt32, kernel32 = ctypes.windll.crypt32, ctypes.windll.kernel32
    src, _keep1 = _blob(cipher)
    ent, _keep2 = _blob(_ENTROPY)
    out = _DataBlob()
    ok = crypt32.CryptUnprotectData(ctypes.byref(src), None, ctypes.byref(ent),
                                    None, None, 0x1, ctypes.byref(out))
    if not ok:
        return None
    try:
        return ctypes.string_at(out.pbData, out.cbData)
    finally:
        kernel32.LocalFree(out.pbData)


# ----------------------------------------------------------------------------
# SQLite 存储
# ----------------------------------------------------------------------------

_lock = threading.RLock()
_conn = None
_conn_path = None


def _connect():
    """取得（必要时建立）连接并确保表结构 / 旧数据迁移完成。调用方须持有 _lock。
    路径变化（如测试改了 LOCALAPPDATA）时重连。"""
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
    try:
        _migrate_schema(conn)
        _import_legacy_files(conn)
    except Exception:
        conn.close()
        raise
    _conn, _conn_path = conn, path
    return conn


def _migrate_schema(conn):
    """按 PRAGMA user_version 逐版本升级表结构。以后改表只需追加一个 `if version < N` 分支。"""
    version = conn.execute("PRAGMA user_version").fetchone()[0]
    if version < 1:
        conn.execute(
            "CREATE TABLE IF NOT EXISTS credentials ("
            " slot TEXT NOT NULL,"                      # 用途：'' = 登录页；'monitor' = 量化监控的被监控账号
            " broker TEXT NOT NULL,"
            " username TEXT NOT NULL,"
            " password_enc TEXT NOT NULL DEFAULT '',"   # DPAPI 密文（base64），绝不存明文
            " used_at REAL NOT NULL,"                   # 最近一次保存时间，用于排序
            " PRIMARY KEY (slot, broker, username))"
        )
        conn.execute("PRAGMA user_version = 1")
    conn.commit()


def _legacy_records(path):
    """读取旧版 credentials*.dat（单对象或 {"accounts": [...]}）里的记录，最近的在前。"""
    try:
        with open(path, "r", encoding="utf-8") as f:
            data = json.load(f)
    except (OSError, ValueError) as e:
        print(f"[Credentials] 旧文件读取失败，跳过 {path}: {e}")
        return []
    if isinstance(data, dict):
        data = data["accounts"] if "accounts" in data else [data]
    if not isinstance(data, list):
        return []
    out = []
    for r in data:
        if isinstance(r, dict) and str(r.get("username", "")):
            out.append((str(r.get("broker", "")), str(r["username"]), str(r.get("password", "") or "")))
    return out


def _import_legacy_files(conn):
    """把旧版 JSON 凭据文件导入数据库（密文原样搬，不经过解密），导入后改名为 .migrated 留作备份。
    库里已有同一 (slot, broker, username) 的记录时以库为准，不覆盖。"""
    folder = os.path.dirname(db_path())
    files = [("", os.path.join(folder, FILENAME))]
    try:
        for name in os.listdir(folder):
            m = re.fullmatch(r"credentials\.(.+)\.dat", name)
            if m:
                files.append((m.group(1), os.path.join(folder, name)))
    except OSError:
        return
    for slot, path in files:
        if not os.path.isfile(path):
            continue
        records = _legacy_records(path)
        # 旧文件里「最近的在前」，导入时让最近的拿到最大的 used_at
        base = time.time() - len(records)
        for i, (broker, username, enc) in enumerate(records):
            conn.execute(
                "INSERT OR IGNORE INTO credentials (slot, broker, username, password_enc, used_at)"
                " VALUES (?, ?, ?, ?, ?)",
                (slot, broker, username, enc, base + (len(records) - i)),
            )
        conn.commit()
        try:
            os.replace(path, path + ".migrated")
            print(f"[Credentials] 已把旧凭据文件导入数据库：{os.path.basename(path)}（{len(records)} 条）")
        except OSError as e:
            print(f"[Credentials] 旧文件改名失败（已导入，下次会跳过重复项）: {e}")


def _decrypt(enc):
    """密文 -> 明文密码；无法解密（换了电脑 / 换了 Windows 用户 / 数据损坏）返回空串。"""
    if not enc:
        return ""
    try:
        plain = _unprotect(base64.b64decode(enc))
        return plain.decode("utf-8") if plain is not None else ""
    except (ValueError, UnicodeDecodeError):
        return ""


# ----------------------------------------------------------------------------
# 对外接口
# ----------------------------------------------------------------------------

def save(broker, username, password, slot=""):
    """保存凭据。同一 (期货公司, 账号) 已存在则更新并移到最前，不影响其它账号。
    返回 True=已保存（含密码）；False=没能保存密码（仅保存了账号 / 公司，或完全失败）。"""
    enc = ""
    password_saved = False
    if password:
        cipher = _protect(password.encode("utf-8"))
        if cipher is not None:
            enc = base64.b64encode(cipher).decode("ascii")
            password_saved = True
    try:
        with _lock:
            conn = _connect()
            # 同一时刻连续保存也要有确定的先后：时间戳至少比库里最新的一条大一点
            row = conn.execute("SELECT MAX(used_at) FROM credentials WHERE slot = ?", (slot,)).fetchone()
            now = max(time.time(), (row[0] or 0) + 1e-6)
            conn.execute(
                "INSERT INTO credentials (slot, broker, username, password_enc, used_at) VALUES (?, ?, ?, ?, ?)"
                " ON CONFLICT(slot, broker, username) DO UPDATE SET"
                " password_enc = excluded.password_enc, used_at = excluded.used_at",
                (slot, broker, username, enc, now),
            )
            conn.commit()
    except (sqlite3.Error, OSError) as e:
        print(f"[Credentials] 保存失败: {e}")
        return False
    return password_saved


def load_all(slot=""):
    """读取全部已保存的账号（最近保存的在前），密码已解密。没有记录或读取失败返回空列表。"""
    try:
        with _lock:
            rows = _connect().execute(
                "SELECT broker, username, password_enc FROM credentials WHERE slot = ? ORDER BY used_at DESC",
                (slot,),
            ).fetchall()
    except (sqlite3.Error, OSError) as e:
        print(f"[Credentials] 读取失败，忽略: {e}")
        return []
    return [{"broker": b, "username": u, "password": _decrypt(enc)} for b, u, enc in rows]


def load(slot=""):
    """读取最近一次保存的凭据。返回 {"broker", "username", "password"}；没有记录返回 None。
    密码无法解密时 password 为空串，账号仍可预填。"""
    records = load_all(slot)
    return records[0] if records else None


def remove(broker, username, slot=""):
    """删除某个期货公司下的某个账号，其它账号保留。返回是否确实删掉了记录。"""
    try:
        with _lock:
            conn = _connect()
            cur = conn.execute("DELETE FROM credentials WHERE slot = ? AND broker = ? AND username = ?",
                               (slot, broker, username))
            conn.commit()
            return cur.rowcount > 0
    except (sqlite3.Error, OSError) as e:
        print(f"[Credentials] 删除失败: {e}")
        return False


def clear(slot=""):
    """清除该用途下全部已保存的凭据（不存在也安全）。"""
    try:
        with _lock:
            conn = _connect()
            conn.execute("DELETE FROM credentials WHERE slot = ?", (slot,))
            conn.commit()
    except (sqlite3.Error, OSError) as e:
        print(f"[Credentials] 清除失败: {e}")
