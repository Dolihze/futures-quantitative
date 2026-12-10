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
* export_zip() 把日志目录打成 zip，供界面「导出日志」使用。导出内容按时间【倒序】：最新的日期文件在前，
  文件内最新的记录在最上面（方便直接看最近发生了什么）。
  磁盘上仍是追加写（顺序写入是 O(1)；要让新日志落在文件开头，每写一行都得重写整个文件，
  日志高频刷屏时代价大且写到一半崩溃会损坏文件），所以倒序只发生在读取 / 导出时。
* clear_all() 清空全部日志（含崩溃日志），供「重新开始记录」使用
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


_STAMP_RE = re.compile(r"^\[\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}\.\d{3}\] ")


def reverse_chronological(text):
    """把日志文本改成【最新在最前】。

    一条记录 = 带时间戳的行 + 紧随其后没有时间戳的续行（理论上 Tee 每行都带时间戳，
    但历史文件、手工编辑过的文件可能有续行）。按“记录”为单位倒序，记录内部保持原顺序，
    避免把一段多行内容读反。文件开头没有时间戳的行归到第一条记录之前（保持在最末尾）。"""
    lines = text.splitlines()
    if not lines:
        return ""
    blocks, cur = [], []
    for ln in lines:
        if _STAMP_RE.match(ln) and cur:
            blocks.append(cur)
            cur = []
        cur.append(ln)
    if cur:
        blocks.append(cur)
    blocks.reverse()
    return "\n".join(ln for blk in blocks for ln in blk) + "\n"


def _read_text(path):
    with open(path, "r", encoding="utf-8", errors="replace") as f:
        return f.read()


def parse_dates(raw):
    """解析导出接口的 ?dates=2026-12-01,2026-12-03。

    没传（None）= 不过滤，返回 None；传了就返回合法日期列表（去重、保序），格式不对的项忽略，
    全部不合法得到空列表（调用方据此导出空结果，不会退化成「全部」）。运行日志与应用日志导出共用。"""
    if raw is None:
        return None
    out = []
    for part in str(raw).split(','):
        part = part.strip()
        try:
            time.strptime(part, "%Y-%m-%d")
        except ValueError:
            continue
        if part not in out:
            out.append(part)
    return out


def _valid_day(s):
    try:
        time.strptime(s, "%Y-%m-%d")
        return True
    except (ValueError, TypeError):
        return False


def parse_range(start, end):
    """解析导出接口的 ?start=YYYY-MM-DD&end=YYYY-MM-DD（含两端）。

    两个都没传（None / 空串）= 不按范围过滤，返回 None；只传一端 = 另一端不设限；
    传了但格式不对 / 开始晚于结束 = 返回 ("", "")，调用方据此导出空结果（不会退化成「全部」）。
    返回 (start, end)，不限的一端是 None。"""
    start = (start or "").strip() or None
    end = (end or "").strip() or None
    if start is None and end is None:
        return None
    if (start is not None and not _valid_day(start)) or (end is not None and not _valid_day(end)):
        return ("", "")
    if start is not None and end is not None and start > end:
        return ("", "")
    return (start, end)


def in_range(day, rng):
    """'YYYY-MM-DD' 是否落在 parse_range 的结果里（None = 不限）。"""
    if rng is None:
        return True
    lo, hi = rng
    if lo == "" and hi == "":
        return False
    return (lo is None or day >= lo) and (hi is None or day <= hi)


_FILE_DATE_RE = re.compile(rf"^{re.escape(LOG_PREFIX)}(\d{{4}})(\d{{2}})(\d{{2}}){re.escape(LOG_SUFFIX)}$")


def _file_date(path):
    """日志文件名 app_YYYYMMDD.log -> 'YYYY-MM-DD'；不是日志文件返回 None。"""
    m = _FILE_DATE_RE.match(os.path.basename(path))
    return f"{m.group(1)}-{m.group(2)}-{m.group(3)}" if m else None


def list_dates():
    """有日志的日期列表 [{date: 'YYYY-MM-DD', size: 字节数}]，最新在前。供导出弹框选择日期。"""
    out = []
    for path in list_files():
        d = _file_date(path)
        if not d:
            continue
        try:
            size = os.path.getsize(path)
        except OSError:
            continue
        out.append({"date": d, "size": size})
    out.sort(key=lambda x: x["date"], reverse=True)
    return out


def has_crash_log():
    """是否存在非空的原生崩溃日志。"""
    crash = os.path.join(data_dir(), CRASH_LOG_NAME)
    try:
        return os.path.getsize(crash) > 0
    except OSError:
        return False


def export_zip(dates=None, date_range=None):
    """把日志打成 zip，返回 bytes；没有可导出的日志文件返回 None。

    dates：None = 不按离散日期过滤；传入 ['YYYY-MM-DD', ...] 只导出这些天的日志文件。
    date_range：parse_range 的结果，(start, end) 含两端，None = 不限。两者同时给时取交集。
    原生崩溃日志始终带上（它不分日期、体积很小、排查崩溃必需）。
    选了日期 / 范围但其中都没有日志、也没有崩溃日志时返回 None。

    倒序：日期最新的文件排在 zip 最前面；每个日志文件里最新的记录在最上面。
    崩溃日志（faulthandler 的原生堆栈，多行成段、没有逐行时间戳）原样放入，不倒序，免得把堆栈读反。"""
    files = list_files()
    if dates is not None or date_range is not None:
        wanted = set(dates) if dates is not None else None
        files = [p for p in files
                 if os.path.basename(p) == CRASH_LOG_NAME
                 or ((wanted is None or _file_date(p) in wanted) and in_range(_file_date(p) or "", date_range))]
    if not files:
        return None
    crash_name = CRASH_LOG_NAME
    logs = sorted((p for p in files if os.path.basename(p) != crash_name), key=os.path.basename, reverse=True)
    crash = [p for p in files if os.path.basename(p) == crash_name]
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        for path in logs:
            try:
                zf.writestr(os.path.basename(path), reverse_chronological(_read_text(path)).encode("utf-8"))
            except OSError:
                continue
        for path in crash:
            try:
                zf.write(path, arcname=os.path.basename(path))
            except OSError:
                continue
    return buf.getvalue()


def clear_all():
    """清空全部应用日志（app_*.log）和崩溃日志，返回 (删除的文件数, 失败的文件名列表)。

    运行中的后端每次 print 都会以追加方式重新打开当天的文件，所以这里对当天文件做“截断为空”而不是删除，
    避免被占用时删不掉；其余文件直接删除。"""
    removed, failed = 0, []
    today = os.path.basename(_today_file())
    for path in list_files():
        name = os.path.basename(path)
        try:
            if name == today or name == CRASH_LOG_NAME:
                # 当天日志 / 崩溃日志可能正被进程持有：截断而不是删除
                with open(path, "w", encoding="utf-8"):
                    pass
            else:
                os.remove(path)
            removed += 1
        except OSError:
            failed.append(name)
    return removed, failed
