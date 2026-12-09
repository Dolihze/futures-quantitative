"""全量行情压缩包批量导入：从「YYYYMM / YYYYMMDD / 合约.zip」嵌套压缩包里挑出指定品种的全部合约 CSV。

压缩包结构（每一层既可能是文件夹，也可能是同名 zip）：

    全量数据.zip
    └── 202611/                  月份，YYYYMM
        ├── 20261102/            交易日，YYYYMMDD（文件夹，或 20261102.zip）
        │   ├── fu2611.zip       某个合约当天的数据，里面是一份 CSV
        │   ├── fu2701.zip
        │   └── rb2610.zip       其他品种，忽略
        └── 20261103/ ...

只处理文件名为「<品种><数字>.zip」（如 fu2611.zip）的成员；CSV 的格式、改名规则（合约名_YYYYMMDD.csv）
和单文件导入完全一致，直接复用 depth_market.canonical_name。
"""
import io
import os
import re
import shutil
import tempfile
import threading
import time
import uuid
import zipfile

try:   # RAR 支持：rarfile 只是个封装，真正解压要靠系统里的 unrar / 7z / bsdtar（见 _rar_ready）
    import rarfile
except ImportError:   # pragma: no cover
    rarfile = None

from backend.core import depth_market
from backend.services import depth_service as svc
from backend.services import tick_store

# 防 zip 炸弹：单个合约 CSV 解压后的上限；嵌套 zip（月/日这一层）本身解压后的上限
MAX_CSV_BYTES = 500 * 1024 * 1024
MAX_NESTED_ZIP_BYTES = 2 * 1024 * 1024 * 1024
MAX_DEPTH = 6   # 嵌套层数上限，防止循环 / 恶意套娃
LEDGER_FLUSH_EVERY = 20   # 批量导入每入库这么多份，把台账落盘一次

_MONTH_RE = re.compile(r'^\d{6}$')
_DAY_RE = re.compile(r'^\d{8}$')

OVERWRITE_MODES = ('skip', 'overwrite')

ARCHIVE_EXTS = ('.zip', '.rar')   # 最外层支持的压缩包格式；内层（月 / 日 / 合约）仍然是 zip


class ArchiveError(Exception):
    """压缩包整体无法处理（不是 zip / rar、损坏、没有找到数据等）。"""


def is_archive_name(name):
    return (name or '').lower().endswith(ARCHIVE_EXTS)


_RAR_MAGIC = (b'Rar!\x1a\x07\x00', b'Rar!\x1a\x07\x01\x00')   # RAR 4.x / 5.x
# 压缩包损坏时各库抛出的异常（RAR 的 rarfile.Error 含 RarCannotExec 等，也一并当作打不开）
_RAR_ERRORS = (rarfile.Error,) if rarfile else ()
_BAD_ARCHIVE = (zipfile.BadZipFile,) + _RAR_ERRORS
_rar_tool_error = None     # rarfile 找不到解压工具时非空
_rar_tool_checked = False


_RAR_HINT = '请安装 WinRAR（UnRAR）、7-Zip 或 unar 并加入 PATH，或者先把 .rar 转成 .zip 再导入'


def _rar_ready():
    """配置 rarfile 的解压工具（unrar / unar / 7z）；缺 rarfile 组件时抛 ArchiveError。结果缓存。

    找不到工具不在这里报错：rarfile 对「存储」(不压缩) 的成员直接读文件，不需要外部工具；只有压缩过的成员
    才会在读取时抛 RarCannotExec，由 _read_member 转成带安装说明的 ArchiveError。

    不用系统自带的 tar（bsdtar）兜底：libarchive 会把 RAR 里内容是 zip 的成员透明解压（fu2611.zip -> fu2611.csv），
    丢掉本功能依赖的「内层仍是 zip」结构，结果是错的；rarfile 的 bsdtar 后端同样有这个问题，所以也禁用。
    """
    global _rar_tool_checked
    if rarfile is None:
        raise ArchiveError(f'服务器缺少 rarfile 组件，无法解压 .rar；{_RAR_HINT}')
    if not _rar_tool_checked:
        _rar_tool_checked = True
        try:
            rarfile.tool_setup(unrar=True, unar=True, bsdtar=False, sevenzip=True, sevenzip2=True)
        except rarfile.RarCannotExec:
            pass   # 没装也能读存储模式的 RAR；压缩模式的成员读取时再报错


