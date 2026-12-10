"""本地历史行情库 -> 分钟 K 线。

数据来源是「数据库管理 / 历史行情」维护的 depth_files 里的 tick CSV（见 depth_service）。
回测与交易复盘都从这里取 K 线，不再访问任何在线行情接口。

约定（沿用原先在线分钟线的格式，前端不用改）：
- 返回 dict 列表，升序：{time, open, high, low, close, volume}，time 为 'YYYY-MM-DD HH:MM:SS'。
- time 是这根 K 线的【结束时间】：1 分钟线 09:00~09:01 的那根标 09:01，5 分钟线 09:00~09:05 标 09:05。
  （depth_market.build_kline 的 time 是开始时间，这里统一 +周期 换成结束时间。）
- 支持周期：1 / 5 / 15 / 30 / 60 分钟。
"""
import re
from datetime import datetime, timedelta

from backend.core import depth_market, review
from backend.errors import bad_request, not_found
from backend.services import depth_service, tick_cache

KLINE_PERIODS = ('1', '5', '15', '30', '60', '1440')   # 1440 = 日线（按交易日聚合）
DAILY_PERIOD = '1440'
DAILY_CLOSE_TIME = '15:00:00'   # 日线 time 取交易日收盘时刻：夜盘 / 日盘的成交都落在 >= 它的第一根，即所属交易日那根

# 合约 tick 的解析缓存和分钟 K 线缓存都在 services/tick_cache.py（和深度行情共用，同一合约只解析一次，按内存预算淘汰）。
# 缓存签名 = 该合约所有文件的 (名称, 大小, mtime_ns)，导入 / 删除 / 覆盖文件后自动失效。
IMPORT_HINT = '请先到「数据库管理 → 历史行情」导入该合约的 tick 数据'


def normalize_symbol(symbol):
    """'SHFE.fu2611' / 'FU2611' -> 'fu2611'（库里按小写去掉交易所前缀比较）。"""
    return str(symbol or '').strip().split('.')[-1].lower()


def _find_contract(symbol):
    """在库里按不区分大小写、去交易所前缀的方式找合约，返回 scan() 里的合约 dict 或 None。"""
    key = normalize_symbol(symbol)
    contracts, _ = depth_service.scan(migrate='none')
    for c in contracts:
        if normalize_symbol(c['symbol']) == key:
            return c
    return None


def _bar_end_date(tick_label):
    """tick 时间 'YYYY-MM-DD HH:MM:SS(.fff)' -> 它所在 1 分钟 K 线的结束时间所属的日期。

    和 _bars_of 一致：K 线 time = 开始分钟 + 1 分钟（23:59:30 的 tick 落在 23:59 这根，结束时间是次日 00:00）。"""
    t = datetime.strptime(tick_label[:16], '%Y-%m-%d %H:%M') + timedelta(minutes=1)
    return t.date()


def _calendar_span(start, end):
    """库里某合约 tick 的起止时间覆盖的自然日数 = 首尾 K 线结束日期之差 + 1。

    必须和回测的 data_coverage.availableDays（backtest_engine.span_days，按 K 线 time 的首尾日期算）同一口径：
    - 回测的「最近 N 天」是自然日，不是交易日；
    - 也不能用交易日列表的首尾日期：夜盘属于下一个交易日（10-29 夜盘算 10-30），而 K 线 time 是真实时间，
      两者首尾可能差一天，会出现进页面「全部(152天)」、回测后变「全部(151天)」。
    1 分钟线覆盖范围最大，所有周期的首尾日期都落在它的范围内；任何周期的 K 线首尾日期与此一致。"""
    if not start or not end:
        return 0
    return (_bar_end_date(end) - _bar_end_date(start)).days + 1


def list_contracts():
    """库里已导入的合约（回测页下拉用）：[{symbol, name, dayCount, spanDays, start, end, tickCount}]。

    dayCount = 已导入的交易日数（展示用）；spanDays = 1 分钟 K 线覆盖的自然日数（回测时间范围用，见 _calendar_span）。"""
    contracts, _ = depth_service.scan(migrate='none')
    out = [{
        'symbol': c['symbol'], 'name': c['name'],
        'dayCount': c['dayCount'], 'spanDays': _calendar_span(c['start'], c['end']),
        'start': c['start'], 'end': c['end'],
        'tickCount': c['tickCount'],
    } for c in contracts]
    out.sort(key=lambda x: x['symbol'].lower())
    return out


def _load_ticks(contract):
    """解析并合并该合约的所有文件，走统一缓存（和深度行情共用）。"""
    try:
        td, _ = depth_service.load_contract(contract)
    except (depth_market.DepthParseError, OSError) as e:
        raise bad_request(str(e))
    return td


