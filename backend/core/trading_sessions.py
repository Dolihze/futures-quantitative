"""各期货品种的交易时段（日盘 / 夜盘）。

数据放在 data/trading_sessions.json（随应用打包，只读）；用户可在
%LOCALAPPDATA%\\futures-quantitative\\trading_sessions.json 放同名文件整体覆盖（交易所调整时间后不用等发版）。

文件结构：templates（若干种时段模板）+ products（品种代码 -> 模板）。夜盘跨零点的段带 nightTail=true。
时间全部是北京时间，K 线的时间沿用项目约定的 'YYYY-MM-DD HH:MM[:SS]' 字符串。

K 线与时段的对应：
  * 深度行情 K 线的 time 是【开始时间】，回测 / 复盘 K 线的 time 是【结束时间】。
    开始时间 t 落在区间 [start, end) 内；结束时间 t 落在区间 (start, end] 内。用 bar_end=True/False 区分。
  * 集合竞价撮合的 tick（20:59 / 08:59 / 09:29 ...）归入随后开盘的那一段，不单独成段，也不当作时段外。
"""
import json
import os
import re
import threading

from backend import config
from backend.core import db

FILE_NAME = 'trading_sessions.json'
AUCTION_MINUTES = 1   # 开盘前这么多分钟内的 K 线（集合竞价撮合）归入随后开盘的时段

_lock = threading.RLock()
_cache = {'sig': None, 'data': None}


def _user_file():
    return os.path.join(db.data_dir(), FILE_NAME)


def _bundled_file():
    return config.find_data_file('data', FILE_NAME)


def _hm(text):
    """'21:00' -> 1260（从 0 点起算的分钟数）。"""
    h, m = str(text).split(':')
    return int(h) * 60 + int(m)


def _compile(raw):
    """原始 JSON -> 内部结构：每个模板的时段预先算好分钟数；缺字段直接报错，避免静默用错时间。"""
    templates = {}
    for tid, t in raw['templates'].items():
        sessions = []
        for s in t['sessions']:
            start, end = _hm(s['start']), _hm(s['end'])
            tail = bool(s.get('nightTail')) or end <= start
            sessions.append({
                'key': s['key'], 'name': s['name'], 'start': start, 'end': end + (1440 if tail else 0),
                'startText': s['start'], 'endText': s['end'], 'nightTail': tail,
            })
        templates[tid] = {'id': tid, 'name': t.get('name', tid), 'sessions': sessions,
                          'hasNight': any(x['key'] == 'night' for x in sessions)}
    default = raw.get('defaultTemplate')
    if default not in templates:
        raise ValueError(f'defaultTemplate 指向不存在的模板：{default}')
    products = {}
    for code, p in raw['products'].items():
        if p['template'] not in templates:
            raise ValueError(f'品种 {code} 引用了不存在的模板：{p["template"]}')
        products[code.lower()] = {'code': code.lower(), 'name': p.get('name', ''),
                                  'exchange': p.get('exchange', ''), 'template': p['template']}
    return {'meta': raw.get('_meta', {}), 'templates': templates, 'products': products, 'default': default}


def _sig(path):
    try:
        st = os.stat(path)
        return (path, st.st_size, st.st_mtime_ns)
    except OSError:
        return (path, None, None)


def _load():
    """加载并缓存（文件变化自动重读）。用户文件损坏时退回内置文件，内置文件损坏才抛错。"""
    user, bundled = _user_file(), _bundled_file()
    sig = (_sig(user), _sig(bundled))
    with _lock:
        if _cache['sig'] == sig and _cache['data'] is not None:
            return _cache['data']
        data = None
        if os.path.exists(user):
            try:
                with open(user, encoding='utf-8') as f:
                    data = _compile(json.load(f))
                data['source'] = 'user'
            except (OSError, ValueError, KeyError, TypeError) as e:
                print(f'[Sessions] 用户自定义交易时段文件无效，改用内置：{e}')
        if data is None:
            with open(bundled, encoding='utf-8') as f:
                data = _compile(json.load(f))
            data['source'] = 'bundled'
        _cache.update(sig=sig, data=data)
        return data


def reset_cache():
    with _lock:
        _cache.update(sig=None, data=None)


def product_code(symbol):
    """'SHFE.fu2611' / 'FU2611' / 'fu2611.SHFE' / 'lh2609' -> 'fu' / 'lh'（字母部分，小写）。"""
    s = str(symbol or '').strip().lower()
    parts = [p for p in s.split('.') if p]
    # 'SHFE.fu2611' 取最后一段；'fu2611.SHFE'（vt_symbol）取含数字的那一段
    cand = next((p for p in reversed(parts) if re.search(r'\d', p)), parts[-1] if parts else '')
    m = re.match(r'[a-z]+', cand)
    return m.group(0) if m else ''


def get_template(symbol):
    """合约/品种代码 -> 时段模板 dict；品种没收录时返回默认模板（known=False）。"""
    data = _load()
    code = product_code(symbol)
    p = data['products'].get(code)
    tpl = data['templates'][p['template'] if p else data['default']]
    return {**tpl, 'product': code, 'known': p is not None,
            'productName': p['name'] if p else '', 'exchange': p['exchange'] if p else ''}


