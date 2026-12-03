"""期货龙虎榜：直接读交易所官网的「会员成交及持仓排名」文件（比东方财富接口完整）。

为什么不只用东方财富：东财接口对【已交割 / 已过期的合约】一律返回空（实测 fu2607、fu2601 …… 全是 0 行），
而交易所官网的历史文件一直保留（上期所实测到 2018 年仍有）。要回测过期合约就必须读官网。

覆盖的交易所（官网文件都是「一个交易日一个文件，含该日全部合约」）：
    上期所 SHFE   https://www.shfe.com.cn/data/tradedata/future/dailydata/pm{YYYYMMDD}.dat   JSON
    能源中心 INE  https://www.ine.cn/data/tradedata/future/dailydata/pm{YYYYMMDD}.dat         JSON
    郑商所 CZCE   https://www.czce.com.cn/cn/DFSStaticFiles/Future/{YYYY}/{YYYYMMDD}/FutureDataHolding.txt   文本
没覆盖的：大商所（官网有反爬，程序请求返回 HTTP 412）、中金所 / 广期所（未验证），这些仍走东财（见 lhb_service）。

和东财一样，交易所只公布每个合约【成交量 / 持买单量 / 持卖单量】三张前 20 名的表：
    会员只在某一侧榜单里时，另一侧是 None（不是 0），net_* 由 lhb_store.save_day 按「缺失侧 = 0」计算。

本模块只负责「下载 + 解析」，不碰数据库。网络 / 格式异常抛 requests 异常或 ValueError，由 lhb_service 兜底。
下载结果在进程内缓存：一个交易日的文件含全部合约，批量补抓时多个合约共用，不重复下载。
"""
import re
import threading
import time

import requests

HEADERS = {"User-Agent": "Mozilla/5.0"}
TIMEOUT = 30
RETRIES = 6              # 连接被重置 / 超时的最大尝试次数
RETRY_GAP = 3.0          # 秒：第 n 次失败后等 n * RETRY_GAP 再试（官网被连续高频请求时会成批重置连接，要退避久一点）
REQUEST_GAP = 0.4        # 秒：两次真实下载之间的最小间隔，批量补抓时避免触发官网限流（缓存命中不受影响）

EXCHANGES = ("SHFE", "INE", "CZCE")      # 本模块能读的交易所

SHFE_URL = "https://www.shfe.com.cn/data/tradedata/future/dailydata/pm{ymd}.dat"
INE_URL = "https://www.ine.cn/data/tradedata/future/dailydata/pm{ymd}.dat"
CZCE_URL = "https://www.czce.com.cn/cn/DFSStaticFiles/Future/{year}/{ymd}/FutureDataHolding.txt"

_cache = {}                  # (交易所, 'YYYY-MM-DD') -> {合约小写代码: [会员行 dict]} | None（休市 / 未发布）
_cache_lock = threading.Lock()
CACHE_MAX = 400              # 最多缓存这么多个「交易所-交易日」文件（解析后每个约 150KB；批量补抓 111 个合约跨 120 天要反复用）


def clear_cache():
    with _cache_lock:
        _cache.clear()


def supports(exchange):
    return exchange in EXCHANGES


def normalize_instrument(raw):
    """上期所 / 能源中心的合约字段去空白并转小写：'fu2701          ' -> 'fu2701'（老文件是定长空格填充）。"""
    return re.sub(r"\s+", "", str(raw or "")).lower()


def _num(v):
    """官网数值 -> float；空串 / None / 非数字 -> None（榜单里没有这一侧）。"""
    if v is None:
        return None
    s = str(v).strip().replace(",", "")
    if s in ("", "-"):
        return None
    try:
        return float(s)
    except ValueError:
        return None


def _name(v):
    """会员简称去掉两端空白（INE / 老文件里是定长空格填充）；'-' 当空。"""
    s = str(v or "").strip()
    return "" if s == "-" else s


# ---------------------------------------------------------------------------
# 上期所 / 能源中心：JSON
# ---------------------------------------------------------------------------
def parse_shfe_like(payload):
    """上期所 / 能源中心 pm 文件 JSON -> {合约: [会员行]}。

    o_cursor 每行是「某合约的某个名次」：RANK 1~20 是名次，同一行里并排三张榜：
        1 = 成交量榜 (PARTICIPANTABBR1, CJ1, CJ1_CHG)
        2 = 持买单量榜 / 多头 (PARTICIPANTABBR2, CJ2, CJ2_CHG)
        3 = 持卖单量榜 / 空头 (PARTICIPANTABBR3, CJ3, CJ3_CHG)
    RANK = 999 是该合约合计，RANK <= 0 是 xxall 品种汇总（按会员类别），都不是会员名次，必须丢掉。
    """
    out = {}
    for x in payload.get("o_cursor") or []:
        try:
            rank = int(x.get("RANK"))
        except (TypeError, ValueError):
            continue
        if not 1 <= rank <= 20:
            continue
        inst = normalize_instrument(x.get("INSTRUMENTID"))
        if not inst or inst.endswith("all"):
            continue
        bucket = out.setdefault(inst, {})
        for side, key in ((1, "volume"), (2, "long"), (3, "short")):
            name = _name(x.get(f"PARTICIPANTABBR{side}"))
            if not name:
                continue
            row = bucket.setdefault(name, {"member": name})
            val, chg = _num(x.get(f"CJ{side}")), _num(x.get(f"CJ{side}_CHG"))
            if key == "volume":
                row["volume"], row["volume_change"] = val, chg
            elif key == "long":
                row["long_position"], row["long_change"] = val, chg
            else:
                row["short_position"], row["short_change"] = val, chg
    return {inst: list(members.values()) for inst, members in out.items()}