def _open_archive(path):
    """按文件头（不信任扩展名）打开最外层压缩包：zip -> ZipFile，rar -> RarFile。两者接口兼容。"""
    try:
        with open(path, 'rb') as fh:
            head = fh.read(8)
    except OSError as e:
        raise ArchiveError(f'无法读取压缩包：{e}')
    if any(head.startswith(m) for m in _RAR_MAGIC):
        _rar_ready()
        try:
            return rarfile.RarFile(path)
        except rarfile.NeedFirstVolume:
            raise ArchiveError('这是分卷 RAR 的后续分卷，请选择第一个分卷（.part1.rar / .rar）')
        except rarfile.PasswordRequired:
            raise ArchiveError('RAR 压缩包有密码，暂不支持加密压缩包')
        except rarfile.Error as e:
            raise ArchiveError(f'RAR 压缩包已损坏或无法打开：{e}')
    try:
        return zipfile.ZipFile(path)
    except zipfile.BadZipFile:
        raise ArchiveError('不是有效的 zip / rar 压缩文件（只支持 .zip 和 .rar）')

def normalize_product(product):
    """品种代码规范化：只留字母，小写。非法返回空串。"""
    p = (product or '').strip().lower()
    return p if re.fullmatch(r'[a-z]{1,4}', p) else ''


def normalize_products(products):
    """品种列表规范化：接受列表或逗号 / 空白分隔的字符串，去重保序；任一项非法抛 ArchiveError。"""
    if isinstance(products, str):
        products = [products]
    out = []
    for item in products or []:
        for raw in re.split(r'[,\s，、]+', item or ''):   # 每一项也可能是逗号分隔的多个品种
            if not raw:
                continue
            p = normalize_product(raw)
            if not p:
                raise ArchiveError(f'品种代码不合法：{raw}')
            if p not in out:
                out.append(p)
    return out


def contract_pattern(products):
    """匹配「品种+数字」合约文件名（不含扩展名），如 fu2611；品种后必须直接跟数字，避免 fu 误匹配 fut2611。
    products 可以是单个品种字符串，也可以是列表（多个品种合成一个正则，压缩包只需扫描一遍）。"""
    if isinstance(products, str):
        products = [products]
    alts = '|'.join(re.escape(p) for p in products)
    return re.compile(rf'^(?:{alts})\d{{3,4}}$', re.IGNORECASE)


def _clean_parts(name):
    """压缩包成员路径 -> 去掉空段 / 当前目录的分段列表；含 .. 或绝对路径的返回 None（zip-slip 防护）。"""
    norm = name.replace('\\', '/')
    if norm.startswith('/') or re.match(r'^[A-Za-z]:', norm):
        return None
    parts = [p for p in norm.split('/') if p not in ('', '.')]
    if any(p == '..' for p in parts):
        return None
    return parts


def _is_junk(parts):
    return any(p.startswith('__MACOSX') or p == '.DS_Store' or p.startswith('._') for p in parts)


def _read_member(zf, info, limit):
    """读取 zip 成员内容，超过 limit 抛 ArchiveError（按实际读取量判断，不信任头部声明的大小）。"""
    if info.file_size > limit:
        raise ArchiveError(f'「{info.filename}」解压后超过 {limit // 1024 // 1024}MB，已拒绝')
    try:
        with zf.open(info) as fh:
            data = fh.read(limit + 1)
    except _RAR_ERRORS as e:   # 仅 RAR 会走到这里；zip 的读取错误照旧向上抛
        if rarfile is not None and isinstance(e, rarfile.RarCannotExec):
            raise ArchiveError(f'RAR 压缩包使用了压缩模式，需要解压工具才能读取；{_RAR_HINT}')
        if rarfile is not None and isinstance(e, (rarfile.PasswordRequired, rarfile.RarWrongPassword)):
            raise ArchiveError('RAR 压缩包有密码，暂不支持加密压缩包')
        raise ArchiveError(f'RAR 读取失败（「{info.filename}」）：{e}')
    if len(data) > limit:
        raise ArchiveError(f'「{info.filename}」解压后超过 {limit // 1024 // 1024}MB，已拒绝')
    return data