def describe(symbol):
    """给前端用的精简结构（时段分钟数 + 展示文本）。"""
    t = get_template(symbol)
    return {
        'product': t['product'], 'productName': t['productName'], 'exchange': t['exchange'],
        'known': t['known'], 'template': t['id'], 'templateName': t['name'], 'hasNight': t['hasNight'],
        'sessions': [{'key': s['key'], 'name': s['name'], 'start': s['startText'], 'end': s['endText'],
                      'startMin': s['start'], 'endMin': s['end'], 'nightTail': s['nightTail']}
                     for s in t['sessions']],
    }


def all_products():
    """全部品种 + 时段摘要（设置页 / 排查用）。"""
    data = _load()
    out = []
    for code, p in sorted(data['products'].items()):
        tpl = data['templates'][p['template']]
        out.append({'product': code, 'name': p['name'], 'exchange': p['exchange'], 'template': p['template'],
                    'templateName': tpl['name'], 'hasNight': tpl['hasNight'],
                    'sessions': [f"{s['startText']}-{s['endText']}" for s in tpl['sessions']]})
    return {'products': out, 'meta': data['meta'], 'source': data['source'], 'default': data['default']}


# ---------------------------------------------------------------------------
# K 线 -> 时段
# ---------------------------------------------------------------------------
def _minute_of(time_label):
    """'YYYY-MM-DD HH:MM[:SS]' -> 当天第几分钟（含秒的小数部分不要，按整分处理）。"""
    return int(time_label[11:13]) * 60 + int(time_label[14:16])


def session_index(template, time_label, *, bar_end=False):
    """K 线时间落在模板的第几个时段；不在任何时段内返回 -1。

    bar_end=False：time 是 K 线开始时间，判定区间 [start, end)；
    bar_end=True ：time 是 K 线结束时间，判定区间 (start, end]。
    集合竞价只发生在「夜盘开盘」和「日盘第一节开盘」（中金所 09:25-09:30 也是），撮合产生的
    20:59 / 08:59 / 09:29 等 tick 归入随后开盘的那一段；午后 13:30、小节休息后没有集合竞价，不放宽。
    跨零点的夜盘段：凌晨 00:00~收盘 的分钟数 +1440 后比较。
    """
    m = _minute_of(time_label)
    sessions = template['sessions']
    first_day = next((i for i, s in enumerate(sessions) if s['key'] != 'night'), -1)
    for i, s in enumerate(sessions):
        lead = AUCTION_MINUTES if (s['key'] == 'night' or i == first_day) else 0
        for mm in (m, m + 1440):
            if bar_end:
                if s['start'] < mm <= s['end'] or s['start'] - lead <= mm <= s['start']:
                    return i
            elif s['start'] - lead <= mm < s['end']:
                return i
    return -1


def annotate(symbol, bars, *, bar_end):
    """给 K 线列表逐根标注所属时段，返回 (session 列表, 时段外的根数)。

    session 是和 bars 等长的整数列表（时段下标，-1 = 时段外），不修改 bars。
    """
    tpl = get_template(symbol)
    idx = [session_index(tpl, b['time'], bar_end=bar_end) for b in bars]
    return idx, sum(1 for i in idx if i < 0)


def filter_and_mark(symbol, bars, *, bar_end, time_key='time'):
    """按品种交易时段处理 K 线：剔除时段外的 K 线，给保留下来的每根加 'session'（时段下标）。

    返回 (新 K 线列表, 被剔除的根数, 时段描述 describe(symbol))。不修改传入的 bars / 其中的 dict。
    time_key 是时间字段名（深度行情 / 回测 / 复盘都是 'time'）。
    """
    desc = describe(symbol)
    tpl = get_template(symbol)
    out, dropped = [], 0
    for b in bars:
        si = session_index(tpl, b[time_key], bar_end=bar_end)
        if si < 0:
            dropped += 1
            continue
        nb = dict(b)
        nb['session'] = si
        out.append(nb)
    return out, dropped, desc


def remap_trades(trades, old_bars, new_bars):
    """K 线被时段过滤后，把回测成交的 entryIndex / exitIndex 重映射到新 K 线序号。

    按时间对应（K 线时间唯一）。成交点所在的 K 线若被剔除（时段外），就贴到它之后最近的保留 K 线，
    找不到（在最后一根之后）才返回 None，该笔成交不带下标，调用方丢弃并计数。
    返回 (新成交列表, 丢弃笔数)；不修改入参。
    """
    pos = {b['time']: i for i, b in enumerate(new_bars)}
    # old 下标 -> new 下标：从后往前，让被剔除的 K 线指向其后第一根保留的 K 线
    nxt = [None] * len(old_bars)
    cur = None
    for i in range(len(old_bars) - 1, -1, -1):
        j = pos.get(old_bars[i]['time'])
        if j is not None:
            cur = j
        nxt[i] = cur
    out, hidden = [], 0
    for t in trades:
        e, x = nxt[t['entryIndex']], nxt[t['exitIndex']]
        if e is None or x is None:
            hidden += 1
            continue
        out.append({**t, 'entryIndex': e, 'exitIndex': x})
    return out, hidden
