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


# ---------------------------------------------------------------------------
# 量化回测的「轮次」：每个连续交易时段开一轮，收盘全部平仓
# ---------------------------------------------------------------------------
ROUND_OPEN_MINUTES = 5    # 开仓时点 = 该轮开盘后第 5 分钟收盘（K 线 time 是结束时间，09:00 开盘 -> 09:05）
ROUND_GAP_MINUTES = 15    # 相邻两个时段的间隔不超过它视为同一轮（早盘一 10:15 -> 早盘二 10:30 的小节休息）


def _fmt_hm(minutes):
    """从 0 点起算的分钟数 -> 'HH:MM'（跨零点取模，夜盘 02:30 的 1590 -> '02:30'）。"""
    m = minutes % 1440
    return f'{m // 60:02d}:{m % 60:02d}'


def round_plan(symbol):
    """品种每天要开的几轮：[{'open', 'first', 'close', 'night'}, ...]，按一个交易日里的先后排列。

    量化策略统一的「每轮」逻辑：每个连续交易时段（小节休息不算断开）各开一轮且仅一轮——
      * first：这一轮开盘后第 1 分钟的 K 线（K 线 time 是结束时间，09:00 开盘 -> '09:01'）；
      * open ：开盘后第 5 分钟的 K 线（'09:05'），在它收盘时判断并开仓；
      * close：这一轮最后的收盘时点，未止盈 / 止损就在这根 K 线的收盘价全部平仓；
      * night：True 表示夜盘这一轮（open 在 21:xx，属于下一个交易日）；close 可能在次日凌晨（01:00 / 02:30）。
    各品种的差异全部来自 data/trading_sessions.json 的时段表：
      商品大多数 21:05 开夜盘、23:00 收；有色 01:00 收；贵金属 / 原油 02:30 收；没有夜盘的品种没有夜盘这一轮；
      中金所股指日盘 09:30 开（09:35 开仓）；国债下午 15:15 收。
    open / first / close 都是 'HH:MM'，由策略拿 K 线时间的 [11:16] 去比。
    """
    sessions = get_template(symbol)['sessions']
    merged = []   # 合并小节休息之后的连续时段：[开盘分钟, 收盘分钟(夜盘跨零点 > 1440), 是否夜盘]
    for s in sessions:
        night = s['key'] == 'night'
        if merged and not night and not merged[-1][2] and s['start'] - merged[-1][1] <= ROUND_GAP_MINUTES:
            merged[-1][1] = s['end']
        else:
            merged.append([s['start'], s['end'], night])
    plan = []
    for start, end, night in merged:
        plan.append({
            'first': _fmt_hm(start + 1),
            'open': _fmt_hm(start + ROUND_OPEN_MINUTES),
            'close': _fmt_hm(end),
            'night': night,
        })
    # 一个交易日里的顺序：日盘先、夜盘最后（夜盘属于下一个交易日，但同一天里它是最后开的那一轮）
    plan.sort(key=lambda r: r['night'])
    return plan


def _continuous_sessions(symbol):
    """合并小节休息之后的连续时段 [(开盘分钟, 收盘分钟(夜盘跨零点 > 1440))]，同 round_plan 的口径。"""
    merged = []
    for s in get_template(symbol)['sessions']:
        night = s['key'] == 'night'
        if merged and not night and not merged[-1][2] and s['start'] - merged[-1][1] <= ROUND_GAP_MINUTES:
            merged[-1][1] = s['end']
        else:
            merged.append([s['start'], s['end'], night])
    return [(a, b) for a, b, _ in merged]


def session_close_at(symbol, now):
    """此刻（北京时间 datetime，naive 或带时区均按其墙上时间）所在【连续交易时段】的收盘时刻。

    返回 datetime（和 now 同一时区信息）；此刻不在任何连续时段内返回 None。

    用途：实盘跟单挂着的开仓单最晚要在收盘时撤掉。各品种差异全部来自时段表：
      * 小节休息（10:15 - 10:30）不算收盘：09:00 下的单撤于 11:30，不是 10:15；休息期间本身也算在这一整段里，
        返回 11:30（委托在休息期间仍然有效）；午休（11:30 - 13:30）才是真正的收盘；
      * 夜盘按品种 23:00 / 01:00 / 02:30 收，凌晨 00:00 - 02:30 的尾段属于前一天开的夜盘，收盘在【当天】凌晨；
      * 中金所股指 15:00、国债 15:15；没有夜盘的品种夜里返回 None。
    边界：[开盘, 收盘) —— 收盘时刻本身已不在时段内；开盘前 AUCTION_MINUTES 分钟（夜盘 20:59、日盘首段 08:59）
    的集合竞价撮合算在随后开盘的时段内。比较精确到秒。

    局限：只看时钟，【不识别周末 / 节假日】（时段表本身不含日历）。例如周日凌晨对贵金属仍会返回 02:30，
    节前最后一晚不开夜盘时也会返回 23:00。实盘跟单调用它时，开仓信号来自对方刚成交的操作，下单那一刻对方的账户
    必然正在交易，所以不会在休市日触发；需要日历判断的调用方请另行结合 calendar_service。"""
    from datetime import timedelta
    minute = now.hour * 60 + now.minute + now.second / 60
    midnight = now.replace(hour=0, minute=0, second=0, microsecond=0)
    sessions = get_template(symbol)['sessions']
    # 开盘前的集合竞价只对夜盘开头和日盘第一段生效（和 session_index 一致）
    auction_starts = {s['start'] for s in sessions if s['key'] == 'night'}
    day_starts = [s['start'] for s in sessions if s['key'] != 'night']
    if day_starts:
        auction_starts.add(min(day_starts))
    for start, end in _continuous_sessions(symbol):
        lead = AUCTION_MINUTES if start in auction_starts else 0
        # 同一个时段在「今天」和「昨天开的」（夜盘尾段，end > 1440）两种日历位置上各试一次
        for shift in (0, 1440):
            if start - lead <= minute + shift < end:
                return midnight + timedelta(minutes=end - shift)
    return None


def close_times(symbol):
    """品种每天的收盘平仓时点 [(hh, mm)]，按一天里的先后排列（夜盘跨零点的收盘排在凌晨，如 02:30）。

    实盘跟单按它算每一轮的截止时刻：没有夜盘的品种没有 23:00 这一项，有色是 01:00，贵金属 / 原油是 02:30，
    国债下午是 15:15。小节休息（早盘一 10:15）不算收盘，只有连续时段的最后收盘才算（round_plan 的 close）。
    """
    out = set()
    for r in round_plan(symbol):
        hh, mm = r['close'].split(':')
        out.add((int(hh), int(mm)))
    return sorted(out)