def _extract_csv(inner_bytes, member_label):
    """合约 zip（fu2611.zip）的内容 -> (csv 字节, csv 原文件名)。里面应当只有一份 CSV。"""
    try:
        zf = zipfile.ZipFile(io.BytesIO(inner_bytes))
    except zipfile.BadZipFile:
        raise ArchiveError(f'「{member_label}」不是有效的 zip 文件')
    with zf:
        csvs = []
        for info in zf.infolist():
            parts = _clean_parts(info.filename)
            if info.is_dir() or not parts or _is_junk(parts):
                continue
            if parts[-1].lower().endswith('.csv'):
                csvs.append((info, parts[-1]))
        if not csvs:
            raise ArchiveError(f'「{member_label}」里没有 CSV 文件')
        # 正常只会有一份；万一有多份，取最大的那份（其余多半是说明文件）
        info, csv_name = max(csvs, key=lambda x: x[0].file_size)
        return _read_member(zf, info, MAX_CSV_BYTES), csv_name


def _walk(zf, depth, pattern, label_prefix):
    """遍历一个 zip，逐个产出命中的合约成员 (label, 合约 zip 字节)。

    label 形如「202611/20261102/fu2611.zip」，用于结果展示。月 / 日这一层如果本身被打成了 zip
    （如 202611.zip、20261102.zip），解开继续往里找；解开的内层只存在于内存，用完即释放。
    """
    infos = []
    for info in zf.infolist():
        if info.is_dir():
            continue
        parts = _clean_parts(info.filename)
        if not parts or _is_junk(parts):
            continue
        stem, ext = os.path.splitext(parts[-1])
        if ext.lower() != '.zip':
            continue
        infos.append(('/'.join(label_prefix + parts), parts, stem, info))
    infos.sort(key=lambda x: x[0])   # YYYYMM/YYYYMMDD 字典序即时间序

    for label, parts, stem, info in infos:
        if pattern.match(stem):
            yield label, _read_member(zf, info, MAX_NESTED_ZIP_BYTES)
        elif (_MONTH_RE.match(stem) or _DAY_RE.match(stem)) and depth < MAX_DEPTH:
            data = _read_member(zf, info, MAX_NESTED_ZIP_BYTES)
            try:
                inner = zipfile.ZipFile(io.BytesIO(data))
            except zipfile.BadZipFile:
                continue
            del data
            with inner:
                yield from _walk(inner, depth + 1, pattern, label_prefix + parts[:-1] + [stem])


def _count_hits(zf, depth, pattern):
    """只数命中的合约成员个数（不读取合约 zip 内容），用于进度条的总数。
    月 / 日层是 zip 时需要解开才能数，所以这一步对「全是文件夹」的压缩包几乎瞬间完成。"""
    n = 0
    for info in zf.infolist():
        if info.is_dir():
            continue
        parts = _clean_parts(info.filename)
        if not parts or _is_junk(parts):
            continue
        stem, ext = os.path.splitext(parts[-1])
        if ext.lower() != '.zip':
            continue
        if pattern.match(stem):
            n += 1
        elif (_MONTH_RE.match(stem) or _DAY_RE.match(stem)) and depth < MAX_DEPTH:
            try:
                inner = zipfile.ZipFile(io.BytesIO(_read_member(zf, info, MAX_NESTED_ZIP_BYTES)))
            except zipfile.BadZipFile:
                continue
            with inner:
                n += _count_hits(inner, depth + 1, pattern)
    return n


class _Run:
    """一次导入（可能包含多个压缩包）的累计状态：计数、逐项结果、进度。"""

    def __init__(self, products, on_exists, progress, total):
        self.products = products
        self.on_exists = on_exists
        self.progress = progress
        self.total = total             # 所有压缩包命中的合约文件总数（用于进度条）
        self.matched = 0
        self.per_product = {p: 0 for p in products}
        self.counts = {'imported': 0, 'overwritten': 0, 'skipped': 0, 'failed': 0}
        self.contracts = set()
        self.items = []
        self.seen_names = set()        # 本次导入中已处理的目标文件名：同一天重复出现（含不同压缩包之间）只取第一份
        self.since_flush = 0
        # 合约文件名 -> 品种：用最长的前缀匹配（如同时选 a 和 ag 时，ag2612 属于 ag 而不是 a）
        self._by_len = sorted(products, key=len, reverse=True)

    def product_of_label(self, label):
        stem = os.path.splitext(label.rsplit('/', 1)[-1])[0].lower()
        return next((p for p in self._by_len if re.fullmatch(rf'{re.escape(p)}\d{{3,4}}', stem)), '')

    def add(self, label, status, name='', message='', symbol=''):
        self.items.append({'label': label, 'status': status, 'name': name, 'message': message, 'symbol': symbol})

    def notify(self, label):
        """开始处理第 matched 份（done = matched - 1）时回调。"""
        if self.progress:
            self.progress(self.matched - 1, self.total, label)