# ---------------------------------------------------------------------------
# 郑商所：文本
# ---------------------------------------------------------------------------
_CZCE_CONTRACT = re.compile(r"^合约[：:]\s*([A-Za-z]+\d{3,4})\b")


def parse_czce(text):
    """郑商所 FutureDataHolding.txt -> {合约: [会员行]}，只取「合约：XXnnn」段，不取「品种：」合计段。

    合约代码保持官网写法（郑商所是 3 位年月，如 ap701），与本项目行情库 / lhb_store 里的郑商所合约一致，不补成 4 位。

    每个合约一段，表头之后每行 10 列，用 | 分隔：名次 | 成交量榜(会员 量 增减) | 持买仓榜(会员 量 增减) | 持卖仓榜(会员 量 增减)。
    数字带千分位逗号；「合计」行要丢；某侧不足 20 名时会出现 '-' 占位。
    会员简称带「（代客）」后缀（郑商所公布的就是代客口径），原样保留，不和别的席位合并。
    """
    out = {}
    cur = None
    for line in text.splitlines():
        line = line.strip()
        if not line:
            continue
        m = _CZCE_CONTRACT.match(line)
        if m:
            cur = m.group(1).lower()
            out.setdefault(cur, {})
            continue
        if line.startswith("品种"):
            cur = None                      # 品种合计段：不是具体合约
            continue
        if cur is None:
            continue
        cols = [c.strip() for c in line.split("|")]
        if len(cols) < 10 or not cols[0].isdigit():
            continue                        # 表头 / 合计行
        members = out[cur]
        for base, key in ((1, "volume"), (4, "long"), (7, "short")):
            name = _name(cols[base])
            if not name:
                continue
            row = members.setdefault(name, {"member": name})
            val, chg = _num(cols[base + 1]), _num(cols[base + 2])
            if key == "volume":
                row["volume"], row["volume_change"] = val, chg
            elif key == "long":
                row["long_position"], row["long_change"] = val, chg
            else:
                row["short_position"], row["short_change"] = val, chg
    return {inst: list(members.values()) for inst, members in out.items()}


# ---------------------------------------------------------------------------
# 下载
# ---------------------------------------------------------------------------
def _url(exchange, trade_date):
    ymd = trade_date.replace("-", "")
    if exchange == "SHFE":
        return SHFE_URL.format(ymd=ymd)
    if exchange == "INE":
        return INE_URL.format(ymd=ymd)
    return CZCE_URL.format(year=ymd[:4], ymd=ymd)


def _get(url):
    """GET 并带重试：官网偶发连接被重置 / 超时（批量下载几十个文件时实测会出现），重试几次再放弃。"""
    last = None
    for attempt in range(RETRIES):
        try:
            return requests.get(url, headers=HEADERS, timeout=TIMEOUT)
        except (requests.ConnectionError, requests.Timeout) as e:
            last = e
            time.sleep(RETRY_GAP * (attempt + 1))
    raise last


def _download(exchange, trade_date):
    """下载并解析 -> {合约: [会员行]}；404（休市 / 尚未发布）返回 None；其它错误抛 requests.RequestException / ValueError。"""
    r = _get(_url(exchange, trade_date))
    if r.status_code == 404:
        return None
    r.raise_for_status()
    if exchange == "CZCE":
        try:
            text = r.content.decode("utf-8-sig")
        except UnicodeDecodeError:
            text = r.content.decode("gbk")        # 郑商所 2017 年及以前的文件是 GBK
        if f"({trade_date})" not in text[:300]:
            raise ValueError(f"郑商所 {trade_date} 文件标题日期不符，可能是格式变动")
        return parse_czce(text)
    try:
        payload = r.json()
    except ValueError as e:
        raise ValueError(f"{exchange} {trade_date} 返回的不是 JSON：{e}")
    if not isinstance(payload, dict) or "o_cursor" not in payload:
        raise ValueError(f"{exchange} {trade_date} 返回缺少 o_cursor 字段，可能是格式变动")
    return parse_shfe_like(payload)


def fetch_day(exchange, trade_date):
    """某交易所某交易日的全部合约排名 -> {合约小写代码: [会员行]}；休市 / 未发布返回 None。结果缓存。

    会员行 dict 的键与 lhb_store.save_day 一致：member / volume / volume_change / long_position / long_change /
    short_position / short_change（官网没有结算价，settle_price 缺省）。
    """
    key = (exchange, trade_date)
    with _cache_lock:
        if key in _cache:
            return _cache[key]
    time.sleep(REQUEST_GAP)
    data = _download(exchange, trade_date)
    with _cache_lock:
        if len(_cache) >= CACHE_MAX:
            _cache.pop(next(iter(_cache)))
        _cache[key] = data
    return data
