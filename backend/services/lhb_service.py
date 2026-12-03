"""期货龙虎榜：取某合约某段时间的会员持仓排名，存进本地库（core/lhb_store.py）。

数据源按交易所选：
  * 上期所 / 能源中心 / 郑商所：直接读交易所官网的排名文件（lhb_exchange.py）。东财对已过期合约一律返回空，
    官网的历史文件一直保留，所以过期合约只能走官网。
  * 其余（大商所官网有反爬、中金所 / 广期所未验证）：东方财富数据中心 RPT_FUTU_DAILYPOSITION（需联网，无需登录）。
调用时机：「数据库管理」导入某合约的历史行情后，按该合约和这次导入的交易日区间抓取（见 routes/depth_routes.py、
services/depth_archive.py）。抓龙虎榜是附带动作：任何失败（断网 / 接口变动 / 库错误）都只返回说明，
绝不抛异常，不能让行情导入因此失败。

合约代码方言（东财按 SECURITY_CODE 精确匹配，大小写不对就返回「数据为空」，已实测）：
    上期所 SHFE / 大商所 DCE / 中金所 CFFEX   大写：FU2701、I2701、IF2701
    上期能源 INE / 广期所 GFEX                 小写：lu2701、si2701
    郑商所 CZCE                                大写，且年月必须 4 位：MA2701（行情里常是 3 位 MA701）
品种 -> 交易所复用 data/trading_sessions.json（core/trading_sessions.py）；品种没收录就无法确定交易所，直接跳过并说明。

只抓台账里还没抓过的交易日（lhb_store.fetched_days），重复导入同一段行情不会重复联网。
"""
import re
import threading
from datetime import date, datetime

import requests

from backend.core import lhb_store, trading_sessions
from backend.services import lhb_exchange

URL = "https://datacenter-web.eastmoney.com/api/data/v1/get"
REPORT = "RPT_FUTU_DAILYPOSITION"
HEADERS = {"User-Agent": "Mozilla/5.0", "Referer": "https://data.eastmoney.com/"}
TIMEOUT = 20              # 秒
PAGE_SIZE = 500           # 东财单页上限
MAX_PAGES = 40            # 一次区间抓取最多翻这么多页（防止异常数据无限翻页）
TYPE_MEMBER = "0"         # 会员明细行；其余 TYPE 是 本日合计 / 上日合计 / 总量增减 等汇总行

LOWER_EXCHANGES = ("INE", "GFEX")

_fetch_lock = threading.Lock()   # 一次只允许一个抓取在联网，避免批量导入时对东财并发轰炸


def eastmoney_code(symbol, exchange):
    """合约代码 + 交易所 -> 东财 SECURITY_CODE。无法识别返回 ''。"""
    m = re.fullmatch(r"([a-z]+)(\d{3,4})", lhb_store.normalize_symbol(symbol))
    if not m:
        return ""
    product, ym = m.groups()
    if exchange == "CZCE" and len(ym) == 3:
        ym = _czce_full_ym(ym)
    code = product + ym
    return code.lower() if exchange in LOWER_EXCHANGES else code.upper()


def _czce_full_ym(ym3, today=None):
    """郑商所 3 位年月（如 '701'）补成 4 位：年份个位 + 月份 -> 取离今天最近的那个十年，合约不会超过今天 10 年。"""
    today = today or date.today()
    digit, month = int(ym3[0]), ym3[1:]
    year = today.year - today.year % 10 + digit
    if year < today.year - 1:       # 郑商所合约最长挂 1 年多：个位年份落在更早，说明是下一个十年
        year += 10
    return f"{year % 100:02d}{month}"


def exchange_of(symbol):
    """合约 -> 交易所 'SHFE' 等；品种没收录返回 ''。"""
    t = trading_sessions.get_template(symbol)
    return t["exchange"] if t["known"] else ""


def _num(v):
    """东财字段 -> float；空 / 非数字 -> None。"""
    if v is None or v == "":
        return None
    try:
        return float(v)
    except (TypeError, ValueError):
        return None


def _query_range(code, start, end):
    """分页取 [start, end] 内某合约的全部行（含汇总行）。联网失败抛 requests / ValueError 异常，由调用方兜底。"""
    flt = f'(SECURITY_CODE="{code}")(TRADE_DATE>=\'{start}\')(TRADE_DATE<=\'{end}\')'
    rows, page = [], 1
    while page <= MAX_PAGES:
        params = {"reportName": REPORT, "columns": "ALL", "filter": flt, "pageNumber": page,
                  "pageSize": PAGE_SIZE, "sortColumns": "TRADE_DATE", "sortTypes": -1,
                  "source": "WEB", "client": "WEB"}
        r = requests.get(URL, params=params, headers=HEADERS, timeout=TIMEOUT)
        r.raise_for_status()
        j = r.json()
        res = j.get("result") or {}
        rows += res.get("data") or []
        if page >= (res.get("pages") or 0):
            break
        page += 1
    return rows


def _group_by_day(raw):
    """东财原始行 -> {交易日: [会员行 dict]}，只保留会员明细行。"""
    out = {}
    for x in raw:
        if str(x.get("TYPE")) != TYPE_MEMBER:
            continue
        member = str(x.get("MEMBER_NAME_ABBR") or "").strip()
        day = str(x.get("TRADE_DATE") or "")[:10]
        if not member or not day:
            continue
        out.setdefault(day, []).append({
            "member": member,
            "volume": _num(x.get("VOLUME")), "volume_change": _num(x.get("VOLUME_CHANGE")),
            "long_position": _num(x.get("LONG_POSITION")), "long_change": _num(x.get("LP_CHANGE")),
            "short_position": _num(x.get("SHORT_POSITION")), "short_change": _num(x.get("SP_CHANGE")),
            "settle_price": _num(x.get("SETTLE_PRICE")),
        })
    return out