def _import_hits(outer, pattern, run, prefix=''):
    """遍历一个已打开的压缩包，把命中的合约逐个导入。prefix 用于多压缩包时在 label 前标明来源。"""
    root = svc.depth_files_dir()
    counts = run.counts
    for label, inner_bytes in _walk(outer, 0, pattern, []):
        label = prefix + label
        run.matched += 1
        owner = run.product_of_label(label)
        if owner:
            run.per_product[owner] += 1
        run.notify(label)
        try:
            csv_bytes, csv_name = _extract_csv(inner_bytes, label)
            meta = depth_market.peek_meta(csv_bytes, csv_name)
            name = depth_market.canonical_name(csv_bytes, csv_name, '.csv', meta)   # 复用 meta，不再解析第二遍
        except depth_market.DepthParseError as e:
            counts['failed'] += 1
            run.add(label, 'failed', message=str(e))
            continue
        except ArchiveError as e:
            counts['failed'] += 1
            run.add(label, 'failed', message=str(e))
            continue
        except Exception as e:  # noqa: BLE001
            counts['failed'] += 1
            run.add(label, 'failed', message=f'读取失败：{e}')
            continue

        symbol = str(meta['symbol'])
        unit = svc.unit_name(name)
        if tick_store.safe_store_path(root, unit) is None:
            counts['failed'] += 1
            run.add(label, 'failed', unit, f'名称不合法：{unit}')
            continue
        if unit in run.seen_names:
            counts['skipped'] += 1
            run.add(label, 'skipped', unit, '压缩包内重复的数据，已忽略', symbol)
            continue
        run.seen_names.add(unit)

        existed = svc.unit_exists(unit)
        if run.on_exists != 'overwrite':
            why = svc.already_imported(unit, symbol, meta['days'])
            if why:
                counts['skipped'] += 1
                run.add(label, 'skipped', unit, '已导入过，已跳过', symbol)
                run.contracts.add(symbol)
                continue

        # 已经跳过的数据不再解析（上面只读了元数据）；真正要入库的才做完整解析
        try:
            td = depth_market.parse(csv_bytes, csv_name)
            svc.save_unit(unit, td, source=label, save_ledger=False)   # 先不落盘台账，每隔若干份 / 结束时统一写
            run.since_flush += 1
            if run.since_flush >= LEDGER_FLUSH_EVERY:
                svc.flush_ledger()   # 进程被杀时不至于丢掉前面几百份的台账（npz 虽能重建，但要逐个读，很慢）
                run.since_flush = 0
        except depth_market.DepthParseError as e:
            counts['failed'] += 1
            run.add(label, 'failed', unit, str(e), symbol)
            continue
        except Exception as e:  # noqa: BLE001
            counts['failed'] += 1
            run.add(label, 'failed', unit, f'入库失败：{e}', symbol)
            continue
        if existed:
            counts['overwritten'] += 1
            run.add(label, 'overwritten', unit, '已覆盖', symbol)
        else:
            counts['imported'] += 1
            run.add(label, 'imported', unit, '', symbol)
        run.contracts.add(symbol)


def _no_data_message(products):
    names = '、'.join(products)
    return f'没有找到品种「{names}」的合约数据（应为 YYYYMM/YYYYMMDD/品种+数字.zip 结构，如 {products[0]}2611.zip）'