def _end_time(start_label, period):
    """K 线开始时间 'YYYY-MM-DD HH:MM' + 周期分钟 -> 结束时间 'YYYY-MM-DD HH:MM:00'。

    日线（1440）的 label 是交易日 'YYYY-MM-DD'，结束时间固定为该交易日 15:00:00。"""
    if period == 1440:
        return f'{start_label[:10]} {DAILY_CLOSE_TIME}'
    t = datetime.strptime(start_label[:16], '%Y-%m-%d %H:%M') + timedelta(minutes=period)
    return t.strftime('%Y-%m-%d %H:%M:%S')


def fetch_bars(symbol, period):
    """取某合约某周期在本地库里的全部 K 线（升序，time 为结束时间）。

    合约没导入 / 没有可用数据时抛 ApiError(404)，提示去数据库管理导入；不会访问网络。
    """
    return _bars_of(_resolve(symbol, period), period)


def _resolve(symbol, period):
    """校验周期并在库里找到合约，返回 scan() 里的合约 dict；找不到抛 404。"""
    if str(period) not in KLINE_PERIODS:
        raise bad_request(f'不支持的周期：{period}')
    contract = _find_contract(symbol)
    if contract is None:
        raise not_found(f'本地行情库里没有合约「{symbol}」的数据，{IMPORT_HINT}', fileMissing=True)
    return contract


def _bars_of(contract, period):
    """取已找到的合约在某周期的全部 K 线（带缓存）。"""
    period = str(period)
    sig = depth_service.contract_signature(contract)
    hit = tick_cache.get_bars(contract['symbol'], period, sig)
    if hit is not None:
        return hit

    td = _load_ticks(contract)
    res = depth_market.build_kline(td, int(period))
    bars = []
    for b in res['bars']:
        if b['open'] is None or b['close'] is None:
            continue
        bars.append({
            'time': _end_time(b['time'], int(period)),
            'open': float(b['open']), 'high': float(b['high']), 'low': float(b['low']), 'close': float(b['close']),
            'volume': int(b['volume'] or 0),
        })
    bars.sort(key=lambda x: x['time'])
    tick_cache.put_bars(contract['symbol'], period, sig, bars)
    return bars


def trading_day_of(time_label):
    """K 线结束时间 'YYYY-MM-DD HH:MM:SS' -> 它所属的交易日 'YYYY-MM-DD'。

    和 review.trading_day 同一口径：20:00 及之后（夜盘）属于下一个交易日，其余（含凌晨夜盘延续）属于当天；
    落在周六 / 周日的再顺延到下周一（周五夜盘含周六凌晨尾段整段归下周一）。
    直接按字符串 + datetime.date 计算，不创建 pandas 对象，几万根 K 线分组也只要几十毫秒。
    """
    d = datetime.strptime(time_label[:10], '%Y-%m-%d')
    if int(time_label[11:13]) >= review.NIGHT_HOUR:
        d += timedelta(days=1)
    wd = d.weekday()   # 周六 5、周日 6
    if wd >= 5:
        d += timedelta(days=7 - wd)
    return d.strftime('%Y-%m-%d')


def bars_by_day(symbol, period):
    """某合约某周期的 K 线按交易日分好组：{'YYYY-MM-DD': [bar, ...]}（组内保持升序）。

    交易复盘每点开一天都要取这一天的 K 线；以前每次都把全部 K 线逐根判断一遍交易日再挑出目标日，
    现在每个合约只分组一次并缓存，之后取任意一天都是直接查表。缓存和 K 线缓存共用签名，文件变化时一起失效。
    返回 (分组字典, 全部 K 线)；后者用于「库里没有这一天」时提示库内范围。
    """
    period = str(period)
    contract = _resolve(symbol, period)
    bars = _bars_of(contract, period)
    sig = depth_service.contract_signature(contract)
    groups = tick_cache.get_day_bars(contract['symbol'], period, sig)
    if groups is None:
        groups = {}
        for b in bars:
            groups.setdefault(trading_day_of(b['time']), []).append(b)
        tick_cache.put_day_bars(contract['symbol'], period, sig, groups)
    return groups, bars


def clear_cache():
    """清空所有 tick / K 线缓存（测试用）。"""
    tick_cache.clear()


def product_of(symbol):
    """合约代码 -> 品种代码：fu2611 -> FU（用于取最小变动价位 / 合约乘数）。"""
    return re.sub(r'\d+', '', normalize_symbol(symbol)).upper()
