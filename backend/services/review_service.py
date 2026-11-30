"""交易复盘服务：review_files 文件夹管理、解析结果内存缓存、多文件合并。

不依赖 Flask 请求对象，路由层负责把异常/结果转成 HTTP 响应。
"""
import os
import threading
import uuid
from collections import OrderedDict

from backend import config
from backend.core import review, review_store

# 解析后的交易记录放在内存缓存里（reviewId 是临时的，sidecar 重启即失效）。
# 最多保留最近 5 份，避免反复切换文件导致内存无限增长。
REVIEW_CACHE = OrderedDict()
REVIEW_CACHE_MAX = 5

# 导入过的交易记录文件保存在这个文件夹里（开发模式 = 项目根目录，打包后 = 可执行文件同级目录）。
# 里面是个人交易数据，已加入 .gitignore。环境变量 REVIEW_FILES_DIR 可以改位置（测试用）。
REVIEW_FILES_DIRNAME = 'review_files'
REVIEW_EXTS = ('.xlsx', '.xls', '.csv')

# 每个文件的解析结果缓存：name -> ((size, mtime_ns), ReviewResult | 错误说明 str)。
# 「数据库管理」的文件列表（要元信息）和「账户总览」（要全部成交记录）以前各解析一遍 Excel，现在共用这一份：
# 谁先来谁解析，另一个直接复用。文件大小 / 修改时间变了（导入 / 覆盖 / 手动改动）自动重新解析。
# 交易记录文件很小（实测每个几十 KB，解析结果 < 0.2MB），全部放内存不占压力；失败的文件也缓存（str），不反复解析。
_PARSED_CACHE = {}
_parsed_lock = threading.RLock()
_REVIEW_ALL_CACHE = {"sig": None, "id": None, "warnings": [], "skipped": [], "fileCount": 0}


def review_files_dir():
    return os.environ.get('REVIEW_FILES_DIR') or os.path.join(config.BASE_DIR, REVIEW_FILES_DIRNAME)


def safe_review_path(name):
    """把界面传来的文件名换成 review_files 里的真实路径；名字不合法（含路径、越出文件夹）返回 None。"""
    if not name or name != os.path.basename(name) or name in ('.', '..'):
        return None
    if not name.lower().endswith(REVIEW_EXTS):
        return None
    root = os.path.realpath(review_files_dir())
    path = os.path.realpath(os.path.join(root, name))
    if os.path.dirname(path) != root:
        return None
    return path


def is_review_file(root, name):
    """跳过 Excel 锁文件（~$ 开头）、隐藏文件、子文件夹和不支持的类型。"""
    path = os.path.join(root, name)
    return not (name.startswith(('~$', '.')) or not os.path.isfile(path) or not name.lower().endswith(REVIEW_EXTS))


def cache_records(records):
    """把解析结果放进缓存，返回 reviewId，并淘汰最旧的。"""
    review_id = uuid.uuid4().hex
    REVIEW_CACHE[review_id] = records
    while len(REVIEW_CACHE) > REVIEW_CACHE_MAX:
        REVIEW_CACHE.popitem(last=False)
    return review_id


def list_files():
    """review_files 里的文件列表（最近修改的在前）。文件夹不存在时返回空列表。"""
    root = review_files_dir()
    files = []
    if os.path.isdir(root):
        for name in os.listdir(root):
            if not is_review_file(root, name):
                continue
            st = os.stat(os.path.join(root, name))
            files.append({"name": name, "size": st.st_size, "mtime": int(st.st_mtime)})
    files.sort(key=lambda x: (-x["mtime"], x["name"]))
    return files


def parsed_file(name, path):
    """取一个交易记录文件的解析结果，按 (大小, 修改时间) 判断文件有没有变。

    查找顺序：内存缓存 -> 数据库（review_trades.db，入过库的文件重启后直接读库）-> 解析 Excel（并入库）。
    返回 ReviewResult；解析不了返回错误说明（str）。列表（file_meta）和总览（all_records）共用这份结果。
    """
    st = os.stat(path)
    sig = (st.st_size, st.st_mtime_ns)
    with _parsed_lock:
        hit = _PARSED_CACHE.get(name)
        if hit and hit[0] == sig:
            return hit[1]
    res = review_store.load(name, st.st_size, st.st_mtime_ns)
    if res is None:
        try:
            with open(path, 'rb') as fh:
                res = review.analyze(fh.read(), name)
        except review.ReviewParseError as e:
            res = str(e)
        except Exception as e:
            res = f"读取失败：{e}"
        if not isinstance(res, str):
            review_store.save(name, st.st_size, st.st_mtime_ns, res)
    with _parsed_lock:
        _PARSED_CACHE[name] = (sig, res)
    return res


