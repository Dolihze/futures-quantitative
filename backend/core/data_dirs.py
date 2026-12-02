"""用户数据目录的统一位置，以及从旧位置自动搬迁。

数据分三类，以前都放在「后端 exe 所在目录」（BASE_DIR）下：
  depth_files/            行情库（tick 的 npz + 台账）
  review_files/           复盘导入的 Excel / CSV
  .trading_calendar.json  交易日历缓存（可重新联网获取）

开发模式下 exe 在 src-tauri/target/debug/backend-dist/，重装 / 清理编译目录（cargo clean）会把数据一并删掉。
现在统一放到 %LOCALAPPDATA%\\futures-quantitative\\ 下（和账号、设置、各数据库同目录）。

位置规则（优先级从高到低）：
  1. 环境变量 DEPTH_FILES_DIR / REVIEW_FILES_DIR / TRADING_CALENDAR_FILE：指到哪就用哪，不搬迁（测试、手动指定位置）；
  2. 否则用 %LOCALAPPDATA%\\futures-quantitative\\<名字>；启动时若新位置还没有数据而旧位置有，就搬过去（见 migrate）。

搬迁的安全原则（涉及用户几百 MB 的数据，宁可不搬也不能丢）：
  * 只在「新位置不存在或为空、旧位置有数据」时搬，绝不覆盖新位置已有的数据；
  * 先完整复制到新位置旁边的临时目录 -> 校验（文件数、每个文件字节数一致）-> 原子改名成正式目录 -> 最后才处理旧目录；
  * 旧目录不删除，只改名为 <名字>.migrated 留作备份，由用户自己确认后删除；
  * 任何一步失败：清掉临时目录，继续使用旧位置（本次进程内 effective 路径指向旧位置），下次启动再试；
  * 不搬 .meta_index.json（早期版本遗留，当前程序不再使用）和 depth_files 根目录里的遗留 CSV 之外的杂项以外的隐藏临时文件。
"""
import os
import shutil
import threading
import time

from backend import config
from backend.core import db

DEPTH_DIRNAME = "depth_files"
REVIEW_DIRNAME = "review_files"
CALENDAR_NAME = ".trading_calendar.json"
MIGRATED_SUFFIX = ".migrated"
TMP_SUFFIX = ".migrating"

# 搬迁时不带走的文件（旧版遗留，当前程序不用）
SKIP_FILES = {".meta_index.json"}

_lock = threading.RLock()
# 本次进程里实际生效的目录：搬迁成功 = 新位置；搬迁失败 / 尚未搬 = 旧位置（保证数据始终找得到）。
# key: 'depth' | 'review' | 'calendar'
_override = {}
# 本次启动的搬迁结果，给日志 / 排查看：{key: {"status": ..., "message": ...}}
_report = {}


def new_depth_dir():
    return os.path.join(db.data_dir(), DEPTH_DIRNAME)


def new_review_dir():
    return os.path.join(db.data_dir(), REVIEW_DIRNAME)


def new_calendar_file():
    return os.path.join(db.data_dir(), CALENDAR_NAME)


def old_depth_dir():
    return os.path.join(config.BASE_DIR, DEPTH_DIRNAME)


def old_review_dir():
    return os.path.join(config.BASE_DIR, REVIEW_DIRNAME)


def old_calendar_file():
    return os.path.join(config.BASE_DIR, CALENDAR_NAME)


def depth_dir():
    """行情库目录：环境变量 > 本次进程生效的目录（搬迁后 / 搬迁失败时的旧位置）> 新默认位置。"""
    return os.environ.get("DEPTH_FILES_DIR") or _override.get("depth") or new_depth_dir()


def review_dir():
    return os.environ.get("REVIEW_FILES_DIR") or _override.get("review") or new_review_dir()


def calendar_file():
    return os.environ.get("TRADING_CALENDAR_FILE") or _override.get("calendar") or new_calendar_file()


def report():
    """本次启动的搬迁结果（只读副本）。"""
    with _lock:
        return {k: dict(v) for k, v in _report.items()}


def reset():
    """清掉进程内状态（测试用）。"""
    with _lock:
        _override.clear()
        _report.clear()


# ---------------------------------------------------------------------------
# 目录扫描 / 复制 / 校验
# ---------------------------------------------------------------------------
def _has_data(path):
    """目录存在且里面有至少一个会被搬的文件（忽略空目录和只含被跳过文件的目录）。"""
    if not os.path.isdir(path):
        return False
    for _root, _dirs, files in os.walk(path):
        if any(f not in SKIP_FILES and not f.endswith(".tmp") for f in files):
            return True
    return False


def _is_empty_or_missing(path):
    if not os.path.exists(path):
        return True
    if not os.path.isdir(path):
        return False
    return not os.listdir(path)


def _list_files(root):
    """相对路径 -> 字节数，排除被跳过的文件和写到一半的 .tmp。"""
    out = {}
    for cur, _dirs, files in os.walk(root):
        for f in files:
            if f in SKIP_FILES or f.endswith(".tmp"):
                continue
            full = os.path.join(cur, f)
            out[os.path.relpath(full, root)] = os.path.getsize(full)
    return out


def _copy_tree(src, dst):
    """把 src 下的文件复制到 dst（保留相对结构和修改时间），跳过 SKIP_FILES 和 .tmp。"""
    for cur, _dirs, files in os.walk(src):
        rel = os.path.relpath(cur, src)
        target_dir = dst if rel == "." else os.path.join(dst, rel)
        os.makedirs(target_dir, exist_ok=True)
        for f in files:
            if f in SKIP_FILES or f.endswith(".tmp"):
                continue
            shutil.copy2(os.path.join(cur, f), os.path.join(target_dir, f))


