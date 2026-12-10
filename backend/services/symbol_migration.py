"""合约代码规范化迁移：把行情库里的合约代码统一成「全大写 + 郑商所 4 位年月」。

两条规则（和导入时 depth_market.normalize_symbol 完全一致）：
- 全大写：CSV 里的合约代码大小写不统一（fu2701 / AP2701 混着来），库里按精确字符串当合约，要统一成 FU2701 / AP2701。
- 郑商所 3 位年月补成 4 位（MA701 -> MA2701）：龙虎榜库（lhb_seat.db）入库时已把郑商所合约补成 4 位并全大写，
  行情库和它写法一致，按合约关联龙虎榜的功能（如回测策略）才能取到数据。

以后新导入的行情在解析时就已经规范化，这里只负责把「已经在库里的旧数据」一次性改过来。

改动范围（都是「合约代码」本身，行情内容不变）：
- 行情库 store/<合约>_<日期>.npz：npz 里 _meta.symbol 改成规范写法，文件名也改（fu2701_20261102.npz -> FU2701_20261102.npz）；
  台账 .ledger.json 的键和 symbol 随之改。npz 是唯一事实来源（台账丢了会从 npz 重建），所以必须改 npz 本身。
- 自选合约（settings.db 的 depth.watchlist）、回测最近使用（recent.db）：库里存的是行情库合约代码，不改就会指向不存在的合约。

幂等：已经规范的不动，可重复执行。
- 文件名不同（MA701 -> MA2701）：先写新文件再删旧文件，中途失败不会丢数据（下次执行会接着做）。
- 只有大小写不同（fu2701 -> FU2701）：Windows / macOS 文件系统不区分大小写，新旧是同一个文件，
  不能「先写新再删旧」（会把新文件一起删掉），改为「写临时文件 -> 删旧 -> 临时文件改名」。
目标文件已存在（极少见：新旧写法的数据都导入过）时不覆盖，保留旧文件并计入 conflicts 供人工处理。
"""
import json
import os
import re
import zipfile

import numpy as np

from backend.core import depth_market, recent_store, settings_store
from backend.services import tick_cache, tick_store


def _first_day(meta):
    days = meta.get('days') or []
    return min(days) if days else ''


def target_symbol(symbol, day):
    """规范写法：全大写；郑商所 3 位年月补成 4 位；已规范的原样返回。"""
    return depth_market.normalize_symbol(symbol, day)


def _unit_target(name, old_symbol, new_symbol):
    """单元名 fu701_20261102 -> FU2701_20261102（只替换开头的合约代码；前缀按原样匹配）。"""
    safe_old = re.sub(r'[\\/:*?"<>|\s]+', '', old_symbol)
    safe_new = re.sub(r'[\\/:*?"<>|\s]+', '', new_symbol)
    if name.startswith(safe_old + '_'):
        return safe_new + name[len(safe_old):]
    return None


def _verify_file(path):
    """校验 npz 压缩包每个成员都能完整解出，且元数据可读（和 tick_store.verify_unit 同一标准，但按路径）。"""
    with zipfile.ZipFile(path) as zf:
        bad = zf.testzip()
        if bad is not None:
            raise tick_store.StoreError(f'库文件损坏（{bad}）')
    with np.load(path, allow_pickle=False) as z:
        return tick_store._read_meta(z)


def _rewrite_npz(path, new_symbol, new_path):
    """复制 npz，只改 _meta.symbol；先写临时文件再原子替换到 new_path。"""
    tmp = new_path + '.writing'
    _write_with_symbol(path, new_symbol, tmp)
    try:
        os.replace(tmp, new_path)
    except OSError:
        _silent_remove(tmp)
        raise


def _write_with_symbol(path, new_symbol, tmp):
    """读 path，把 _meta.symbol 改成 new_symbol，写到 tmp（失败时清掉 tmp 再抛）。"""
    with np.load(path, allow_pickle=False) as z:
        arrays = {k: z[k] for k in z.files}
    meta = json.loads(bytes(arrays['_meta']).decode('utf-8'))
    meta['symbol'] = new_symbol
    arrays['_meta'] = np.frombuffer(json.dumps(meta, ensure_ascii=False).encode('utf-8'), dtype=np.uint8)
    try:
        with open(tmp, 'wb') as fh:
            np.savez_compressed(fh, **arrays)
    except OSError:
        _silent_remove(tmp)
        raise


def _silent_remove(path):
    try:
        os.remove(path)
    except OSError:
        pass


def _literal_path(base, name):
    """单元名 -> store 里的路径，【不】经过 realpath：大小写不敏感的文件系统上 realpath 会把路径
    还原成磁盘上已有文件的大小写（FU2701 -> fu2701），改名就永远改不掉。名字合法性仍由 safe_store_path 把关。"""
    if tick_store.safe_store_path(base, name) is None:
        return None
    return os.path.join(os.path.realpath(tick_store.store_dir(base)), name + tick_store.STORE_EXT)