def _official_by_day(exchange, symbol, days):
    """交易所官网：逐个交易日下载（文件含该日全部合约，进程内缓存）-> {交易日: [会员行]}。
    某天官网没有这个合约（休市 / 未发布 / 该合约当天没被披露）就不放进结果，由调用方登记为「0 行」。
    联网 / 格式异常直接抛出，整批不登记台账，下次重试。"""
    by_day = {}
    with _fetch_lock:
        for d in days:
            contracts = lhb_exchange.fetch_day(exchange, d)
            rows = (contracts or {}).get(symbol)
            if rows:
                by_day[d] = rows
    return by_day


def _valid_day(s):
    try:
        datetime.strptime(str(s)[:10], "%Y-%m-%d")
        return True
    except ValueError:
        return False


def fetch_range(symbol, days, refetch_empty=False):
    """抓取某合约在 days（导入的交易日列表 'YYYY-MM-DD'）内的龙虎榜并入库。绝不抛异常。

    refetch_empty=True：台账里登记为「0 会员」的天也重新抓（仅对官网来源的交易所有意义：以前由东财抓的空天，
    可能只是东财不返回过期合约；官网重抓能补回来）。默认 False：已登记过的天一律不再联网。

    返回 dict：
      symbol, exchange, status = ok / skipped / partial / error
      requested（要抓的交易日数）, fetched（本次新抓并入库的交易日数）, withData（其中有会员数据的天数）,
      cached（台账里已抓过、这次跳过的天数）, rows（本次写入的会员行数）, message（给用户看的说明）。
    """
    symbol = lhb_store.normalize_symbol(symbol)
    days = sorted({str(d)[:10] for d in (days or []) if _valid_day(d)})
    res = {"symbol": symbol, "exchange": "", "status": "skipped", "requested": len(days), "fetched": 0,
           "withData": 0, "cached": 0, "rows": 0, "message": ""}
    if not days:
        res["message"] = "没有可用的交易日，未抓取龙虎榜"
        return res
    try:
        exchange = exchange_of(symbol)
        res["exchange"] = exchange
        if not exchange:
            res["message"] = f"品种「{trading_sessions.product_code(symbol)}」未收录，无法确定交易所，未抓取龙虎榜"
            return res
        use_official = lhb_exchange.supports(exchange)
        if use_official:
            code = symbol if re.fullmatch(r"[a-z]+\d{3,4}", symbol) else ""
        else:
            code = eastmoney_code(symbol, exchange)
        if not code:
            res["message"] = f"合约代码「{symbol}」格式无法识别，未抓取龙虎榜"
            return res

        have = lhb_store.fetched_days(symbol, days[0], days[-1])
        if refetch_empty and use_official:
            have = {d: n for d, n in have.items() if n > 0}
        todo = [d for d in days if d not in have]
        res["cached"] = len(days) - len(todo)
        if not todo:
            res["status"], res["message"] = "ok", f"龙虎榜已在库里（{len(days)} 个交易日），无需重新抓取"
            return res

        if use_official:
            by_day = _official_by_day(exchange, symbol, todo)
        else:
            with _fetch_lock:
                raw = _query_range(code, todo[0], todo[-1])
            by_day = _group_by_day(raw)

        # 区间里每个要抓的交易日都登记台账：有数据的存会员行，没数据的登记 0 行（确实没有 / 当日未发布）
        failed = 0
        for d in todo:
            rows = by_day.get(d, [])
            if lhb_store.save_day(symbol, d, rows, exchange):
                res["fetched"] += 1
                if rows:
                    res["withData"] += 1
                    res["rows"] += len(rows)
            else:
                failed += 1
        if failed:
            res["status"] = "partial"
            res["message"] = f"龙虎榜有 {failed} 个交易日写入数据库失败（详见后端日志）"
        else:
            res["status"] = "ok"
            res["message"] = _summary_message(res, len(todo))
        return res
    except (requests.RequestException, ValueError) as e:
        res["status"], res["message"] = "error", f"龙虎榜获取失败（可能是断网或数据源接口变动）：{e}"
        print(f"[Lhb] {symbol} 获取失败: {e}")
        return res
    except Exception as e:  # noqa: BLE001 —— 附带动作，任何意外都不能影响行情导入
        res["status"], res["message"] = "error", f"龙虎榜处理出错：{e}"
        print(f"[Lhb] {symbol} 处理出错: {e}")
        return res


def _summary_message(res, todo):
    empty = res["fetched"] - res["withData"]
    msg = f"龙虎榜已入库 {res['withData']} 个交易日（{res['rows']} 条会员记录）"
    if empty:
        msg += f"，另有 {empty} 个交易日交易所未披露该合约排名"
    if res["cached"]:
        msg += f"；{res['cached']} 个交易日已在库里，已跳过"
    return msg


def official_supported(symbol):
    """该合约的龙虎榜是否走交易所官网（上期所 / 能源中心 / 郑商所）。"""
    return lhb_exchange.supports(exchange_of(symbol))


def fetch_for_contracts(contract_days):
    """批量：{合约: [交易日...]} -> 每个合约的 fetch_range 结果列表（按合约排序）。绝不抛异常。"""
    return [fetch_range(sym, days) for sym, days in sorted(contract_days.items())]