def _verify(src, dst):
    """校验 dst 里的文件和 src 完全对应（文件集合和每个文件字节数都一致）。返回 (是否一致, 说明)。"""
    a, b = _list_files(src), _list_files(dst)
    if a.keys() != b.keys():
        missing = sorted(a.keys() - b.keys())[:3]
        extra = sorted(b.keys() - a.keys())[:3]
        return False, f"文件列表不一致（缺 {missing}，多 {extra}）"
    for rel, size in a.items():
        if b[rel] != size:
            return False, f"文件大小不一致：{rel}（{size} != {b[rel]}）"
    return True, ""


def _unique_path(path):
    """path 已存在时在后面加序号，避免覆盖上一次留下的备份。"""
    if not os.path.exists(path):
        return path
    i = 2
    while os.path.exists(f"{path}.{i}"):
        i += 1
    return f"{path}.{i}"


def _rmtree_quiet(path):
    shutil.rmtree(path, ignore_errors=True)


# ---------------------------------------------------------------------------
# 搬迁
# ---------------------------------------------------------------------------
def migrate_dir(old, new):
    """把目录 old 搬到 new。返回 (status, message)：
      "none"     旧位置没有数据，不用搬；
      "skipped"  新位置已有数据，不动（旧位置原样保留）；
      "migrated" 已搬完并校验通过，旧目录改名为 .migrated；
      "failed"   搬迁失败，旧数据完好无损，新位置没有半成品。
    """
    try:
        if os.path.realpath(old) == os.path.realpath(new):
            return "none", "新旧位置相同"
        if not _has_data(old):
            return "none", "旧位置没有数据"
        if not _is_empty_or_missing(new):
            return "skipped", "新位置已有数据，保持不动（旧位置原样保留）"

        tmp = new + TMP_SUFFIX
        _rmtree_quiet(tmp)                       # 上次中断留下的半成品：重来
        os.makedirs(os.path.dirname(new), exist_ok=True)
        try:
            _copy_tree(old, tmp)
            ok, why = _verify(old, tmp)
            if not ok:
                raise OSError(f"复制后校验失败：{why}")
            if os.path.isdir(new):               # 新位置是空目录：先删掉才能改名
                os.rmdir(new)
            os.replace(tmp, new)                 # 原子改名：要么整个目录都在，要么都不在
        except BaseException:
            _rmtree_quiet(tmp)
            raise

        backup = _unique_path(old + MIGRATED_SUFFIX)
        try:
            os.replace(old, backup)
        except OSError as e:
            # 数据已经完整在新位置了；旧目录改名失败（被占用等）只是留着没处理，不算失败
            return "migrated", f"已搬到新位置；旧目录改名失败，请手动处理（{e}）"
        return "migrated", f"已搬到新位置；旧目录已改名为 {os.path.basename(backup)}，确认无误后可手动删除"
    except OSError as e:
        return "failed", f"{type(e).__name__}: {e}"


def migrate_file(old, new):
    """把单个文件（日历缓存）搬到新位置。语义同 migrate_dir，但失败 / 已有时更简单：缓存可重新获取。"""
    try:
        if os.path.realpath(old) == os.path.realpath(new):
            return "none", "新旧位置相同"
        if not os.path.isfile(old):
            return "none", "旧位置没有文件"
        if os.path.exists(new):
            return "skipped", "新位置已有文件，保持不动"
        os.makedirs(os.path.dirname(new), exist_ok=True)
        tmp = new + ".tmp"
        shutil.copy2(old, tmp)
        if os.path.getsize(tmp) != os.path.getsize(old):
            os.remove(tmp)
            return "failed", "复制后大小不一致"
        os.replace(tmp, new)
        os.replace(old, _unique_path(old + MIGRATED_SUFFIX))
        return "migrated", "已搬到新位置"
    except OSError as e:
        return "failed", f"{type(e).__name__}: {e}"


def _apply(key, env_name, old, new, migrate):
    """处理一类数据：环境变量指定了位置则不搬；否则搬迁，并设定本进程生效的目录。"""
    if os.environ.get(env_name):
        res = ("none", f"已用环境变量 {env_name} 指定位置，不搬迁")
    else:
        res = migrate(old, new)
    status, message = res
    with _lock:
        _report[key] = {"status": status, "message": message}
        # 搬迁失败：本次继续用旧位置，数据照常可用；其它情况都用新位置
        # （none/skipped：旧位置没数据或新位置已有数据，新位置就是权威；migrated：已搬完）
        if status == "failed":
            _override[key] = old
        else:
            _override.pop(key, None)
    return res


def migrate_all():
    """后端启动时调用一次：依次处理行情库、复盘文件、日历缓存。绝不抛异常，返回 report()。

    必须在 Flask 开始处理请求、也在任何读写这些目录的代码运行之前调用，否则搬迁期间会有读写。"""
    t0 = time.time()
    _apply("depth", "DEPTH_FILES_DIR", old_depth_dir(), new_depth_dir(), migrate_dir)
    _apply("review", "REVIEW_FILES_DIR", old_review_dir(), new_review_dir(), migrate_dir)
    _apply("calendar", "TRADING_CALENDAR_FILE", old_calendar_file(), new_calendar_file(), migrate_file)
    for key, r in report().items():
        if r["status"] in ("migrated", "failed", "skipped"):
            label = {"depth": "行情库", "review": "复盘文件", "calendar": "交易日历缓存"}[key]
            print(f"[Data] {label}：{r['message']}")
    if any(r["status"] == "migrated" for r in report().values()):
        print(f"[Data] 数据搬迁耗时 {time.time() - t0:.1f} 秒")
    return report()