def _rename_case_only(base, src, new_symbol, new_name):
    """只有大小写不同的改名（fu2701_X.npz -> FU2701_X.npz）。

    大小写不敏感的文件系统（Windows / macOS 默认）上新旧名字指向同一个文件，不能「先写新再删旧」。
    做法：写临时文件（和旧文件互不相干的名字）-> 校验能读出 -> 删旧 -> 临时文件改成新名（用字面路径，保证新大小写生效）。
    中途失败：删旧之前失败，旧文件完好并清掉临时文件；删旧之后只剩 .writing 文件（已校验的完整数据，
    扩展名不是 .npz，不会被台账对账当成库文件），改名这一步失败极少见，此时再试一次即可恢复。
    """
    dst = _literal_path(base, new_name)
    tmp = dst + '.writing'
    _write_with_symbol(src, new_symbol, tmp)
    try:
        _verify_file(tmp)
        os.remove(src)
        os.replace(tmp, dst)
    except Exception:
        if os.path.exists(src):            # 旧文件还在：清掉临时文件，保持原状
            _silent_remove(tmp)
        raise


def _store_names(base):
    """store 目录里实际存在的文件名（不含扩展名），用来做真正区分大小写的冲突判断。"""
    sdir = tick_store.store_dir(base)
    ext = tick_store.STORE_EXT
    try:
        return {fn[:-len(ext)] for fn in os.listdir(sdir) if fn.lower().endswith(ext)}
    except OSError:
        return set()


def migrate_tick_store(base):
    """迁移行情库。返回 {renamed, skipped, conflicts:[{from,to}], failed:[{name,error}], symbols:{旧: 新}}。"""
    out = {'renamed': 0, 'skipped': 0, 'conflicts': [], 'failed': [], 'symbols': {}}
    with tick_store.write_lock():
        for name, ent in sorted(tick_store.entries(base).items()):
            old = str(ent.get('symbol') or '')
            new = target_symbol(old, _first_day(ent)) if old else old
            if not old or new == old:
                out['skipped'] += 1
                continue
            new_name = _unit_target(name, old, new)
            src = tick_store.safe_store_path(base, name)
            dst = tick_store.safe_store_path(base, new_name) if new_name else None
            if src is None or dst is None:
                out['failed'].append({'name': name, 'error': '单元名与合约代码不符，无法改名'})
                continue
            case_only = new_name.lower() == name.lower()
            if not case_only and os.path.exists(dst):
                out['conflicts'].append({'from': name, 'to': new_name})
                continue
            if case_only and new_name in _store_names(base):
                # 区分大小写的文件系统上，新写法的文件已经存在：不覆盖，留给人工处理
                out['conflicts'].append({'from': name, 'to': new_name})
                continue
            try:
                if case_only:
                    _rename_case_only(base, src, new, new_name)
                else:
                    _rewrite_npz(src, new, dst)
                    tick_store.verify_unit(base, new_name)       # 新文件能完整读出才删旧文件
                    os.remove(src)
            except Exception as e:  # noqa: BLE001 单个文件失败不影响其它
                if not case_only:
                    try:
                        if os.path.exists(dst) and os.path.exists(src):
                            os.remove(dst)
                    except OSError:
                        pass
                out['failed'].append({'name': name, 'error': str(e)})
                continue
            out['renamed'] += 1
            out['symbols'][old] = new
        tick_store.reset_state()          # 台账重新和目录对账（npz 的 _meta 是事实来源）
        tick_store.entries(base)
    tick_cache.clear()
    return out


def _map_symbols(mapping, value):
    """把关联数据里的合约代码改成规范写法。

    1. 本次行情库改过名的（{'MA701': 'MA2701', 'fu2701': 'FU2701'}）：按大小写不敏感匹配，直接取映射结果
       （郑商所 3 位补 4 位要靠交易日，只有行情库知道，所以优先用映射）；
    2. 其余（行情库里没有的合约，或行情库早已规范、关联数据里还是小写）：只做全大写。
       不带交易日没法补郑商所的年份，所以这里不碰 3 位 / 4 位。
    """
    low = {k.lower(): v for k, v in mapping.items()}
    new = low.get(str(value).strip().lower())
    if new is not None:
        return new
    return depth_market.normalize_symbol(value)


def migrate_watchlist(mapping):
    """自选合约。返回改了几个。改完去重（大小写不同的同一合约合并成一个，保留先后顺序）。"""
    cur = settings_store.get(settings_store.KEY_DEPTH_WATCHLIST)
    if not isinstance(cur, list):
        return 0
    seen, out, changed = set(), [], 0
    for s in cur:
        n = _map_symbols(mapping, s) if isinstance(s, str) else s
        changed += n != s
        if n not in seen:
            seen.add(n)
            out.append(n)
    if changed or len(out) != len(cur):
        settings_store.set(settings_store.KEY_DEPTH_WATCHLIST, out)
    return changed


def migrate_recent(mapping):
    """回测最近使用的合约。返回改了几个。"""
    items = recent_store.recent(recent_store.KIND_BACKTEST_SYMBOL)
    changed = 0
    for s in reversed(items):                 # 从最旧到最新，touch 后顺序不变
        n = _map_symbols(mapping, s)
        if n != s:
            recent_store.remove(recent_store.KIND_BACKTEST_SYMBOL, s)
            recent_store.touch(recent_store.KIND_BACKTEST_SYMBOL, n)
            changed += 1
    return changed


def run(base):
    """执行全部迁移，返回汇总。关联数据（自选 / 最近使用）按本次行情库改名的映射一起改。"""
    res = migrate_tick_store(base)
    mapping = res['symbols']
    res['watchlist'] = migrate_watchlist(mapping)
    res['recent'] = migrate_recent(mapping)
    return res
