#!/usr/bin/env python3
"""应用日志：把后端所有 stdout / stderr 输出（含 print 和未捕获异常的堆栈）同步写入本地日志文件。

为什么不逐个把 print 换成 logging：后端有 70 多处 print、统一带 [CTP] / [Copy] 之类的标签，
只要在入口处把 sys.stdout / sys.stderr 复制一份到文件，所有现有输出和以后新增的输出都会被记录，
也不影响原有的控制台输出（开发时仍能在终端里看到）。

* 日志目录：%LOCALAPPDATA%\\futures-quantitative\\logs（和凭据库、崩溃日志同在用户数据目录，不进仓库）
* 每天一个文件 app_YYYYMMDD.log，跨天自动切换；只保留最近 RETENTION_DAYS 天
* 每行前面加 [YYYY-MM-DD HH:MM:SS.mmm] 时间戳
* 账号密码不会被打印（CTP 登录只打印账号、前置地址），这里再做一层兜底：把常见的
  password / 密码 键值对里的值替换成 ***
* 写文件失败（磁盘满、被占用）只静默忽略，日志绝不能影响业务
* export_zip() 把日志目录打成 zip，供界面「导出日志」使用
"""
import io
import os
import re
import sys
import threading
import time
import zipfile

RETENTION_DAYS = 14
LOG_PREFIX = "app_"
LOG_SUFFIX = ".log"
CRASH_LOG_NAME = "backend_crash.log"   # faulthandler 的原生崩溃日志（app.py 写），导出时一并带上

_lock = threading.Lock()
_log_dir = None
_installed = False

# password=xxx / "password": "xxx" / 密码：xxx / 密码=xxx
_SECRET_RE = re.compile(
    r"""(?ix)
    (?P<key>pass(?:word|wd)?|pwd|密码)
    (?P<sep>["']?\s*[:=：]\s*["']?)
    (?P<val>[^\s,;"'}\]）)]+)
    """
)


def data_dir():
    """用户数据目录（与 credential_store 等一致）。"""
    base = os.environ.get("LOCALAPPDATA") or os.path.join(os.path.expanduser("~"), ".local", "share")
    return os.path.join(base, "futures-quantitative")


def log_dir():
    return _log_dir or os.path.join(data_dir(), "logs")


def _mask(text):
    return _SECRET_RE.sub(lambda m: f"{m.group('key')}{m.group('sep')}***", text)


def _today_file(now=None):
    return os.path.join(log_dir(), f"{LOG_PREFIX}{time.strftime('%Y%m%d', now or time.localtime())}{LOG_SUFFIX}")


def _purge_old(days=RETENTION_DAYS):
    """删除超过保留天数的日志文件，返回删除个数。"""
    folder = log_dir()
    cutoff = time.time() - days * 86400
    removed = 0
    try:
        names = os.listdir(folder)
    except OSError:
        return 0
    for name in names:
        if not (name.startswith(LOG_PREFIX) and name.endswith(LOG_SUFFIX)):
            continue
        path = os.path.join(folder, name)
        try:
            if os.path.getmtime(path) < cutoff:
                os.remove(path)
                removed += 1
        except OSError:
            pass
    return removed


class _TeeStream:
    """把写入同时转发给原始流和日志文件。按行加时间戳；原始流的行为（包括异常）完全不变。"""

    def __init__(self, stream, label):
        self._stream = stream
        self._label = label          # "" = stdout；"ERR " = stderr，方便在日志里区分
        self._pending = ""           # 还没遇到换行的残余片段（print 会把正文和 "\n" 分两次 write）

    def write(self, text):
        try:
            return self._stream.write(text)
        finally:
            self._log(text)

    def flush(self):
        try:
            self._stream.flush()
        except (OSError, ValueError):
            pass

    def __getattr__(self, name):     # isatty / encoding / fileno 等其余属性原样转发
        return getattr(self._stream, name)

    def _log(self, text):
        try:
            if not text:
                return
            with _lock:
                self._pending += text
                if "\n" not in self._pending:
                    return
                *lines, self._pending = self._pending.split("\n")
                lines = [ln.rstrip("\r") for ln in lines]
                if not any(ln.strip() for ln in lines):
                    return
                now = time.time()
                stamp = time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(now)) + f".{int(now * 1000) % 1000:03d}"
                out = "".join(f"[{stamp}] {self._label}{_mask(ln)}\n" for ln in lines if ln.strip())
                with open(_today_file(), "a", encoding="utf-8", errors="replace") as f:
                    f.write(out)
        except Exception:  # noqa: BLE001  写日志失败不能影响业务
            pass


def install():
    """在入口处调用一次：把 stdout / stderr 同步写入日志文件。重复调用无副作用。
    必须在 _protect_stdio 之后调用（这样 Tee 包在 _SafeStream 外面，原始流写失败仍被吞掉）。"""
    global _installed, _log_dir
    if _installed:
        return log_dir()
    try:
        _log_dir = os.path.join(data_dir(), "logs")
        os.makedirs(_log_dir, exist_ok=True)
        _purge_old()
    except OSError:
        return None
    for name, label in (("stdout", ""), ("stderr", "ERR ")):
        stream = getattr(sys, name, None)
        if stream is not None and not isinstance(stream, _TeeStream):
            setattr(sys, name, _TeeStream(stream, label))
    _installed = True
    print(f"[Backend] 日志目录: {_log_dir}")
    return _log_dir


def list_files():
    """日志目录里的日志文件路径（含原生崩溃日志），按文件名升序。"""
    folder = log_dir()
    files = []
    try:
        names = sorted(os.listdir(folder))
    except OSError:
        names = []
    for name in names:
        if name.startswith(LOG_PREFIX) and name.endswith(LOG_SUFFIX):
            files.append(os.path.join(folder, name))
    crash = os.path.join(data_dir(), CRASH_LOG_NAME)
    if os.path.isfile(crash):
        files.append(crash)
    return files


def export_zip():
    """把全部日志打成 zip，返回 bytes；没有任何日志文件返回 None。"""
    files = list_files()
    if not files:
        return None
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        for path in files:
            try:
                zf.write(path, arcname=os.path.basename(path))
            except OSError:
                continue
    return buf.getvalue()