def import_archives(archives, products, on_exists='skip', progress=None):
    """把一个或多个压缩包（.zip / .rar，内部结构相同）里指定品种的所有合约数据导入 depth_files。

    archives：[(磁盘路径, 展示用原文件名), ...]。
    progress(done, total, label)：可选回调；total 是所有压缩包命中合约文件的总数（先快速扫描一遍得到），
    之后每处理完一份回调一次；多个压缩包时 label 带上「压缩包名 › 」前缀。
    某个压缩包打不开 / 里面没有所选品种不会中断其它压缩包，记在 archives 里；所有压缩包都没导入任何合约才抛 ArchiveError。
    返回 dict：
        products, matched（命中的合约文件数）, imported / overwritten / skipped / failed（计数）,
        perProduct（每个品种命中的文件数，没命中的为 0）, contracts（涉及的合约代码，排序）,
        items（逐个结果：label / status / name / message）,
        archives（逐个压缩包：name / matched / ok / message）
    """
    products = normalize_products(products)
    if not products:
        raise ArchiveError('请选择有效的品种')
    if not archives:
        raise ArchiveError('请选择要导入的压缩包')
    if on_exists not in OVERWRITE_MODES:
        on_exists = 'skip'
    pattern = contract_pattern(products)
    multi = len(archives) > 1

    # 第一遍：逐个打开并数命中数（只打开一遍的小开销，换来准确的总进度条）
    scans = []   # (path, name, 命中数, 错误信息)
    total = 0
    for path, name in archives:
        try:
            with _open_archive(path) as zf:
                n = _count_hits(zf, 0, pattern)
        except ArchiveError as e:
            scans.append((path, name, 0, str(e)))
            continue
        except _BAD_ARCHIVE as e:
            scans.append((path, name, 0, f'压缩包已损坏：{e}'))
            continue
        if n == 0:
            scans.append((path, name, 0, _no_data_message(products)))
        else:
            scans.append((path, name, n, ''))
            total += n

    if total == 0:
        # 没有任何可导入的数据：单个压缩包保持原来的错误文案；多个时汇总每个压缩包的原因
        if not multi:
            raise ArchiveError(scans[0][3])
        raise ArchiveError('所有压缩包都没有可导入的数据：' + '；'.join(f'{n}：{m}' for _, n, _, m in scans))

    run = _Run(products, on_exists, progress, total)
    archive_results = []
    if progress:
        progress(0, total, '')
    try:
        for path, name, n, err in scans:
            if err:
                archive_results.append({'name': name, 'matched': 0, 'ok': False, 'message': err})
                continue
            before = run.matched
            try:
                with _open_archive(path) as zf:
                    _import_hits(zf, pattern, run, prefix=f'{name} › ' if multi else '')
                archive_results.append({'name': name, 'matched': run.matched - before, 'ok': True, 'message': ''})
            except (ArchiveError, *_BAD_ARCHIVE) as e:
                # 中途损坏：已入库的保留，剩下的这个压缩包记为失败，继续下一个
                msg = str(e) if isinstance(e, ArchiveError) else f'压缩包已损坏：{e}'
                archive_results.append({'name': name, 'matched': run.matched - before, 'ok': False, 'message': msg})
                # 没处理完的部分补进度，避免进度条卡在 100% 以下
                run.total = max(run.matched, run.total - (n - (run.matched - before)))
    finally:
        svc.flush_ledger()   # 无论成功 / 中途出错，已入库的数据都要把台账落盘

    if progress:
        progress(run.matched, run.total, '')
    return {'products': products, 'perProduct': run.per_product, 'matched': run.matched,
            'contracts': sorted(run.contracts), 'items': run.items, 'archives': archive_results, **run.counts}


def import_archive(archive_path, products, on_exists='skip', progress=None):
    """单个压缩包的导入（import_archives 的特例，保持原签名）。"""
    return import_archives([(archive_path, os.path.basename(archive_path))], products, on_exists, progress)


# ---------------------------------------------------------------------------
# 后台任务：上传后立即返回 taskId，导入在线程里跑，前端轮询进度
# ---------------------------------------------------------------------------
_TASKS = {}            # taskId -> dict（见 start_task）
_TASKS_LOCK = threading.Lock()
_TASKS_KEEP = 20       # 只保留最近的任务记录


def _prune_tasks():
    finished = [k for k, v in _TASKS.items() if v['status'] != 'running']   # dict 保持插入顺序，最旧的在前
    for k in finished[:max(0, len(finished) - _TASKS_KEEP)]:
        _TASKS.pop(k, None)


def display_name(names):
    """任务 / 结果里展示的压缩包名：单个直接用文件名，多个显示「首个 等 N 个压缩包」。"""
    return names[0] if len(names) == 1 else f'{names[0]} 等 {len(names)} 个压缩包'


def start_task(archives, products, on_exists):
    """启动后台导入，返回 taskId。archives 为 [(临时文件路径, 原文件名), ...]；products 须已规范化。
    临时文件在导入结束后由任务线程删除。"""
    task_id = uuid.uuid4().hex
    names = [n for _, n in archives]
    task = {'id': task_id, 'status': 'running', 'products': list(products), 'originalName': display_name(names),
            'archiveNames': names, 'done': 0, 'total': 0, 'current': '', 'message': '', 'result': None,
            'startedAt': time.time()}
    with _TASKS_LOCK:
        _prune_tasks()
        _TASKS[task_id] = task

    def on_progress(done, total, label):
        task['done'], task['total'], task['current'] = done, total, label

    def run():
        try:
            task['result'] = import_archives(archives, products, on_exists, on_progress)
            task['done'] = task['total'] = task['result']['matched']
            task['status'] = 'done'
        except ArchiveError as e:
            task['status'], task['message'] = 'error', str(e)
        except Exception as e:  # noqa: BLE001
            print(f"[Depth] 批量导入失败: {e}")
            task['status'], task['message'] = 'error', f'批量导入失败：{e}'
        finally:
            for path, _ in archives:
                try:
                    os.remove(path)
                except OSError:
                    pass

    threading.Thread(target=run, name=f'depth-archive-{task_id[:6]}', daemon=True).start()
    return task_id