def remember_parsed(name, path, result):
    """上传 / 打开时已经解析过文件内容：记进内存缓存并入库，之后列表和总览不用再读这个文件。"""
    try:
        st = os.stat(path)
    except OSError:
        return
    with _parsed_lock:
        _PARSED_CACHE[name] = ((st.st_size, st.st_mtime_ns), result)
    stored = review_store.get_meta(name)
    if stored is None or (stored["size"], stored["mtimeNs"]) != (st.st_size, st.st_mtime_ns):
        review_store.save(name, st.st_size, st.st_mtime_ns, result)


def forget_file(name):
    """文件被删除：清掉内存缓存和数据库里它的全部数据。"""
    with _parsed_lock:
        _PARSED_CACHE.pop(name, None)
    review_store.remove(name)


def find_overlaps(name, days):
    """找出 review_files 里和新文件冲突的旧文件：同名，或包含新文件的任一交易日。

    返回 [{"name", "days": [重叠的交易日]}]（同名文件即使没有重叠交易日也会列出，days 为空）。
    目前每个文件是单日交易记录，重叠就意味着同一天重复导入：确认后整个旧文件被删除、由新文件取代。
    解析不了的旧文件不参与（没有交易日可比），同名的除外。
    """
    root = review_files_dir()
    if not os.path.isdir(root):
        return []
    new_days = set(days)
    own = os.path.basename(safe_review_path(name) or name).lower()   # Windows 文件名不区分大小写
    out = []
    for other in sorted(os.listdir(root)):
        if not is_review_file(root, other):
            continue
        same_name = other.lower() == own
        r = parsed_file(other, os.path.join(root, other))
        shared = [] if isinstance(r, str) else sorted(new_days & set(r.days))
        if same_name or shared:
            out.append({"name": other, "days": shared})
    return out


def file_meta(name, path):
    """交易记录文件的元信息（品种 / 交易日 / 成交手数）。"""
    r = parsed_file(name, path)
    if isinstance(r, str):
        return {"error": r}
    return {"products": r.products, "days": r.days, "tradeCount": int(len(r.records)),
            "start": r.start, "end": r.end, "hasFee": r.has_fee}


def list_files_detail():
    """文件列表 + 每个文件的元信息（数据库管理用）。解析不了的文件带 error 字段。"""
    root = review_files_dir()
    files = []
    if os.path.isdir(root):
        alive = set()
        for name in os.listdir(root):
            if not is_review_file(root, name):
                continue
            path = os.path.join(root, name)
            alive.add(name)
            st = os.stat(path)
            item = {"name": name, "size": st.st_size, "mtime": int(st.st_mtime)}
            item.update(file_meta(name, path))
            files.append(item)
        # 入库时间（台账里的导入时间）：解析成功并入库的文件才有
        ledger = review_store.all_meta()
        for item in files:
            m = ledger.get(item["name"])
            if m and "error" not in item and m["size"] == item["size"]:
                item["importedAt"] = int(m["importedAt"])
        with _parsed_lock:
            for gone in set(_PARSED_CACHE) - alive:   # 文件被删了，清掉缓存
                _PARSED_CACHE.pop(gone, None)
        for gone in set(ledger) - alive:               # Excel 被手动删除后，库里的数据也一并清掉
            review_store.remove(gone)
    files.sort(key=lambda x: (-x["mtime"], x["name"]))
    return files


def all_records():
    """合并 review_files 里所有能解析的文件 -> (reviewId, warnings, skipped, fileCount)。

    文件集合（名字 + 大小 + 修改时间）没变就复用上次的合并结果；变了（导入 / 删除 / 覆盖）才重新解析。
    合并结果放进 REVIEW_CACHE，所以 reviewId 可以直接给 /api/review/curve、/day-trades 用。
    """
    root = review_files_dir()
    entries = []
    if os.path.isdir(root):
        for name in sorted(os.listdir(root)):
            if not is_review_file(root, name):
                continue
            path = os.path.join(root, name)
            st = os.stat(path)
            entries.append((name, path, st.st_size, st.st_mtime_ns))
    sig = tuple((n, s, m) for n, _p, s, m in entries)
    c = _REVIEW_ALL_CACHE
    if c["sig"] == sig and c["id"] in REVIEW_CACHE:
        REVIEW_CACHE.move_to_end(c["id"])
        return c["id"], c["warnings"], c["skipped"], c["fileCount"]

    parts, warnings, skipped = [], [], []
    for name, path, _s, _m in entries:
        r = parsed_file(name, path)   # 和文件列表共用解析结果：列表已经解析过的文件这里不再读 Excel
        if isinstance(r, str):
            skipped.append({"name": name, "error": r})
            continue
        parts.append(r.records)
        warnings += [f"{name}：{w}" for w in r.warnings]
    merged = review.merge_records(parts)
    review_id = cache_records(merged)
    _REVIEW_ALL_CACHE.update(sig=sig, id=review_id, warnings=warnings, skipped=skipped, fileCount=len(parts))
    return review_id, warnings, skipped, len(parts)
