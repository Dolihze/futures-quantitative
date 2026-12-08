"""合约代码规范化迁移：把行情库里郑商所 3 位年月合约（MA701）改成 4 位（MA2701）。

为什么要改：龙虎榜库（lhb_seat.db）入库时已把郑商所合约按交易日补成 4 位，行情库如果还是 3 位，
两边的合约代码对不上，按合约关联龙虎榜的功能（如回测策略）就取不到数据。以后新导入的行情在解析时就已经补成 4 位
（见 depth_market.czce_full_symbol），这里只负责把「已经在库里的旧数据」一次性改过来。

改动范围（都是「合约代码」本身，行情内容不变）：
- 行情库 store/<合约>_<日期>.npz：npz 里 _meta.symbol 改成 4 位，文件名也改（MA701_20261102.npz -> MA2701_20261102.npz）；
  台账 .ledger.json 的键和 symbol 随之改。npz 是唯一事实来源（台账丢了会从 npz 重建），所以必须改 npz 本身。
- 自选合约（settings.db 的 depth.watchlist）、回测最近使用（recent.db）：库里存的是行情库合约代码，不改就会指向不存在的合约。
- 旧版联网抓取的龙虎榜库（futures_lhb.db）：键是小写合约，同样改成 4 位，保持和行情库一致。

幂等：已经是 4 位的不动，可重复执行。npz 先写新文件再删旧文件，中途失败不会丢数据（下次执行会接着做）。
目标文件已存在（极少见：旧 3 位和新 4 位数据同时导入过）时不覆盖，保留旧文件并计入 conflicts 供人工处理。
"""
import json
import os
import re
import sqlite3

import numpy as np

from backend.core import depth_market, lhb_store, recent_store, settings_store
from backend.services import tick_cache, tick_store

_PLAIN = re.compile(r'^([A-Za-z]+)(\d)(\d{2})$')


def _first_day(meta):
    days = meta.get('days') or []
    return min(days) if days else ''


def target_symbol(symbol, day):
    """3 位郑商所合约 -> 4 位；其它（含已是 4 位）原样返回。"""
    return depth_market.czce_full_symbol(symbol, day)


def _unit_target(name, old_symbol, new_symbol):
    """单元名 MA701_20261102 -> MA2701_20261102（只替换开头的合约代码）。"""
    safe_old = re.sub(r'[\\/:*?"<>|\s]+', '', old_symbol)
    safe_new = re.sub(r'[\\/:*?"<>|\s]+', '', new_symbol)
    if name.startswith(safe_old + '_'):
        return safe_new + name[len(safe_old):]
    return None


def _rewrite_npz(path, new_symbol, new_path):
    """复制 npz，只改 _meta.symbol；先写临时文件再原子替换到 new_path。"""
    tmp = new_path + '.writing'
    with np.load(path, allow_pickle=False) as z:
        arrays = {k: z[k] for k in z.files}
    meta = json.loads(bytes(arrays['_meta']).decode('utf-8'))
    meta['symbol'] = new_symbol
    arrays['_meta'] = np.frombuffer(json.dumps(meta, ensure_ascii=False).encode('utf-8'), dtype=np.uint8)
    try:
        with open(tmp, 'wb') as fh:
            np.savez_compressed(fh, **arrays)
        os.replace(tmp, new_path)
    except OSError:
        try:
            os.remove(tmp)
        except OSError:
            pass
        raise


def migrate_tick_store(base):
    """迁移行情库。返回 {renamed, skipped, conflicts:[{from,to}], failed:[{name,error}], symbols:{旧: 新}}。"""
    out = {'renamed': 0, 'skipped': 0, 'conflicts': [], 'failed': [], 'symbols': {}}
    with tick_store.write_lock():
        for name, ent in sorted(tick_store.entries(base).items()):
            old = str(ent.get('symbol') or '')
            if not _PLAIN.match(old):
                out['skipped'] += 1
                continue
            new = target_symbol(old, _first_day(ent))
            if new == old:
                out['skipped'] += 1
                continue
            new_name = _unit_target(name, old, new)
            src = tick_store.safe_store_path(base, name)
            dst = tick_store.safe_store_path(base, new_name) if new_name else None
            if src is None or dst is None:
                out['failed'].append({'name': name, 'error': '单元名与合约代码不符，无法改名'})
                continue
            if os.path.exists(dst):
                out['conflicts'].append({'from': name, 'to': new_name})
                continue
            try:
                _rewrite_npz(src, new, dst)
                tick_store.verify_unit(base, new_name)       # 新文件能完整读出才删旧文件
                os.remove(src)
            except Exception as e:  # noqa: BLE001 单个文件失败不影响其它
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
    """按大小写不敏感匹配，保持原有大小写风格：{'MA701': 'MA2701'}，'ma701' -> 'ma2701'。"""
    low = {k.lower(): v for k, v in mapping.items()}
    new = low.get(str(value).lower())
    if new is None:
        return value
    return new.lower() if str(value).islower() else new


def migrate_watchlist(mapping):
    """自选合约。返回改了几个。"""
    cur = settings_store.get(settings_store.KEY_DEPTH_WATCHLIST)
    if not isinstance(cur, list) or not mapping:
        return 0
    seen, out, changed = set(), [], 0
    for s in cur:
        n = _map_symbols(mapping, s)
        changed += n != s
        if n not in seen:
            seen.add(n)
            out.append(n)
    if changed:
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


def migrate_legacy_lhb(mapping):
    """旧版联网抓取的龙虎榜库：futures_lhb / futures_lhb_days 的 symbol（小写）。新键已存在时保留新的、丢弃旧的。"""
    if not mapping:
        return 0
    changed = 0
    try:
        with lhb_store._lock:
            conn = lhb_store._connect()
            with conn:
                for old, new in mapping.items():
                    o, n = old.lower(), new.lower()
                    for table, key in (('futures_lhb', 'trade_date, member'), ('futures_lhb_days', 'trade_date')):
                        cur = conn.execute(f'UPDATE OR IGNORE {table} SET symbol = ? WHERE symbol = ?', (n, o))
                        changed += cur.rowcount
                        conn.execute(f'DELETE FROM {table} WHERE symbol = ?', (o,))   # 冲突没改成的旧行
    except (sqlite3.Error, OSError) as e:
        print(f'[SymbolMigration] 旧版龙虎榜库迁移失败：{e}')
    return changed


def run(base):
    """执行全部迁移，返回汇总。关联数据（自选 / 最近使用 / 旧龙虎榜）按本次行情库改名的映射一起改。"""
    res = migrate_tick_store(base)
    mapping = res['symbols']
    res['watchlist'] = migrate_watchlist(mapping)
    res['recent'] = migrate_recent(mapping)
    res['legacyLhb'] = migrate_legacy_lhb(mapping)
    return res