def get_task(task_id):
    return _TASKS.get(task_id or '')


def latest_task():
    """最近的任务：有运行中的优先返回它，否则返回最后启动的那个（供页面重新进入 / 应用重载后恢复进度）。"""
    with _TASKS_LOCK:
        tasks = list(_TASKS.values())
    running = [t for t in tasks if t['status'] == 'running']
    if running:
        return running[-1]
    return tasks[-1] if tasks else None


def has_running_task():
    return any(t['status'] == 'running' for t in _TASKS.values())


# ---------------------------------------------------------------------------
# 分批上传会话：多个压缩包合计可能几十 GB，而单个请求体有上限（见 app.py），所以前端一个压缩包一个请求，
# 先逐个「暂存」到同一个会话里，全部传完再「提交」启动导入任务。
# ---------------------------------------------------------------------------
_STAGES = {}                 # stageId -> {'files': [(临时路径, 原文件名)], 'at': 最后活动时间}
_STAGES_LOCK = threading.Lock()
STAGE_TTL = 6 * 3600         # 会话超过这么久没有活动就清理（用户传到一半关掉页面的残留）


def _drop_files(files):
    for path, _ in files:
        try:
            os.remove(path)
        except OSError:
            pass


def _sweep_stages_locked():
    now = time.time()
    for sid in [k for k, v in _STAGES.items() if now - v['at'] > STAGE_TTL]:
        _drop_files(_STAGES.pop(sid)['files'])


def stage_new():
    with _STAGES_LOCK:
        _sweep_stages_locked()
        sid = uuid.uuid4().hex
        _STAGES[sid] = {'files': [], 'at': time.time()}
        return sid


def stage_add(stage_id, file_storage, orig_name):
    """把一个上传的压缩包流式存进会话。同名文件（重复上传 / 重试）覆盖旧的。会话不存在抛 KeyError。"""
    with _STAGES_LOCK:
        if stage_id not in _STAGES:
            raise KeyError(stage_id)
        _STAGES[stage_id]['at'] = time.time()
    path = save_upload_to_temp(file_storage)   # 写盘（可能很久）不持锁
    with _STAGES_LOCK:
        st = _STAGES.get(stage_id)
        if st is None:   # 写盘期间会话被取消 / 清理
            _drop_files([(path, orig_name)])
            raise KeyError(stage_id)
        old = [f for f in st['files'] if f[1] == orig_name]
        st['files'] = [f for f in st['files'] if f[1] != orig_name] + [(path, orig_name)]
        st['at'] = time.time()
    _drop_files(old)
    return [n for _, n in st['files']]


def stage_take(stage_id):
    """取走会话里的全部压缩包（会话随之结束，临时文件交给调用方 / 任务线程负责删除）。不存在返回 None。"""
    with _STAGES_LOCK:
        st = _STAGES.pop(stage_id, None)
    return st['files'] if st else None


def stage_cancel(stage_id):
    with _STAGES_LOCK:
        st = _STAGES.pop(stage_id, None)
    if st:
        _drop_files(st['files'])
    return bool(st)


def save_upload_to_temp(file_storage):
    """把上传的压缩包流式写到临时文件（不整体读入内存），返回临时文件路径；调用方负责删除。
    保留原扩展名（.zip / .rar）：个别 RAR 解压工具会按扩展名判断格式。"""
    ext = os.path.splitext(file_storage.filename or '')[1].lower()
    fd, path = tempfile.mkstemp(prefix='depth_archive_', suffix=ext if ext in ARCHIVE_EXTS else '.zip')
    try:
        with os.fdopen(fd, 'wb') as out:
            shutil.copyfileobj(file_storage.stream, out, length=1024 * 1024)
    except Exception:
        try:
            os.remove(path)
        except OSError:
            pass
        raise
    return path
