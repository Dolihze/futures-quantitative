"""量化回测引擎：指标、策略注册表、撮合与统计。

设计：
  - 策略 = 一个注册过的函数 `fn(bars, ctx) -> list[Signal | None]`，长度与 K 线相同；
    某根 K 线收盘时想开仓就返回 Signal（方向 + 止盈/止损距离），否则返回 None。
    Signal 默认按该根收盘价市价开仓；填了 entry_price 则改为限价挂单（下一根起触价成交），
    填了 stop_price 用绝对止损价，take_profit=None 表示不设止盈（只靠止损出局）。
  - 引擎负责：同一时刻只持一个仓位（或一张挂单）、逐根 K 线检查止盈止损、结算盈亏、统计胜率/盈亏比/净值曲线。
  - 新增策略：在本文件里写一个函数并加上 `@register(...)` 即可，前端首页会自动出现新卡片。

K 线 bars 是 dict 列表：{time, open, high, low, close, volume}，time 为 'YYYY-MM-DD HH:MM:SS'。
所有金额的单位是「元」，不含手续费和滑点。
"""
from __future__ import annotations

import math
import re
from dataclasses import dataclass, field
from typing import Callable, Optional

# ---------------------------------------------------------------------------
# 品种目录：按合约代码里的品种字母（fu2611 -> FU）取最小变动价位和合约乘数
# ---------------------------------------------------------------------------
# (品种代码, 名称, 交易所, 最小变动价位, 合约乘数)。
# 回测对象是本地行情库里已导入的具体合约；目录只提供结算用的合约参数和显示名。
# 最小变动价位 / 合约乘数以交易所合约规则为准，乘数 = 每手交易单位（吨/手、克/手、桶/手、元/点）。
_CATALOG = [
    # 上期所 SHFE
    ("CU", "沪铜", "SHFE", 10, 5), ("AL", "沪铝", "SHFE", 5, 5), ("ZN", "沪锌", "SHFE", 5, 5),
    ("PB", "沪铅", "SHFE", 5, 5), ("NI", "沪镍", "SHFE", 10, 1), ("SN", "沪锡", "SHFE", 10, 1),
    ("AU", "沪金", "SHFE", 0.02, 1000), ("AG", "沪银", "SHFE", 1, 15),
    ("RB", "螺纹钢", "SHFE", 1, 10), ("HC", "热卷", "SHFE", 1, 10), ("SS", "不锈钢", "SHFE", 5, 5),
    ("FU", "燃料油", "SHFE", 1, 10), ("BU", "沥青", "SHFE", 1, 10), ("RU", "橡胶", "SHFE", 5, 10),
    ("SP", "纸浆", "SHFE", 2, 10), ("AO", "氧化铝", "SHFE", 1, 20),
    # 能源中心 INE
    ("SC", "原油", "INE", 0.1, 1000), ("LU", "低硫燃料油", "INE", 1, 10),
    ("NR", "20号胶", "INE", 5, 10), ("BC", "国际铜", "INE", 10, 5),
    # 大商所 DCE
    ("A", "豆一", "DCE", 1, 10), ("B", "豆二", "DCE", 1, 10), ("M", "豆粕", "DCE", 1, 10),
    # 豆油 / 棕榈油：行情价格里奇偶数都出现，按 1 元/吨处理（以价格数据实测为准）
    ("Y", "豆油", "DCE", 1, 10), ("P", "棕榈油", "DCE", 1, 10), ("C", "玉米", "DCE", 1, 10),
    ("CS", "玉米淀粉", "DCE", 1, 10), ("JD", "鸡蛋", "DCE", 1, 5), ("L", "塑料", "DCE", 1, 5),
    ("V", "PVC", "DCE", 1, 5), ("PP", "聚丙烯", "DCE", 1, 5), ("EB", "苯乙烯", "DCE", 1, 5),
    ("EG", "乙二醇", "DCE", 1, 10), ("PG", "液化石油气", "DCE", 1, 20),
    ("I", "铁矿石", "DCE", 0.5, 100), ("J", "焦炭", "DCE", 0.5, 100), ("JM", "焦煤", "DCE", 0.5, 60),
    ("LH", "生猪", "DCE", 5, 16), ("RR", "粳米", "DCE", 1, 10), ("FB", "纤维板", "DCE", 0.5, 10),
    # 郑商所 CZCE
    ("CF", "棉花", "CZCE", 5, 5), ("SR", "白糖", "CZCE", 1, 10), ("TA", "PTA", "CZCE", 2, 5),
    ("MA", "甲醇", "CZCE", 1, 10), ("FG", "玻璃", "CZCE", 1, 20), ("RM", "菜粕", "CZCE", 1, 10),
    ("OI", "菜油", "CZCE", 1, 10), ("SA", "纯碱", "CZCE", 1, 20), ("UR", "尿素", "CZCE", 1, 20),
    ("PF", "短纤", "CZCE", 2, 5), ("AP", "苹果", "CZCE", 1, 10), ("CJ", "红枣", "CZCE", 5, 5),
    ("PK", "花生", "CZCE", 2, 5), ("SF", "硅铁", "CZCE", 2, 5), ("SM", "锰硅", "CZCE", 2, 5),
    ("PX", "对二甲苯", "CZCE", 2, 5), ("SH", "烧碱", "CZCE", 1, 30),
    # 中金所 CFFEX（乘数为每点元数）
    ("IF", "沪深300", "CFFEX", 0.2, 300), ("IH", "上证50", "CFFEX", 0.2, 300),
    ("IC", "中证500", "CFFEX", 0.2, 200), ("IM", "中证1000", "CFFEX", 0.2, 200),
    ("T", "10年国债", "CFFEX", 0.005, 10000), ("TF", "5年国债", "CFFEX", 0.005, 10000),
    ("TS", "2年国债", "CFFEX", 0.002, 20000), ("TL", "30年国债", "CFFEX", 0.01, 10000),
]
# 交易保证金率（一般持仓），杠杆 = 1 / 保证金率。目前没有策略使用（反网格已改为按跳计算），
# 保留是为了以后「按保证金收益率」触发的策略可以直接取 ctx.margin_rate；详情接口也仍返回 marginRate。
# 保证金率由交易所随行情和合约临近交割不断调整，没有固定值；这里是投机持仓的近期水平，
# 不影响任何策略的盈亏结算（盈亏只用最小变动价位和合约乘数）。
# 燃料油 FU 取 20%（5 倍杠杆，上期所 2026-11-03 起 FU2612 / FU2701 一般持仓 20%）。
# 品种不在这里的走 DEFAULT_MARGIN_RATE。需要调整某个品种时改这一张表即可。
MARGIN_RATES: dict[str, float] = {
    "FU": 0.20,
    "BU": 0.16, "RB": 0.12, "HC": 0.12, "SS": 0.11, "RU": 0.16, "SP": 0.12,
    "CU": 0.14, "AL": 0.13, "ZN": 0.13, "PB": 0.13, "NI": 0.15, "SN": 0.18, "AO": 0.14,
    "AU": 0.23, "AG": 0.25,
    "SC": 0.23, "LU": 0.23, "NR": 0.16, "BC": 0.14,
    "IF": 0.14, "IH": 0.14, "IC": 0.14, "IM": 0.14,
    "TS": 0.01, "TF": 0.02, "T": 0.03, "TL": 0.045,
}
DEFAULT_MARGIN_RATE = 0.11   # 大商所 / 郑商所多数品种的一般水平
INSTRUMENT_CONFIG: dict[str, dict] = {
    code: {"tickSize": tick, "multiplier": mult, "marginRate": MARGIN_RATES.get(code, DEFAULT_MARGIN_RATE)}
    for code, _n, _e, tick, mult in _CATALOG
}
DEFAULT_INSTRUMENT = {"tickSize": 1, "multiplier": 10, "marginRate": DEFAULT_MARGIN_RATE}

INITIAL_CAPITAL = 10000.0
DEFAULT_LOTS = 5


def product_code(symbol: str) -> str:
    """FU2611 / fu2611 / fu -> FU。"""
    return re.sub(r"\d+", "", str(symbol).split(".")[-1]).upper()


def get_instrument_config(symbol: str) -> dict:
    return INSTRUMENT_CONFIG.get(product_code(symbol), DEFAULT_INSTRUMENT)


def contract_name(symbol: str) -> str:
    """具体合约的显示名：fu2611 -> 燃料油 FU2611；品种不在目录里时只返回大写合约代码。"""
    code = product_code(symbol)
    sym = str(symbol).split(".")[-1].upper()   # SHFE.fu2611 -> FU2611
    for c, name, *_ in _CATALOG:
        if c == code:
            return f"{name} {sym}"
    return sym


# ---------------------------------------------------------------------------
# 指标（同花顺公式的 Python 版本，和旧版前端实现逐行对应）
# ---------------------------------------------------------------------------
def _isnan(v) -> bool:
    return v is None or (isinstance(v, float) and math.isnan(v))


def sma(data: list, period: int, weight: int = 1) -> list:
    """同花顺 SMA(X, N, M)：Y = (M*X + (N-M)*Y') / N。遇到 NaN 重置。"""
    out: list = []
    prev = None
    for v in data:
        if _isnan(v):
            out.append(float("nan"))
            prev = None
            continue
        prev = v if prev is None else (weight * v + (period - weight) * prev) / period
        out.append(prev)
    return out


def ema(data: list, period: int) -> list:
    k = 2 / (period + 1)
    out: list = []
    for i, v in enumerate(data):
        out.append(v if i == 0 else (v - out[i - 1]) * k + out[i - 1])
    return out


def ref(data: list, n: int) -> list:
    return [data[i] if i < n else data[i - n] for i in range(len(data))]


def hhv(data: list, period: int) -> list:
    return [
        data[i] if i < period - 1 else max(data[i - period + 1 : i + 1])
        for i in range(len(data))
    ]


def llv(data: list, period: int) -> list:
    return [
        data[i] if i < period - 1 else min(data[i - period + 1 : i + 1])
        for i in range(len(data))
    ]


def ma(data: list, period: int) -> list:
    return [
        data[i] if i < period - 1 else sum(data[i - period + 1 : i + 1]) / period
        for i in range(len(data))
    ]


def rsi(close: list, period: int = 14) -> list:
    """Wilder RSI，数据不足时返回 50。"""
    out = [50.0] * len(close)
    if len(close) <= period:
        return out
    gains = losses = 0.0
    for i in range(1, period + 1):
        d = close[i] - close[i - 1]
        gains += max(d, 0)
        losses += max(-d, 0)
    avg_g, avg_l = gains / period, losses / period
    out[period] = 100.0 if avg_l == 0 else 100 - 100 / (1 + avg_g / avg_l)
    for i in range(period + 1, len(close)):
        d = close[i] - close[i - 1]
        avg_g = (avg_g * (period - 1) + max(d, 0)) / period
        avg_l = (avg_l * (period - 1) + max(-d, 0)) / period
        out[i] = 100.0 if avg_l == 0 else 100 - 100 / (1 + avg_g / avg_l)
    return out


def reversal_indicator(bars: list[dict]) -> tuple[list, list]:
    """「反转信号」指标，返回 (VAR9 绿柱, VAR9L 红柱)。

    VAR9 > 0 表示出现绿柱（做空信号），VAR9L > 0 表示出现红柱（做多信号）。
    """
    high = [b["high"] for b in bars]
    low = [b["low"] for b in bars]
    close = [b["close"] for b in bars]
    n = len(bars)
    close_ref = ref(close, 1)

    def safe_div(a, b):
        return (a / b) * 100 if b != 0 and not _isnan(b) else 0

    # --- 上轨（绿柱）---
    var2 = ref(high, 1)
    t1 = sma([abs(h - v) for h, v in zip(high, var2)], 3, 1)
    t2 = sma([max(v - h, 0) for h, v in zip(high, var2)], 3, 1)
    var3 = [safe_div(a, b) for a, b in zip(t1, t2)]
    var4 = ema(
        [
            var3[i] * 10 if (i > 0 and close[i] / close_ref[i] < 0.7) else var3[i] / 10
            for i in range(n)
        ],
        3,
    )
    var5 = hhv(high, 50)
    var6 = llv(var4, 50)
    var7 = [1 if v > 0 else 0 for v in ma(close, 58)]
    var8 = [
        v / 1000 * var7[i]
        for i, v in enumerate(
            ema(
                [(var4[i] + var6[i] * 2) / 2 if high[i] >= var5[i] else 0 for i in range(n)],
                3,
            )
        )
    ]
    var9 = [min(v, 100) for v in var8]

    # --- 下轨（红柱）---
    var2l = ref(low, 1)
    t1l = sma([abs(l - v) for l, v in zip(low, var2l)], 3, 1)
    t2l = sma([max(l - v, 0) for l, v in zip(low, var2l)], 3, 1)
    var3l = [safe_div(a, b) for a, b in zip(t1l, t2l)]
    var4l = ema(
        [
            var3l[i] * 10 if (i > 0 and close[i] / close_ref[i] > 1.3) else var3l[i] / 10
            for i in range(n)
        ],
        3,
    )
    var5l = llv(low, 50)
    var6l = hhv(var4l, 50)
    var8l = [
        v / 1000 * var7[i]
        for i, v in enumerate(
            ema(
                [(var4l[i] + var6l[i] * 2) / 2 if low[i] <= var5l[i] else 0 for i in range(n)],
                3,
            )
        )
    ]
    var9l = [min(v, 100) for v in var8l]
    return var9, var9l


# ---------------------------------------------------------------------------
# 信号 / 策略注册表
# ---------------------------------------------------------------------------
@dataclass
class Signal:
    side: str  # 'long' | 'short'
    take_profit: Optional[float]  # 止盈距离（价格）；None = 不设止盈，只靠止损出局
    stop_loss: float  # 止损距离（价格）；给了 stop_price 时被忽略
    reason: str = ""  # 触发原因，展示在成交明细里
    # ---- 以下为可选扩展：限价挂单 / 绝对价止损。都不填时行为与旧版完全一致（收盘价开仓、距离止损） ----
    entry_price: Optional[float] = None  # 限价挂单价：本根收盘后挂出，之后的 K 线触价才成交；None = 按本根收盘价立即开仓
    stop_price: Optional[float] = None  # 绝对止损价；None = 用 stop_loss 距离相对成交价计算
    expire_bars: Optional[int] = None  # 挂单有效根数（从下一根起算）；None = 一直有效，直到成交 / 止损位被破 / 数据结束


@dataclass
class StrategyContext:
    symbol: str
    tick_size: float
    multiplier: float
    margin_rate: float = DEFAULT_MARGIN_RATE   # 交易保证金率；杠杆 = 1 / margin_rate
    options: dict = field(default_factory=dict)   # 详情页「参数设置」里用户选的策略参数（如 min_score）；没填 = 策略默认值


@dataclass
class StrategyDef:
    id: str
    name: str
    description: str
    category: str
    func: Callable[[list, StrategyContext], list]
    period: str = "5"  # 该策略设计时使用的 K 线周期（分钟）
    params: Optional[dict] = None  # 展示用的参数说明
    # 自管仓位策略：为 True 时 func 不是返回信号，而是 func(bars, ctx, lots) -> list[dict]，
    # 直接返回已完成的成交（字段见 _settle_managed）。用于一轮里分批加仓、一次性全平这类
    # 「同一时刻一个仓位、固定手数」的信号撮合表达不了的策略
    managed: bool = False
    # 策略创建日期 'YYYY-MM-DD HH:MM'：策略列表按它由新到旧排序（新策略排最前）
    created: str = ""
    # 可选：每日打分序列 score_series(symbol) -> {"title", "seats", "points": [{date, total, parts}]}，
    # 详情页在 K 线下方画「总分」图（如龙虎榜·做空散户）；None 表示该策略没有打分图
    score_series: Optional[Callable[[str], dict]] = None
    # 可选：用户可调参数的声明 [{"key", "label", "default", "choices": [{"value", "label"}], "help"}]，
    # 详情页据此显示「参数设置」按钮和弹窗；回测时取值放进 StrategyContext.options。None = 没有可调参数
    options_schema: Optional[list] = None


STRATEGIES: dict[str, StrategyDef] = {}


def register(id: str, name: str, description: str, category: str = "趋势", period: str = "5",
             params: Optional[dict] = None, managed: bool = False, created: str = "",
             score_series: Optional[Callable[[str], dict]] = None,
             options_schema: Optional[list] = None):
    """策略注册装饰器。

    created 必填（'YYYY-MM-DD HH:MM'，写新策略时的当前时间）：总览页和策略列表按它由新到旧排，
    新增策略只需要写上创建日期，就会自动排到最前面，不用管代码里的先后顺序。
    """
    if not created:
        raise ValueError(f"策略 {id} 必须填写 created 创建日期（'YYYY-MM-DD HH:MM'），列表按它由新到旧排序")

    def deco(fn):
        STRATEGIES[id] = StrategyDef(id, name, description, category, fn, period, params, managed, created,
                                     score_series, options_schema)
        return fn

    return deco


def normalize_options(strategy_id: str, raw: Optional[dict]) -> dict:
    """按策略声明的 options_schema 校验并补全用户参数：缺省用 default，不在 choices 里的值抛 ValueError。
    策略没声明可调参数时返回空 dict（忽略传入的任何值）。"""
    schema = STRATEGIES[strategy_id].options_schema or []
    raw = raw or {}
    out: dict = {}
    for opt in schema:
        key = opt["key"]
        value = raw.get(key)
        if value is None or value == "":
            value = opt["default"]
        allowed = [c["value"] for c in opt["choices"]]
        if value not in allowed:
            raise ValueError(f"参数「{opt['label']}」取值不合法：{value}，可选 {allowed}")
        out[key] = value
    return out


def sorted_strategies() -> list[StrategyDef]:
    """全部策略，按创建日期由新到旧；日期相同按 id 稳定排序（保证每次顺序一致）。"""
    return sorted(STRATEGIES.values(), key=lambda s: (s.created, s.id), reverse=True)


# ---------------------------------------------------------------------------
# 轮次：每个连续交易时段开一轮且仅一轮，收盘全部平仓。各品种的开仓 / 收盘时点不同：
#   商品大多 09:05 / 13:35 / 21:05 开仓，11:30 / 15:00 / 23:00 收盘；有色夜盘 01:00 收，贵金属 / 原油 02:30 收；
#   没有夜盘的品种没有 21:05 这一轮；中金所股指 09:35 / 13:05 开仓，国债下午 15:15 收盘。
# 时点全部取自 data/trading_sessions.json 的品种时段表（trading_sessions.round_plan），这里不再写死。
# K 线时间是结束时间，09:05 即 09:04~09:05 这根 1 分钟线。
# ---------------------------------------------------------------------------
class _Rounds:
    """一个品种的全部轮次，策略用它判断「这根 K 线是不是某一轮的开仓点」和「这一轮到哪根收盘」。"""

    def __init__(self, symbol: str):
        from backend.core import trading_sessions   # 延迟导入：本模块其余部分不依赖它
        self.plan = trading_sessions.round_plan(symbol)
        self.by_open = {r["open"]: r for r in self.plan}

    def at(self, bars: list[dict], i: int) -> Optional[dict]:
        """bars[i] 恰好是某一轮的开仓点（开盘后第 5 分钟）就返回这一轮，否则 None。"""
        return self.by_open.get(_hhmm(bars[i]["time"]))

    @staticmethod
    def is_close(rnd: dict, bars: list[dict], i: int, j: int) -> bool:
        """bars[j]（j > i）是不是 bars[i] 开出的这一轮的收盘那根。

        日内的轮次直接比 HH:MM。夜盘收盘在次日凌晨（01:00 / 02:30）时，K 线日历日会跨零点，
        收盘点「00:xx ~ 02:30」要在开仓之后第一次出现、且日历日比开仓那天晚的那根才算，
        否则 21:05 开的单会被当天 01:00 之前的任何 K 线误平（夜盘开仓当天 21:05 之后不会出现 01:00）。"""
        t = bars[j]["time"]
        if _hhmm(t) != rnd["close"]:
            return False
        if not rnd["night"]:
            return True
        # 夜盘：收盘在 23:xx 当晚（与开仓同一日历日）或跨零点后的次日凌晨（日历日更晚）
        if rnd["close"] >= "20:00":
            return t[:10] == bars[i]["time"][:10]
        return t[:10] > bars[i]["time"][:10]


# 策略说明里统一的轮次文案（各策略共用，避免每处都写死 21:05 / 23:00）
ROUNDS_NOTE = (
    "夜盘一轮按品种适配：夜盘收盘时间各品种不同（多数 23:00，有色 01:00，贵金属 / 原油 02:30），"
    "没有夜盘的品种没有 21:05 这一轮；中金所股指日盘 09:30 开盘（09:35 / 13:05 开仓），国债下午 15:15 收盘。"
)
ROUNDS_CLOSE_TEXT = (
    "11:30 / 15:00 / 夜盘收盘时点全部平仓（依次对应 09:05 / 13:35 / 21:05 的轮次）；"
    "夜盘收盘按品种：多数 23:00、有色 01:00、贵金属 / 原油 02:30，无夜盘品种无此轮，国债下午轮 15:15"
)

REV_TP_SL_TICKS = 50  # 反转信号：固定止盈 / 止损（跳）


@register(
    id="reversal",
    created="2026-11-13 03:11",
    name="反转信号",
    description=(
        f"每天 09:05、13:35、21:05 各开一轮且仅开一轮：该时点出现指标红柱做多、绿柱做空，"
        f"固定 {REV_TP_SL_TICKS} 跳止盈止损；既未止盈也未止损，则分别在 11:30、15:00、夜盘收盘时点收盘全部平仓。"
        f"{ROUNDS_NOTE}"
    ),
    category="反转",
    period="1",
    params={
        "开仓时点": "09:05 / 13:35 / 21:05，每轮仅一次，红柱做多、绿柱做空",
        "止盈止损": f"各 {REV_TP_SL_TICKS} 跳",
        "收盘平仓": ROUNDS_CLOSE_TEXT,
        "指标": "同花顺反转指标",
    },
    managed=True,
)
def strategy_reversal(bars: list[dict], ctx: StrategyContext, lots: int = 1) -> list[dict]:
    """反转信号：每轮只在开仓时点那一根 K 线检查指标，红柱做多、绿柱做空，没信号则本轮不开仓。

    开仓价为该根收盘价；之后逐根检查止盈 / 止损（各 50 跳，同一根同时触及按止损，保守），
    走到该轮收盘时点（按品种：11:30 / 15:00 / 夜盘收盘）那根 K 线按收盘价全部平仓；
    收盘时点之前数据就结束则按最后一根收盘价强平。
    """
    var9, var9l = reversal_indicator(bars)
    n = len(bars)
    tick = ctx.tick_size
    dist = REV_TP_SL_TICKS * tick
    rounds = _Rounds(ctx.symbol)
    fills: list[dict] = []
    i = 0
    while i < n:
        rnd = rounds.at(bars, i)
        base = bars[i]["close"]
        if rnd is None or not base or base <= 0:
            i += 1
            continue
        # 旧前端的绿柱判据写成 var9 < -0.1，而 VAR9 恒 >= 0，导致永远不会做空；
        # 图上绿柱画的是 -VAR9，意图是 VAR9 > 0.1，这里按意图修正。
        green = not _isnan(var9[i]) and var9[i] > 0.1
        red = not _isnan(var9l[i]) and var9l[i] > 0.1
        if green == red:  # 无信号，或红绿同时出现：本轮不开仓
            i += 1
            continue
        side = "long" if red else "short"
        sign = 1 if side == "long" else -1
        tp, sl = base + sign * dist, base - sign * dist
        exit_idx, exit_price, exit_reason = n - 1, bars[n - 1]["close"], "强制平仓"
        for j in range(i + 1, n):
            b = bars[j]
            # 同一根 K 线内无法判断先后，保守先判止损；跳空越过止损价按开盘价
            if (sign > 0 and b["low"] <= sl) or (sign < 0 and b["high"] >= sl):
                px = min(sl, b["open"]) if sign > 0 else max(sl, b["open"])
                exit_idx, exit_price, exit_reason = j, px, "止损"
                break
            if (sign > 0 and b["high"] >= tp) or (sign < 0 and b["low"] <= tp):
                px = max(tp, b["open"]) if sign > 0 else min(tp, b["open"])
                exit_idx, exit_price, exit_reason = j, px, "止盈"
                break
            if rounds.is_close(rnd, bars, i, j):
                exit_idx, exit_price, exit_reason = j, b["close"], "收盘平仓"
                break
        fills.append({
            "side": side, "entryIndex": i, "entryPrice": _snap(base, tick),
            "exitIndex": exit_idx, "exitPrice": _snap(exit_price, tick), "lots": lots,
            "reason": exit_reason,
            "signal": "反转信号·红柱" if red else "反转信号·绿柱",
            "takeProfit": _snap(tp, tick), "stopLoss": _snap(sl, tick),
        })
        i = exit_idx + 1  # 本轮结束后才找下一轮（各轮时段互不重叠）
    return fills


# ---------------------------------------------------------------------------
# 反网格：顺势加仓（多 / 空两个方向共用同一套逻辑）
# ---------------------------------------------------------------------------
# 每轮的开仓 / 收盘时点见 _Rounds（按品种）。K 线时间是结束时间，09:05 即 09:04~09:05 这根 1 分钟线，用它的收盘价开首单
# 加仓和止损都按「跳」（= 该品种的最小变动价位 tick_size）计，与杠杆 / 保证金率无关。
# 例：燃料油 1 跳 = 1 元/吨，30 跳 = 30 元；沪金 1 跳 = 0.02 元/克，30 跳 = 0.6 元。
GW_STEP_TICKS = 30   # 价格相对首单价每朝有利方向走 30 跳加 1 手（累计：30、60、90 跳 …）
GW_STOP_TICKS = 50   # 持仓均价朝不利方向走 50 跳，全部平仓


def _hhmm(time_str: str) -> str:
    """'2026-10-20 09:05:00' -> '09:05'。"""
    return time_str[11:16]


def _gw_stop_price(entries: list[float], tick_size: float, sign: int) -> float:
    """当前持仓（每笔 1 手）的止损价：持仓均价朝不利方向 50 跳。sign：多 +1，空 -1。
    每笔都是 1 手，总浮亏 = sign × Σ(开仓价 - 价) × 乘数，等于 50 跳 × 乘数 × 手数 时：
        价 = 均价 - sign × 50 × tick_size
    多头止损价在均价下方，空头在上方。每次加仓后均价向有利方向移动，止损价随之移动。"""
    avg = sum(entries) / len(entries)
    return avg - sign * GW_STOP_TICKS * tick_size


def _anti_grid(bars: list[dict], ctx: StrategyContext, side, label: str) -> list[dict]:
    """反网格的共用实现。side='long' 每一笔都开多，side='short' 每一笔都开空，其余逻辑完全一致
    （空头是多头的镜像：有利方向 = 价格下跌，不利方向 = 价格上涨，用 sign 统一表达）。

    side 也可以是函数 side(bars, i, rnd) -> 'long' | 'short' | None：每一轮在开仓时点（下标 i）才决定方向，
    rnd 是这一轮的时点信息；返回 None 表示本轮不开仓（「带判断的反网格策略」用它按前 5 分钟走势定方向）。

    按跳计算（1 跳 = ctx.tick_size）：
      加仓价 = 首单价 + sign × 30 跳 × 下一级（累计，第 k 次加仓在首单价 ± 30×k 跳）；
      止损价 = 持仓均价 - sign × 50 跳，见 _gw_stop_price。
    每一轮独立，从开仓时点那根 K 线开始，逐根往后：
      1. 止损：先判。多头 low / 空头 high 触及止损价，就按止损价全部平仓
         （开盘已跳空越过止损价则按开盘价）。
      2. 加仓：多头 high / 空头 low 触及加仓价就以该价加 1 手（开盘已跳空越过则按开盘价）；
         一根 K 线走过多级就连续加到位。每次加仓后止损价向有利方向移动，立刻再核对本根 K 线的不利极值。
             3. 收盘：走到该轮的收盘时点（按品种：11:30 / 15:00 / 夜盘收盘）那根 K 线，以收盘价全部平仓。
    同一根 K 线内无法判断涨跌先后，保守地先止损、再加仓；止损后本轮结束，不再重开。
    收盘时点之前数据就结束（缺数据 / 取的区间到此为止）则按最后一根收盘价强平。
    """
    fills: list[dict] = []
    n = len(bars)
    tick = ctx.tick_size
    rounds = _Rounds(ctx.symbol)

    def hit_stop(b, stop, sign):
        # 不利方向的极值：多头看最低价，空头看最高价
        return b["low"] <= stop if sign > 0 else b["high"] >= stop

    def stop_fill(b, stop, sign):
        # 开盘就已跳空越过止损价：按开盘价成交（对自己更不利的一边）
        return min(stop, b["open"]) if sign > 0 else max(stop, b["open"])

    def reached(b, trigger, sign):
        # 有利方向的极值：多头看最高价，空头看最低价
        return b["high"] >= trigger if sign > 0 else b["low"] <= trigger

    def add_fill(b, trigger, sign):
        # 开盘已跳空越过加仓价：按开盘价成交（对自己更不利的一边）
        return max(trigger, b["open"]) if sign > 0 else min(trigger, b["open"])

    i = 0
    while i < n:
        rnd = rounds.at(bars, i)
        base = bars[i]["close"]
        if rnd is None or not base or base <= 0:
            i += 1
            continue
        round_side = side(bars, i, rnd) if callable(side) else side
        if round_side is None:   # 本轮不开仓
            i += 1
            continue
        sign = 1 if round_side == "long" else -1

        entries: list[tuple[int, float]] = [(i, base)]   # (K 线下标, 成交价)，每笔 1 手
        exit_idx, exit_price, exit_reason = n - 1, bars[n - 1]["close"], "强制平仓"   # 默认：数据结束强平
        for j in range(i + 1, n):
            b = bars[j]
            stop = _gw_stop_price([p for _, p in entries], tick, sign)
            if hit_stop(b, stop, sign):
                exit_idx, exit_price, exit_reason = j, stop_fill(b, stop, sign), "止损"
                break
            at_close = rounds.is_close(rnd, bars, i, j)
            stopped = False
            while not at_close:   # 收盘那根 K 线只平仓，不再加仓（否则会在收盘价上加一手又立刻平掉）
                # 已有 k 手时下一级在首单价有利方向 30×k 跳
                trigger = base + sign * GW_STEP_TICKS * tick * len(entries)
                if not reached(b, trigger, sign):
                    break
                entries.append((j, _snap(add_fill(b, trigger, sign), tick)))
                stop = _gw_stop_price([p for _, p in entries], tick, sign)
                if hit_stop(b, stop, sign):
                    exit_idx, exit_price, exit_reason = j, stop_fill(b, stop, sign), "止损"
                    stopped = True
                    break
            if stopped:
                break
            if at_close:
                exit_idx, exit_price, exit_reason = j, b["close"], "收盘平仓"
                break

        final_stop = _snap(_gw_stop_price([p for _, p in entries], tick, sign), tick)
        exit_price = _snap(exit_price, tick)
        for k, (idx, price) in enumerate(entries):
            fills.append({
                "side": round_side, "entryIndex": idx, "entryPrice": price,
                "exitIndex": exit_idx, "exitPrice": exit_price, "lots": 1,
                "reason": exit_reason,
                "signal": (f"{label}{'多' if sign > 0 else '空'}" if callable(side) else label) + ("·首单" if k == 0 else f"·第{k}次加仓"),
                "takeProfit": None, "stopLoss": final_stop,
            })
        i = exit_idx + 1   # 本轮结束后才找下一轮（各轮的时段互不重叠）
    return fills


@register(
    id="anti_grid_short",
    created="2026-11-26 14:00",
    name="反网格策略（空）",
    description=(
        f"每天 09:05、13:35、21:05 各开一轮：以该时刻收盘价卖出 1 手空单；价格相对首单价每下跌 {GW_STEP_TICKS} 跳就再加 1 手"
        f"（-{GW_STEP_TICKS} 跳加第 2 手，-{GW_STEP_TICKS * 2} 跳加第 3 手，以此类推），越赚越加。"
        f"持仓均价朝不利方向（上涨）{GW_STOP_TICKS} 跳时全部平仓止损；未止损则分别在 11:30、15:00、夜盘收盘时点收盘全部平仓。"
        "与「反网格策略（多）」逻辑完全一致，只是每一笔都开空。每轮只做一次，止损后本时段不再开仓；每笔加仓单独记一笔成交。"
        f"{ROUNDS_NOTE}"
    ),
    category="加仓",
    period="1",
    params={
        "开仓时点": "09:05 / 13:35 / 21:05，各卖出 1 手空",
        "加仓规则": f"价格相对首单价每下跌 {GW_STEP_TICKS} 跳加 1 手（累计）：-{GW_STEP_TICKS} 跳第 2 手、-{GW_STEP_TICKS * 2} 跳第 3 手 …",
        "止损": f"持仓均价上涨 {GW_STOP_TICKS} 跳，全部平仓（加仓后均价下移，止损价随之下移）",
        "跳": "1 跳 = 该品种的最小变动价位（燃料油 1 元/吨）",
        "收盘平仓": ROUNDS_CLOSE_TEXT,
        "手数": "首单及每次加仓固定 1 手（不使用页面的「每笔手数」）",
    },
    managed=True,
)
def strategy_anti_grid_short(bars: list[dict], ctx: StrategyContext, lots: int = 1) -> list[dict]:
    """反网格策略（空）：每一笔都开空。lots 参数不参与（每次固定 1 手）。"""
    return _anti_grid(bars, ctx, "short", "反网格空")


@register(
    id="anti_martingale",   # id 沿用旧值：地址栏 / 书签里的链接不失效，只是显示名改为「反网格策略（多）」
    created="2026-11-26 13:00",
    name="反网格策略（多）",
    description=(
        f"每天 09:05、13:35、21:05 各开一轮：以该时刻收盘价买入 1 手多单；价格相对首单价每上涨 {GW_STEP_TICKS} 跳就再加 1 手"
        f"（+{GW_STEP_TICKS} 跳加第 2 手，+{GW_STEP_TICKS * 2} 跳加第 3 手，以此类推），越赚越加。"
        f"持仓均价朝不利方向（下跌）{GW_STOP_TICKS} 跳时全部平仓止损；未止损则分别在 11:30、15:00、夜盘收盘时点收盘全部平仓。"
        "每轮只做一次，止损后本时段不再开仓；每笔加仓单独记一笔成交。"
        f"{ROUNDS_NOTE}"
    ),
    category="加仓",
    period="1",
    params={
        "开仓时点": "09:05 / 13:35 / 21:05，各买入 1 手多",
        "加仓规则": f"价格相对首单价每上涨 {GW_STEP_TICKS} 跳加 1 手（累计）：+{GW_STEP_TICKS} 跳第 2 手、+{GW_STEP_TICKS * 2} 跳第 3 手 …",
        "止损": f"持仓均价下跌 {GW_STOP_TICKS} 跳，全部平仓（加仓后均价上移，止损价随之上移）",
        "跳": "1 跳 = 该品种的最小变动价位（燃料油 1 元/吨）",
        "收盘平仓": ROUNDS_CLOSE_TEXT,
        "手数": "首单及每次加仓固定 1 手（不使用页面的「每笔手数」）",
    },
    managed=True,
)
def strategy_anti_grid_long(bars: list[dict], ctx: StrategyContext, lots: int = 1) -> list[dict]:
    """反网格策略（多）：每一笔都开多。lots 参数不参与（每次固定 1 手）。"""
    return _anti_grid(bars, ctx, "long", "反网格多")


def _first_bar_index(bars: list[dict], i: int, rnd: dict) -> Optional[int]:
    """这一轮第一根 1 分钟线（开盘后第 1 分钟，K 线时间是结束时间）的下标；找不到返回 None。
    它就在开仓 K 线（第 5 分钟）之前的 4 根以内、同一个日历日（夜盘 21:xx 与日盘不会跨日混）。"""
    day = bars[i]["time"][:10]
    for k in range(i, max(i - 5, -1), -1):
        if bars[k]["time"][:10] == day and _hhmm(bars[k]["time"]) == rnd["first"]:
            return k
    return None


def _judged_side(bars: list[dict], i: int, rnd: dict) -> Optional[str]:
    """按开盘后前 5 分钟自身的走势定方向：开仓时点那根 K 线的收盘价 对比 该轮第一根 K 线的开盘价
    （1 分钟线：09:01 这根的开盘价 = 开盘价，09:05 这根的收盘价 = 开盘后 5 分钟末的价格）。
    上涨 -> 'short'（做空），下跌 -> 'long'（做多），持平 / 找不到第一根 K 线 -> None（本轮不开仓）。
    rnd 是这一轮的时点（_Rounds.at 的返回值），第一根 K 线随品种而变（股指 09:31 / 13:01）。
    """
    k = _first_bar_index(bars, i, rnd)
    first = bars[k] if k is not None else None
    if first is None or not first["open"] or first["open"] <= 0:
        return None
    last = bars[i]["close"]
    if last > first["open"]:
        return "short"
    if last < first["open"]:
        return "long"
    return None


@register(
    id="judged_grid",
    created="2026-11-30 10:40",
    name="带判断的反网格策略",
    description=(
        "每天 09:05、13:35、21:05 各开一轮：先看开盘后前 5 分钟的走势（该轮第一根 1 分钟线开盘价 → 09:05 / 13:35 / 21:05 收盘价）："
        "上涨则做空，下跌则做多，持平则本轮不开仓；开仓后加仓 / 止损 / 收盘平仓规则与「反网格策略」完全一致——"
        f"首单 1 手，价格相对首单价每朝有利方向走 {GW_STEP_TICKS} 跳加 1 手；持仓均价朝不利方向 {GW_STOP_TICKS} 跳全部止损；"
        "未止损则分别在 11:30、15:00、夜盘收盘时点收盘全部平仓。每轮只做一次，止损后本时段不再开仓；每笔加仓单独记一笔成交。"
        f"{ROUNDS_NOTE}"
    ),
    category="加仓",
    period="1",
    params={
        "开仓时点": "09:05 / 13:35 / 21:05，各开 1 手首单，每轮仅一次",
        "方向判断": "开盘后前 5 分钟上涨（第 5 分钟收盘价 > 第 1 根开盘价）做空；下跌做多；持平不开仓",
        "加仓规则": f"价格相对首单价每朝有利方向走 {GW_STEP_TICKS} 跳加 1 手（累计）",
        "止损": f"持仓均价朝不利方向走 {GW_STOP_TICKS} 跳，全部平仓（加仓后止损价随均价移动）",
        "跳": "1 跳 = 该品种的最小变动价位（燃料油 1 元/吨）",
        "收盘平仓": ROUNDS_CLOSE_TEXT,
        "手数": "首单及每次加仓固定 1 手（不使用页面的「每笔手数」）",
    },
    managed=True,
)
def strategy_judged_grid(bars: list[dict], ctx: StrategyContext, lots: int = 1) -> list[dict]:
    """带判断的反网格策略：方向按每轮前 5 分钟走势定，其余同反网格。lots 参数不参与（每次固定 1 手）。"""
    return _anti_grid(bars, ctx, _judged_side, "判断网格")


# ---------------------------------------------------------------------------
# 网格策略（逆势加仓）：方向同上，但往不利方向加仓、均价朝有利方向止盈
# ---------------------------------------------------------------------------
JM_STEP_TICKS = 30   # 价格相对首单价每朝不利方向走 30 跳加 1 手（累计：30、60、90 跳 …）
JM_TP_TICKS = 30     # 持仓均价朝有利方向走 30 跳，全部止盈


def _grid_mean_revert(bars: list[dict], ctx: StrategyContext, side, label: str) -> list[dict]:
    """逆势网格的实现（和 _anti_grid 的加仓方向相反，且没有止损）。

    每一轮独立，从开仓时点那根 K 线（收盘价开首单 1 手）开始，逐根往后。sign：多 +1，空 -1：
      加仓价 = 首单价 - sign × 30 跳 × 下一级（朝不利方向，累计：第 k 次加仓在首单价 ∓ 30×k 跳）；
      止盈价 = 持仓均价 + sign × 30 跳（朝有利方向），每次加仓后均价向不利方向移动，止盈价随之移动。
      1. 止盈：先判。多头 high / 空头 low 触及止盈价，就按止盈价全部平仓（开盘已跳空越过则按开盘价）。
      2. 加仓：多头 low / 空头 high 触及加仓价就以该价加 1 手（开盘已跳空越过则按开盘价）；
         一根 K 线走过多级就连续加到位。
       3. 收盘：走到该轮的收盘时点（按品种：11:30 / 15:00 / 夜盘收盘）那根 K 线，以收盘价全部平仓。
    同一根 K 线内无法判断涨跌先后，保守地先止盈、再加仓：止盈只按「这根 K 线开始时」的均价判，
    本根 K 线上刚加的仓不参与本根的止盈判断（要等下一根，不假设价格加完仓又立刻回到新均价的止盈位）。
    没有止损：收盘前不利方向走多远都继续加仓、持有到止盈或收盘。数据在收盘时点之前结束则按最后一根收盘价强平。
    side 与 _anti_grid 相同：固定方向，或函数 side(bars, i, rnd) -> 'long' | 'short' | None（None = 本轮不开仓）。
    """
    fills: list[dict] = []
    n = len(bars)
    tick = ctx.tick_size
    rounds = _Rounds(ctx.symbol)
    i = 0
    while i < n:
        rnd = rounds.at(bars, i)
        base = bars[i]["close"]
        if rnd is None or not base or base <= 0:
            i += 1
            continue
        round_side = side(bars, i, rnd) if callable(side) else side
        if round_side is None:
            i += 1
            continue
        sign = 1 if round_side == "long" else -1

        def tp_price(entries):
            return sum(p for _, p in entries) / len(entries) + sign * JM_TP_TICKS * tick

        def tp_hit(b, tp):
            return b["high"] >= tp if sign > 0 else b["low"] <= tp

        def tp_fill(b, tp):   # 开盘就已跳空越过止盈价：按开盘价成交（对自己更有利）
            return max(tp, b["open"]) if sign > 0 else min(tp, b["open"])

        entries: list[tuple[int, float]] = [(i, base)]
        exit_idx, exit_price, exit_reason = n - 1, bars[n - 1]["close"], "强制平仓"
        for j in range(i + 1, n):
            b = bars[j]
            tp = tp_price(entries)
            if tp_hit(b, tp):
                exit_idx, exit_price, exit_reason = j, tp_fill(b, tp), "止盈"
                break
            at_close = rounds.is_close(rnd, bars, i, j)
            while not at_close:   # 收盘那根 K 线只平仓，不再加仓
                trigger = base - sign * JM_STEP_TICKS * tick * len(entries)
                adverse = b["low"] <= trigger if sign > 0 else b["high"] >= trigger
                if not adverse:
                    break
                fill = min(trigger, b["open"]) if sign > 0 else max(trigger, b["open"])   # 跳空越过按开盘价
                entries.append((j, _snap(fill, tick)))
                # 加仓后不在本根 K 线再判止盈：K 线内先后顺序未知，不能假设价格加完仓又立刻回到新均价的止盈位
            if at_close:
                exit_idx, exit_price, exit_reason = j, b["close"], "收盘平仓"
                break

        final_tp = _snap(tp_price(entries), tick)
        exit_price = _snap(exit_price, tick)
        for k, (idx, price) in enumerate(entries):
            fills.append({
                "side": round_side, "entryIndex": idx, "entryPrice": price,
                "exitIndex": exit_idx, "exitPrice": exit_price, "lots": 1,
                "reason": exit_reason,
                "signal": f"{label}{'多' if sign > 0 else '空'}" + ("·首单" if k == 0 else f"·第{k}次加仓"),
                "takeProfit": final_tp, "stopLoss": None,
            })
        i = exit_idx + 1   # 本轮结束后才找下一轮（各轮的时段互不重叠）
    return fills


@register(
    id="judged_grid_mr",
    created="2026-11-30 12:25",
    name="网格策略",
    description=(
        "每天 09:05、13:35、21:05 各开一轮且仅一轮：先看开盘后前 5 分钟的走势（该轮第一根 1 分钟线开盘价 → 09:05 / 13:35 / 21:05 收盘价）："
        "上涨则做空，下跌则做多，持平则本轮不开仓。首单 1 手；价格相对首单价每朝不利方向走 "
        f"{JM_STEP_TICKS} 跳加 1 手（累计，不设上限）；持仓均价朝有利方向走 {JM_TP_TICKS} 跳全部止盈；"
        "未止盈则分别在 11:30、15:00、夜盘收盘时点收盘全部平仓。没有止损；每笔加仓单独记一笔成交。"
        f"{ROUNDS_NOTE}"
    ),
    category="加仓",
    period="1",
    params={
        "开仓时点": "09:05 / 13:35 / 21:05，各开 1 手首单，每轮仅一次",
        "方向判断": "开盘后前 5 分钟上涨（第 5 分钟收盘价 > 第 1 根开盘价）做空；下跌做多；持平不开仓",
        "加仓规则": f"价格相对首单价每朝不利方向走 {JM_STEP_TICKS} 跳加 1 手（累计，不设上限）",
        "止盈": f"持仓均价朝有利方向走 {JM_TP_TICKS} 跳，全部平仓（加仓后均价下移 / 上移，止盈价随之移动）",
        "止损": "不设止损",
        "跳": "1 跳 = 该品种的最小变动价位（燃料油 1 元/吨）",
        "收盘平仓": ROUNDS_CLOSE_TEXT,
        "手数": "首单及每次加仓固定 1 手（不使用页面的「每笔手数」）",
    },
    managed=True,
)
def strategy_judged_grid_mr(bars: list[dict], ctx: StrategyContext, lots: int = 1) -> list[dict]:
    """网格策略：方向按每轮前 5 分钟走势定，逆势加仓、均价止盈。lots 参数不参与（每次固定 1 手）。"""
    return _grid_mean_revert(bars, ctx, _judged_side, "逆势网格")


# ---------------------------------------------------------------------------
# 开盘追多：开盘先下探（不超过 50 跳）再被拉起 30 跳就追多，从最低点涨 100 跳止盈、买入价下 20 跳止损
# ---------------------------------------------------------------------------
OC_MAX_DROP_TICKS = 50    # 第一个 5 分钟的最低点相对昨收，最多下跌这么多跳（含），再多就不做
OC_PULL_TICKS = 30        # 第 5 分钟收盘价相对最低点至少拉起这么多跳（含）才买入
OC_TP_TICKS = 100         # 止盈：从最低点起涨满这么多跳（含）
OC_SL_TICKS = 20          # 止损：从买入价起亏这么多跳（含）
# 每轮的第一根 1 分钟线 / 开仓时点 / 收盘时点见 _Rounds。K 线时间是结束时间：
# 09:01 = 09:00~09:01 这根（真正的开盘后第 1 分钟）；09:00 那根只是 08:59 集合竞价的单个 tick，不算


def _trading_day_of_bar(time_str: str) -> str:
    """1 分钟线结束时间 -> 所属交易日：20:00 及之后（夜盘）算下一天，其余（含凌晨夜盘延续）算当天；
    落在周六 / 周日的再顺延到下周一（周五夜盘含周六凌晨尾段整段归下周一）。
    和 review.trading_day / kline_store.trading_day_of / depth_market._trading_day 同一口径
    （本模块是纯计算模块，不依赖 pandas / review，所以这里单独实现）。"""
    import datetime as _dt
    d = _dt.date(int(time_str[:4]), int(time_str[5:7]), int(time_str[8:10]))
    if int(time_str[11:13]) >= 20:
        d += _dt.timedelta(days=1)
    if d.weekday() >= 5:                      # 周六 5、周日 6 -> 下周一
        d += _dt.timedelta(days=7 - d.weekday())
    return d.isoformat()


def _prev_close(bars: list[dict], first_idx: int, rounds: "_Rounds") -> Optional[float]:
    """昨收：这一轮所属交易日【之前】，最后一个日盘交易时段里最后一笔成交的收盘价。

    行情数据里没有交易所公布的昨收 / 昨结算，用「上一个交易日日盘收盘」代替（和结算价会差几跳）。
    每个轮次用同一个口径——都是上一个交易日日盘收盘：
      日盘轮（09:05 / 13:35）：前一个交易日的日盘（跳过前一晚的夜盘，它属于今天这个交易日）；
        13:35 轮同样是前一个交易日的日盘收盘，而不是今天上午 11:30 的价格；
      夜盘轮（21:05）：夜盘属于下一个交易日，昨收就是当天日盘收盘（15:00，国债 15:15）。
    只认「有成交量」且落在日盘时段（第一轮开盘后第 1 分钟 ~ 最后一轮收盘）内的 K 线：
    开盘前那一根（商品 09:00，股指 / 国债 09:30）是集合竞价的单点、收盘后 1~4 手的尾笔
    （商品 15:01，国债 15:16）会和收盘价差几跳，都不能当收盘。夜盘 K 线一律不算（含跨零点的凌晨段）。
    找不到（数据从这个轮次才开始）返回 None，该轮不交易。
    """
    first = bars[first_idx]
    round_day = _trading_day_of_bar(first["time"])           # 这一轮所属的交易日
    day_rounds = [r for r in rounds.plan if not r["night"]]
    if not day_rounds:
        return None
    day_from, day_to = day_rounds[0]["first"], day_rounds[-1]["close"]
    for k in range(first_idx - 1, -1, -1):
        b = bars[k]
        hhmm = _hhmm(b["time"])
        if not b.get("volume") or not (day_from <= hhmm <= day_to):
            continue                                          # 夜盘 / 0 成交平线 / 收盘后尾笔
        # 夜盘轮：日盘属于同一个日历日但交易日是「当天」，而该轮所属交易日是「次日」，所以直接取到的就是当天日盘；
        # 日盘轮：必须是更早的交易日，今天上午的日盘（13:35 轮前面的 11:30）不算昨收
        if _trading_day_of_bar(b["time"]) < round_day:
            return b["close"]
    return None

@register(
    id="open_chase_long",
    created="2026-12-02 17:30",
    name="开盘追多",
    description=(
        "每天 09:05、13:35、21:05 各开一轮且仅开一轮：先看开盘后前 5 分钟的走势（该轮第一根 1 分钟线开盘价 → 09:05 / 13:35 / 21:05 收盘价）。"
        f"先看昨天收盘价：这 5 分钟内必须先往下走，且最低点比昨收低不超过 {OC_MAX_DROP_TICKS} 跳（≤ {OC_MAX_DROP_TICKS} 跳）；"
        f"然后 5 分钟收 K 时，若收盘价比这 5 分钟的最低点拉起超过 {OC_PULL_TICKS} 跳（≥ {OC_PULL_TICKS} 跳）则买入 1 手多单；"
        f"买入后从最低点涨满 {OC_TP_TICKS} 跳（≥ {OC_TP_TICKS} 跳）止盈，从买入价亏 {OC_SL_TICKS} 跳止损；"
        "未止盈也未止损，则分别在 11:30、15:00、夜盘收盘时点收盘全部平仓。每轮只做一次，不满足条件本轮不开仓。"
        f"{ROUNDS_NOTE}"
    ),
    category="追涨",
    period="1",
    params={
        "开仓时点": "09:05 / 13:35 / 21:05（开盘后第 5 分钟收盘），每轮仅一次，只做多",
        "前提：先下探": f"这 5 分钟的最低点必须低于昨收，且比昨收低不超过 {OC_MAX_DROP_TICKS} 跳（≤）；没下探或跌得太多都不做",
        "买入条件": f"第 5 分钟收盘价 − 这 5 分钟最低点 ≥ {OC_PULL_TICKS} 跳，按该收盘价买入",
        "止盈": f"最低点 + {OC_TP_TICKS} 跳（≥ 即止盈）",
        "止损": f"买入价 − {OC_SL_TICKS} 跳",
        "同一根同时触及": "按止损（保守）",
        "昨收": "上一个交易日日盘最后一笔成交的价格（行情里没有交易所昨收字段，用它代替）",
        "跳": "1 跳 = 该品种的最小变动价位（燃料油 1 元/吨）",
        "收盘平仓": ROUNDS_CLOSE_TEXT,
        "手数": "固定 1 手（不使用页面的「每笔手数」）",
    },
    managed=True,
)
def strategy_open_chase_long(bars: list[dict], ctx: StrategyContext, lots: int = 1) -> list[dict]:
    """开盘追多：每轮在第 5 分钟收盘（09:05 / 13:35 / 21:05）判断一次，满足才买入 1 手。lots 参数不参与。

    判断（tick = 该品种最小变动价位，都按「跳」比较；浮点误差用很小的容差吸收，保证「≥ / ≤」的边界值能取到）：
      1. 找本轮第一根 1 分钟线（09:01 / 13:31 / 21:01），第 5 分钟 K 线（09:05 / 13:35 / 21:05）；找不到或缺 K 线本轮不开仓；
      2. low = 这 5 根 1 分钟线（含两端）的最低价；昨收 = _prev_close（找不到本轮不开仓）；
      3. 必须先下探：low < 昨收，且 昨收 − low ≤ 50 跳；
      4. 买入：第 5 根收盘价 − low ≥ 30 跳，按这根收盘价买入；
      5. 之后逐根检查：先止损（价 ≤ 买入价 − 20 跳，跳空越过按开盘价），再止盈（价 ≥ low + 100 跳，跳空越过按开盘价）；
          同一根里无法判断先后，保守先止损；走到收盘点（按品种：11:30 / 15:00 / 夜盘收盘）那根按收盘价平仓；
          数据在收盘点之前结束则按最后一根收盘价强平。
    """
    n = len(bars)
    tick = ctx.tick_size
    eps = tick * 1e-6                       # 浮点容差：0.02 之类的 tick 做乘除会有尾巴，边界上的「≥ / ≤」不能被它误判
    rounds = _Rounds(ctx.symbol)
    fills: list[dict] = []
    i = 0
    while i < n:
        rnd = rounds.at(bars, i)
        if rnd is None:
            i += 1
            continue
        first_idx = _first_bar_index(bars, i, rnd)
        if first_idx is None:
            i += 1
            continue
        window = bars[first_idx:i + 1]
        low = min(b["low"] for b in window)
        buy = bars[i]["close"]
        prev = _prev_close(bars, first_idx, rounds)
        if prev is None or not buy or buy <= 0 or not low or low <= 0:
            i += 1
            continue
        drop = (prev - low) / tick                        # 最低点比昨收低多少跳（正数 = 下探）
        pull = (buy - low) / tick                         # 收盘价比最低点拉起多少跳
        if not (drop > eps and drop <= OC_MAX_DROP_TICKS + eps) or pull < OC_PULL_TICKS - eps:
            i += 1
            continue

        tp, sl = low + OC_TP_TICKS * tick, buy - OC_SL_TICKS * tick
        exit_idx, exit_price, exit_reason = n - 1, bars[n - 1]["close"], "强制平仓"
        for j in range(i + 1, n):
            b = bars[j]
            if b["low"] <= sl + eps:                      # 先判止损（保守）；跳空低开越过止损价按开盘价
                exit_idx, exit_price, exit_reason = j, min(sl, b["open"]), "止损"
                break
            if b["high"] >= tp - eps:                     # 跳空高开越过止盈价按开盘价
                exit_idx, exit_price, exit_reason = j, max(tp, b["open"]), "止盈"
                break
            if rounds.is_close(rnd, bars, i, j):
                exit_idx, exit_price, exit_reason = j, b["close"], "收盘平仓"
                break
        fills.append({
            "side": "long", "entryIndex": i, "entryPrice": _snap(buy, tick),
            "exitIndex": exit_idx, "exitPrice": _snap(exit_price, tick), "lots": 1,
            "reason": exit_reason,
            "signal": f"开盘追多·最低{_snap(low, tick):g}拉起{pull:g}跳",
            "takeProfit": _snap(tp, tick), "stopLoss": _snap(sl, tick),
        })
        i = exit_idx + 1                                  # 本轮结束后才找下一轮（各轮时段互不重叠）
    return fills

# ---------------------------------------------------------------------------
# 龙虎榜·东方财富：按昨天东方财富席位的净持仓变化，当天开盘反向（减仓做多 / 增仓做空）、收盘平仓
# ---------------------------------------------------------------------------
LHB_MEMBER = "东方财富"   # 龙虎榜席位（lhb_seat.seat 精确匹配；「东方财富（代客）」是另一个席位，不算）


def _lhb_net_change_by_day(symbol: str, member: str = LHB_MEMBER) -> dict[str, float]:
    """该合约龙虎榜里 member（默认 LHB_MEMBER）席位每个交易日的净持仓变化 -> {trade_date: net_change}。

    数据来自「数据库管理 → 龙虎榜」导入的席位数据（lhb_seat_store，不联网）：只取该合约本身的合约级行
    （is_total = 0，合约代码与回测合约一致，如 FU2611；品种级汇总行不是这个合约的数据，不用）。
    净持仓变化 = 多头变动 − 空头变动。

    只收「多单榜和空单榜都在榜」的日子：交易所只公布每侧前 20 名，席位不在某一侧榜单时那一侧的持仓和变动都没有公布，
    算出来的变化只反映另一侧，不是真正的净持仓变化，这样的日子不产生信号。
    注意导入的数据里「未上榜」的一侧被填成 0 而不是 NULL，所以「持仓为 0 或 NULL」都视为未上榜
    （与龙虎榜页面 lhb_seat_store._mark_unlisted 同一口径，回测与页面显示一致）。
    库不可用 / 没导入过 / 那天席位缺任何一侧，都不会有对应的键。"""
    from backend.core import lhb_seat_store   # 延迟导入：本模块其余部分不依赖它
    contract = str(symbol or "").strip().split(".")[-1].upper()
    if not contract:
        return {}
    out: dict[str, float] = {}
    # 行情库和龙虎榜库的合约代码写法一致（郑商所都是 4 位，如 MA2701；行情库导入时规范化，见 depth_market.czce_full_symbol），
    # 所以直接按合约代码等值查
    for r in lhb_seat_store.query(contract=contract, seat=member, is_total=False):
        if any(r.get(k) is None for k in ("long_position", "long_change", "short_position", "short_change")):
            continue
        if not r["long_position"] or not r["short_position"]:   # 持仓 0 = 该侧未上榜（库里填的 0）
            continue
        out[r["trade_date"]] = r["long_change"] - r["short_change"]
    return out


def _lhb_entry_plans(bars: list[dict], symbol: str) -> list[dict]:
    """龙虎榜类策略共用的买卖点：每个「信号日 D」对应一次交易 -> [{signal_day, entry, exit, close_hhmm, night}, ...]。

    龙虎榜在 D 日收盘后公布，用 D 日的榜单决定方向：
      * 有夜盘的品种：D 日夜盘开盘就买（D 日 21:01 那根的开盘价；夜盘属于交易日 D+1），
        一直拿到 D+1 日午盘（日盘最后一根）收盘卖出；
      * 没有夜盘的品种：D+1 日早盘开盘（日盘第一根，09:01 / 中金所 09:31）买入，D+1 日午盘（日盘最后一根）收盘卖出。
    D 必须就是行情里 D+1 的上一个交易日（中间隔了行情有数据的交易日说明龙虎榜缺了一天，不做）。

    返回的 entry / exit 是 bars 下标：entry 取该根的开盘价、exit 取该根的收盘价；
    close_hhmm 是正常的日盘收盘点（国债 15:15），exit 的 HH:MM 与它一致才算「收盘平仓」，否则是数据提前结束的强平。
    夜盘第一根要求有成交量，并且就是 D 日当天（日历日 = D 日，周五夜盘即周五）的 21:01 附近开盘那一段，
    找不到（数据缺夜盘）则这一天不交易，不用日盘开盘去顶替（买点不同，结果不可比）。
    """
    rounds = _Rounds(symbol).plan
    day_rounds = [r for r in rounds if not r["night"]]
    if not day_rounds:
        return []
    night_round = next((r for r in rounds if r["night"]), None)
    day_from, day_to = day_rounds[0]["first"], day_rounds[-1]["close"]

    # 交易日 -> 日盘 K 线下标（成交量 > 0 且在日盘时段内；夜盘 / 集合竞价单点 / 收盘后尾笔都不算）
    days: dict[str, list[int]] = {}
    # 交易日 -> 这个交易日夜盘（前一晚）第一根下标：夜盘 K 线 = 成交量 > 0、HH:MM 落在夜盘开盘 ~ 夜盘收盘内
    nights: dict[str, int] = {}
    for k, b in enumerate(bars):
        hhmm = _hhmm(b["time"])
        if not b.get("volume"):
            continue
        if day_from <= hhmm <= day_to:
            days.setdefault(_trading_day_of_bar(b["time"]), []).append(k)
        elif night_round is not None and hhmm >= night_round["first"] and hhmm >= "20:00":
            # 夜盘开盘段（20:00 之后）；凌晨尾段（00:00~02:30）不是夜盘开盘，不作为买点
            nights.setdefault(_trading_day_of_bar(b["time"]), k)
    order = sorted(days)

    plans: list[dict] = []
    for pos in range(len(order) - 1):
        signal_day, trade_day = order[pos], order[pos + 1]
        last_i = days[trade_day][-1]
        if night_round is not None:
            entry_i = nights.get(trade_day)
            # 夜盘第一根必须在信号日 D 当晚（日历日 = D，周五夜盘即周五）：它在 D 日收盘之后、D+1 日盘之前
            if entry_i is None or bars[entry_i]["time"][:10] != signal_day or entry_i >= days[trade_day][0]:
                continue
        else:
            entry_i = days[trade_day][0]
        plans.append({"signal_day": signal_day, "entry": entry_i, "exit": last_i,
                      "close_hhmm": day_to, "night": night_round is not None})
    return plans


@register(
    id="lhb_eastmoney",
    created="2026-12-03 09:40",
    name="东方财富反向",
    description=(
        "龙虎榜数据读自「数据库管理 → 龙虎榜」导入的席位数据库（合约级数据，回测时不联网）。"
        "看该合约当天龙虎榜里东方财富席位的净持仓量变化（净持仓变化 = 多头变动 − 空头变动）："
        "东方财富净持仓减少 → 做多；净持仓增加 → 做空。"
        "买卖点：有夜盘的品种，龙虎榜当天收盘后出榜，就在同一天的夜盘开盘买入，一直拿到第二天午盘（日盘最后一根）收盘卖出；"
        "没有夜盘的品种，第二天早盘开盘买入，当天午盘（日盘最后一根）收盘卖出。每个信号日只做一次。"
        "持仓跨过夜盘收盘（23:00 / 01:00 / 02:30）不平仓，夜盘收盘时点与出场无关。"
        "交易所只公布多、空头各前 20 名：东方财富只要有一侧（多单榜或空单榜）不在榜上，就算不出真实的净持仓变化，"
        "不开仓；当天没有龙虎榜数据或净持仓变化为 0 同样不开仓。"
    ),
    category="龙虎榜",
    period="1",
    params={
        "席位": "东方财富（不含「东方财富（代客）」）",
        "数据源": "数据库管理「龙虎榜」导入的席位数据（lhb_seat.db，合约级、非汇总行），不联网",
        "信号": "龙虎榜当天（信号日 D）净持仓变化 net_change = 多头变动 − 空头变动",
        "做多": "D 日净持仓减少（net_change < 0）→ 买入 1 手",
        "做空": "D 日净持仓增加（net_change > 0）→ 卖出 1 手",
        "不交易": "东方财富多单榜或空单榜任一侧不在前 20 名 / 净持仓变化为 0 / D 日与下一个交易日之间缺行情 / 有夜盘品种缺 D 日夜盘数据",
        "开仓价（有夜盘品种）": "D 日夜盘第一根 1 分钟线（21:01）的开盘价，与榜单同一天",
        "开仓价（无夜盘品种）": "D+1 日早盘第一根 1 分钟线（09:01，中金所 09:31）的开盘价",
        "平仓价": "D+1 日午盘（日盘最后一根 1 分钟线）收盘价（多数品种 15:00，国债 15:15）",
        "止盈止损": "无",
        "手数": "固定 1 手（不使用页面的「每笔手数」）",
    },
    managed=True,
)
def strategy_lhb_eastmoney(bars: list[dict], ctx: StrategyContext, lots: int = 1) -> list[dict]:
    """龙虎榜·东方财富：按信号日 D 东方财富净持仓变化定方向。lots 参数不参与。

    买卖点见 _lhb_entry_plans：有夜盘的品种 D 日夜盘开盘买、D+1 日午盘收盘卖；无夜盘的品种 D+1 日早盘开盘买、午盘收盘卖。
    D 日东方财富多单榜、空单榜必须都在榜才有信号（见 _lhb_net_change_by_day）。
    """
    net = _lhb_net_change_by_day(ctx.symbol)
    if not net:
        return []
    tick = ctx.tick_size
    fills: list[dict] = []
    for p in _lhb_entry_plans(bars, ctx.symbol):
        day = p["signal_day"]
        chg = net.get(day)
        if not chg:                                    # 没数据 / 变化为 0
            continue
        entry, exit_ = bars[p["entry"]]["open"], bars[p["exit"]]["close"]
        if not entry or entry <= 0 or not exit_ or exit_ <= 0:
            continue
        side = "long" if chg < 0 else "short"
        word = "减少→做多" if chg < 0 else "增加→做空"
        fills.append({
            "side": side, "entryIndex": p["entry"], "entryPrice": _snap(entry, tick),
            "exitIndex": p["exit"], "exitPrice": _snap(exit_, tick), "lots": 1,
            "reason": "收盘平仓" if _hhmm(bars[p["exit"]]["time"]) == p["close_hhmm"] else "强制平仓",
            "signal": f"龙虎榜·东方财富{day[5:]}净持仓{chg:+g}（{word}）{'夜盘' if p['night'] else '早盘'}开盘入",
        })
    return fills


# ---------------------------------------------------------------------------
# 龙虎榜·平安期货反向 / 龙虎榜·徽商期货反向：规则、买卖点与「龙虎榜·东方财富反向」完全一致，只是看的席位不同
# （信号日 D 该席位净持仓减少 → 做多、增加 → 做空；有夜盘 D 日夜盘开盘买、D+1 日午盘收盘卖；无夜盘 D+1 日早盘开盘买、午盘收盘卖）
# ---------------------------------------------------------------------------
def _make_lhb_member_reverse(member: str):
    """生成「按 member 席位净持仓变化反向开仓」的策略函数，逻辑同 strategy_lhb_eastmoney（只换席位）。"""

    def strategy(bars: list[dict], ctx: StrategyContext, lots: int = 1) -> list[dict]:
        net = _lhb_net_change_by_day(ctx.symbol, member)
        if not net:
            return []
        tick = ctx.tick_size
        fills: list[dict] = []
        for p in _lhb_entry_plans(bars, ctx.symbol):
            day = p["signal_day"]
            chg = net.get(day)
            if not chg:                                    # 没数据 / 变化为 0
                continue
            entry, exit_ = bars[p["entry"]]["open"], bars[p["exit"]]["close"]
            if not entry or entry <= 0 or not exit_ or exit_ <= 0:
                continue
            side = "long" if chg < 0 else "short"
            word = "减少→做多" if chg < 0 else "增加→做空"
            fills.append({
                "side": side, "entryIndex": p["entry"], "entryPrice": _snap(entry, tick),
                "exitIndex": p["exit"], "exitPrice": _snap(exit_, tick), "lots": 1,
                "reason": "收盘平仓" if _hhmm(bars[p["exit"]]["time"]) == p["close_hhmm"] else "强制平仓",
                "signal": f"龙虎榜·{member}{day[5:]}净持仓{chg:+g}（{word}）{'夜盘' if p['night'] else '早盘'}开盘入",
            })
        return fills

    strategy.__doc__ = (f"龙虎榜·{member}反向：按信号日 D {member}净持仓变化定方向。lots 参数不参与。\n\n"
                        "买卖点见 _lhb_entry_plans；D 日该席位多单榜、空单榜必须都在榜才有信号（见 _lhb_net_change_by_day）。")
    return strategy


def _lhb_member_reverse_meta(member: str, label: str) -> tuple[str, dict]:
    """「<member>反向」策略的 description / params（与东方财富反向同口径，席位名替换）。label 是页面上的席位简称。"""
    description = (
        "龙虎榜数据读自「数据库管理 → 龙虎榜」导入的席位数据库（合约级数据，回测时不联网）。"
        f"看该合约当天龙虎榜里{member}席位的净持仓量变化（净持仓变化 = 多头变动 − 空头变动）："
        f"{label}净持仓减少 → 做多；净持仓增加 → 做空。"
        "买卖点：有夜盘的品种，龙虎榜当天收盘后出榜，就在同一天的夜盘开盘买入，一直拿到第二天午盘（日盘最后一根）收盘卖出；"
        "没有夜盘的品种，第二天早盘开盘买入，当天午盘（日盘最后一根）收盘卖出。每个信号日只做一次。"
        "持仓跨过夜盘收盘（23:00 / 01:00 / 02:30）不平仓，夜盘收盘时点与出场无关。"
        f"交易所只公布多、空头各前 20 名：{label}只要有一侧（多单榜或空单榜）不在榜上，就算不出真实的净持仓变化，"
        "不开仓；当天没有龙虎榜数据或净持仓变化为 0 同样不开仓。"
    )
    params = {
        "席位": f"{member}（席位名精确匹配）",
        "数据源": "数据库管理「龙虎榜」导入的席位数据（lhb_seat.db，合约级、非汇总行），不联网",
        "信号": "龙虎榜当天（信号日 D）净持仓变化 net_change = 多头变动 − 空头变动",
        "做多": "D 日净持仓减少（net_change < 0）→ 买入 1 手",
        "做空": "D 日净持仓增加（net_change > 0）→ 卖出 1 手",
        "不交易": f"{label}多单榜或空单榜任一侧不在前 20 名 / 净持仓变化为 0 / D 日与下一个交易日之间缺行情 / 有夜盘品种缺 D 日夜盘数据",
        "开仓价（有夜盘品种）": "D 日夜盘第一根 1 分钟线（21:01）的开盘价，与榜单同一天",
        "开仓价（无夜盘品种）": "D+1 日早盘第一根 1 分钟线（09:01，中金所 09:31）的开盘价",
        "平仓价": "D+1 日午盘（日盘最后一根 1 分钟线）收盘价（多数品种 15:00，国债 15:15）",
        "止盈止损": "无",
        "手数": "固定 1 手（不使用页面的「每笔手数」）",
    }
    return description, params


LHB_PINGAN_MEMBER = "平安期货"
LHB_HUISHANG_MEMBER = "徽商期货"

_pingan_desc, _pingan_params = _lhb_member_reverse_meta(LHB_PINGAN_MEMBER, "平安期货")
strategy_lhb_pingan = register(
    id="lhb_pingan",
    created="2026-12-09 14:00",
    name="平安期货反向",
    description=_pingan_desc,
    category="龙虎榜",
    period="1",
    params=_pingan_params,
    managed=True,
)(_make_lhb_member_reverse(LHB_PINGAN_MEMBER))

_huishang_desc, _huishang_params = _lhb_member_reverse_meta(LHB_HUISHANG_MEMBER, "徽商期货")
strategy_lhb_huishang = register(
    id="lhb_huishang",
    created="2026-12-09 14:01",
    name="徽商期货反向",
    description=_huishang_desc,
    category="龙虎榜",
    period="1",
    params=_huishang_params,
    managed=True,
)(_make_lhb_member_reverse(LHB_HUISHANG_MEMBER))


# ---------------------------------------------------------------------------
# 龙虎榜·跟随国泰君安（两个策略，注意区分）：
#   lhb_guotai_follow —— 看信号日 D 国泰君安期货的「净持仓变化」（多头变动 − 空头变动），变化为正做多、为负做空（顺势，不反向）；
#   lhb_guotai_net    —— 看信号日 D 国泰君安期货的「净持仓」（多头持仓 − 空头持仓），净持仓为正做多、为负做空。
# 两者买卖点与上面的龙虎榜策略完全一致（见 _lhb_entry_plans），只有信号口径不同。
# ---------------------------------------------------------------------------
# 国泰君安期货在龙虎榜里的席位写法（交易所写法不统一），精确匹配；带「（代客）」等后缀的是另一个席位，不算
LHB_GUOTAI_SEATS: tuple[str, ...] = ("国泰君安期货", "国泰君安")


def _lhb_net_change_by_day_seats(symbol: str, seats: tuple[str, ...]) -> dict[str, float]:
    """同 _lhb_net_change_by_day，但席位有多种写法：按 seats 顺序取，靠前的写法优先（同一天只取第一个有效值）。"""
    out: dict[str, float] = {}
    for seat in seats:
        for day, chg in _lhb_net_change_by_day(symbol, seat).items():
            out.setdefault(day, chg)
    return out


def _lhb_net_position_by_day(symbol: str, seats: tuple[str, ...]) -> dict[str, float]:
    """该合约龙虎榜里 seats（同一家公司的几种席位写法，靠前的优先）每个交易日的净持仓量 -> {trade_date: 多头持仓 − 空头持仓}。

    只取合约级、非汇总行；只收「多单榜和空单榜都在榜」的日子（任一侧持仓为 NULL 或 0 = 未上榜，口径同
    _lhb_net_change_by_day / lhb_seat_store._mark_unlisted），一侧未上榜时算不出真实净持仓，那天不产生信号。"""
    from backend.core import lhb_seat_store   # 延迟导入：本模块其余部分不依赖它
    contract = str(symbol or "").strip().split(".")[-1].upper()
    if not contract:
        return {}
    out: dict[str, float] = {}
    for seat in seats:
        for r in lhb_seat_store.query(contract=contract, seat=seat, is_total=False):
            lp, sp = r.get("long_position"), r.get("short_position")
            if lp is None or sp is None or not lp or not sp:
                continue
            out.setdefault(r["trade_date"], lp - sp)
    return out


def _lhb_all_seats_sum_by_day(symbol: str, field: str) -> dict[str, float]:
    """该合约龙虎榜里「当天同时上多头榜和空头榜」的所有席位（期货公司）的合计 -> {trade_date: 合计值}。

    field = "net_position"：每家 多头持仓 − 空头持仓，再相加（净持仓总和）；
    field = "net_change"：每家 多头变动 − 空头变动，再相加（净持仓变化总和）。
    只取合约级、非汇总行；只算该席位当天两侧都在榜的行（任一侧持仓为 NULL 或 0 = 未上榜，口径同
    _lhb_net_position_by_day / lhb_seat_store._mark_unlisted；净持仓变化还要求两侧的变动都不是 NULL）。
    某天没有任何席位两侧都在榜则不出现在结果里；合计为 0 的日子保留（调用方按 0 不开仓处理）。"""
    from backend.core import lhb_seat_store   # 延迟导入：本模块其余部分不依赖它
    contract = str(symbol or "").strip().split(".")[-1].upper()
    if not contract:
        return {}
    out: dict[str, float] = {}
    for r in lhb_seat_store.query(contract=contract, is_total=False):
        lp, sp = r.get("long_position"), r.get("short_position")
        if lp is None or sp is None or not lp or not sp:             # 任一侧未上榜
            continue
        if field == "net_change":
            lc, sc = r.get("long_change"), r.get("short_change")
            if lc is None or sc is None:
                continue
            v = lc - sc
        else:
            v = lp - sp
        out[r["trade_date"]] = out.get(r["trade_date"], 0) + v
    return out


_GUOTAI_COMMON_TAIL = {
    "开仓价（有夜盘品种）": "D 日夜盘第一根 1 分钟线（21:01）的开盘价，与榜单同一天",
    "开仓价（无夜盘品种）": "D+1 日早盘第一根 1 分钟线（09:01，中金所 09:31）的开盘价",
    "平仓价": "D+1 日午盘（日盘最后一根 1 分钟线）收盘价（多数品种 15:00，国债 15:15）",
    "止盈止损": "无",
    "手数": "固定 1 手（不使用页面的「每笔手数」）",
}


def _lhb_follow_fills(bars: list[dict], ctx: "StrategyContext", sig_by_day: dict[str, float], what: str) -> list[dict]:
    """「跟随主力」两个策略共用的下单逻辑：sig_by_day[信号日 D] > 0 做多、< 0 做空（顺势），买卖点见 _lhb_entry_plans。
    what 是信号名（「净持仓变化」/「净持仓」），写进 signal 文案。"""
    tick = ctx.tick_size
    fills: list[dict] = []
    for p in _lhb_entry_plans(bars, ctx.symbol):
        day = p["signal_day"]
        v = sig_by_day.get(day)
        if not v:                                      # 没数据 / 一侧未上榜 / 为 0
            continue
        entry, exit_ = bars[p["entry"]]["open"], bars[p["exit"]]["close"]
        if not entry or entry <= 0 or not exit_ or exit_ <= 0:
            continue
        side = "long" if v > 0 else "short"
        word = "为正→做多" if v > 0 else "为负→做空"
        fills.append({
            "side": side, "entryIndex": p["entry"], "entryPrice": _snap(entry, tick),
            "exitIndex": p["exit"], "exitPrice": _snap(exit_, tick), "lots": 1,
            "reason": "收盘平仓" if _hhmm(bars[p["exit"]]["time"]) == p["close_hhmm"] else "强制平仓",
            "signal": f"龙虎榜·国泰君安期货{day[5:]}{what}{v:+g}（{word}）{'夜盘' if p['night'] else '早盘'}开盘入",
        })
    return fills


@register(
    id="lhb_guotai_follow",
    created="2026-12-11 09:00",
    name="跟随国泰君安净持仓变化",
    description=(
        "龙虎榜数据读自「数据库管理 → 龙虎榜」导入的席位数据库（合约级数据，回测时不联网）。"
        "把国泰君安期货视为主力，每天看该合约当天龙虎榜里国泰君安期货的净持仓【变化】（净持仓变化 = 多头变动 − 空头变动）的方向："
        "净持仓增加 → 做多；净持仓减少 → 做空（顺着主力，不反向）。"
        "买卖点：有夜盘的品种，龙虎榜当天收盘后出榜，就在同一天的夜盘开盘买入（卖出），一直拿到第二天午盘（日盘最后一根）收盘平仓；"
        "没有夜盘的品种，第二天早盘开盘开仓，当天午盘（日盘最后一根）收盘平仓。每个信号日只做一次。"
        "持仓跨过夜盘收盘（23:00 / 01:00 / 02:30）不平仓，夜盘收盘时点与出场无关。"
        "国泰君安期货当天没有同时上多头榜和空头榜（任一侧不在前 20 名）则不开仓；没有龙虎榜数据或净持仓变化为 0 同样不开仓。"
        "与「跟随国泰君安净持仓」的区别：本策略看的是净持仓的变化，那个策略看的是净持仓本身的正负。"
    ),
    category="龙虎榜",
    period="1",
    params={
        "席位": "国泰君安期货（龙虎榜里「国泰君安期货」或「国泰君安」写法均认；不含带「（代客）」后缀的席位）",
        "数据源": "数据库管理「龙虎榜」导入的席位数据（lhb_seat.db，合约级、非汇总行），不联网",
        "信号": "龙虎榜当天（信号日 D）净持仓变化 net_change = 多头变动 − 空头变动",
        "做多": "D 日净持仓增加（net_change > 0）→ 买入 1 手",
        "做空": "D 日净持仓减少（net_change < 0）→ 卖出 1 手",
        "不交易": "国泰君安期货多单榜或空单榜任一侧不在前 20 名 / 净持仓变化为 0 / D 日与下一个交易日之间缺行情 / 有夜盘品种缺 D 日夜盘数据",
        **_GUOTAI_COMMON_TAIL,
    },
    managed=True,
)
def strategy_lhb_guotai_follow(bars: list[dict], ctx: StrategyContext, lots: int = 1) -> list[dict]:
    """龙虎榜·跟随国泰君安净持仓变化：按信号日 D 国泰君安期货净持仓变化（多头变动 − 空头变动）的正负顺势开仓。lots 参数不参与。

    买卖点见 _lhb_entry_plans；D 日国泰君安期货多单榜、空单榜必须都在榜才有信号（见 _lhb_net_change_by_day）。
    """
    net = _lhb_net_change_by_day_seats(ctx.symbol, LHB_GUOTAI_SEATS)
    if not net:
        return []
    return _lhb_follow_fills(bars, ctx, net, "净持仓变化")


@register(
    id="lhb_guotai_net",
    created="2026-12-11 10:00",
    name="跟随国泰君安净持仓",
    description=(
        "龙虎榜数据读自「数据库管理 → 龙虎榜」导入的席位数据库（合约级数据，回测时不联网）。"
        "把国泰君安期货视为主力，每天看该合约当天龙虎榜里国泰君安期货的【净持仓】（净持仓 = 多头持仓 − 空头持仓）的方向："
        "净持仓为正 → 做多；净持仓为负 → 做空（顺着主力，不反向）。"
        "买卖点：有夜盘的品种，龙虎榜当天收盘后出榜，就在同一天的夜盘开盘买入（卖出），一直拿到第二天午盘（日盘最后一根）收盘平仓；"
        "没有夜盘的品种，第二天早盘开盘开仓，当天午盘（日盘最后一根）收盘平仓。每个信号日只做一次。"
        "持仓跨过夜盘收盘（23:00 / 01:00 / 02:30）不平仓，夜盘收盘时点与出场无关。"
        "国泰君安期货当天没有同时上多头榜和空头榜（任一侧不在前 20 名）则不开仓；没有龙虎榜数据或净持仓为 0 同样不开仓。"
        "与「跟随国泰君安净持仓变化」的区别：本策略看的是净持仓本身的正负，那个策略看的是净持仓的变化。"
    ),
    category="龙虎榜",
    period="1",
    params={
        "席位": "国泰君安期货（龙虎榜里「国泰君安期货」或「国泰君安」写法均认；不含带「（代客）」后缀的席位）",
        "数据源": "数据库管理「龙虎榜」导入的席位数据（lhb_seat.db，合约级、非汇总行），不联网",
        "信号": "龙虎榜当天（信号日 D）净持仓量 = 多头持仓 − 空头持仓",
        "做多": "D 日净持仓为正 → 买入 1 手",
        "做空": "D 日净持仓为负 → 卖出 1 手",
        "不交易": "国泰君安期货多单榜或空单榜任一侧不在前 20 名 / 净持仓为 0 / D 日与下一个交易日之间缺行情 / 有夜盘品种缺 D 日夜盘数据",
        **_GUOTAI_COMMON_TAIL,
    },
    managed=True,
)
def strategy_lhb_guotai_net(bars: list[dict], ctx: StrategyContext, lots: int = 1) -> list[dict]:
    """龙虎榜·跟随国泰君安净持仓：按信号日 D 国泰君安期货净持仓量（多头持仓 − 空头持仓）的正负顺势开仓。lots 参数不参与。

    买卖点见 _lhb_entry_plans；D 日国泰君安期货多单榜、空单榜必须都在榜才有信号（见 _lhb_net_position_by_day）。
    """
    net = _lhb_net_position_by_day(ctx.symbol, LHB_GUOTAI_SEATS)
    if not net:
        return []
    return _lhb_follow_fills(bars, ctx, net, "净持仓")


# ---------------------------------------------------------------------------
# 龙虎榜·跟随主力的反网格：方向由龙虎榜信号决定，开仓点 / 加仓 / 止损 / 收盘 = 反网格策略
#   lhb_guotai_net_grid —— 国泰君安期货净持仓（多头持仓 − 空头持仓）的正负；
#   lhb_main_net_grid   —— 当天同时上多、空两榜的所有期货公司净持仓之和的正负；
#   lhb_main_follow_grid —— 当天同时上多、空两榜的所有期货公司净持仓变化之和的正负。
# ---------------------------------------------------------------------------
def _lhb_grid_side_fn(bars: list[dict], symbol: str, net_by_day: dict[str, float]):
    """生成 _anti_grid 用的方向函数 side(bars, i, rnd)：每一轮在开仓时点按「这一轮对应的龙虎榜信号日」定方向。

    龙虎榜在信号日 D 收盘后公布，D 日的榜单用于 D 日夜盘（21:05 轮，夜盘 K 线日历日 = D）和 D+1 日的日盘（09:05 / 13:35 轮），
    口径与 _lhb_entry_plans 一致：
      * 夜盘轮：信号日 = 该轮 K 线的日历日（周五夜盘即周五）；
      * 日盘轮：信号日 = 行情里上一个有日盘数据的交易日（中间缺一天行情的，用的是更早的榜单，不能当昨天用，该轮不开仓——
        这里只认「上一个有日盘成交的交易日」，与 _lhb_entry_plans 要求 D 与 D+1 相邻是同一个意思）。
    净持仓 > 0 做多，< 0 做空；当天没有信号（没数据 / 一侧未上榜 / 净持仓为 0）则返回 None，本轮不开仓。
    """
    rounds = _Rounds(symbol).plan
    day_rounds = [r for r in rounds if not r["night"]]
    if not day_rounds or not net_by_day:
        return lambda bars_, i, rnd: None
    day_from, day_to = day_rounds[0]["first"], day_rounds[-1]["close"]

    day_set: set[str] = set()                          # 有日盘成交的交易日
    for b in bars:
        hhmm = _hhmm(b["time"])
        if b.get("volume") and day_from <= hhmm <= day_to:
            day_set.add(_trading_day_of_bar(b["time"]))
    order = sorted(day_set)
    prev_of = {order[k]: order[k - 1] for k in range(1, len(order))}

    def side(bars_: list[dict], i: int, rnd: dict) -> Optional[str]:
        t = bars_[i]["time"]
        if rnd["night"]:
            day = t[:10]                               # 夜盘轮：信号日就是夜盘当天
            if day not in day_set:                     # 当天没有日盘行情（缺数据），夜盘与榜单对不上
                return None
        else:
            day = prev_of.get(_trading_day_of_bar(t))  # 日盘轮：上一个交易日的榜单；第一天没有「昨天」
            if day is None:
                return None
        v = net_by_day.get(day)
        if not v:
            return None
        return "long" if v > 0 else "short"

    return side


@register(
    id="lhb_guotai_net_grid",
    created="2026-12-11 11:00",
    name="跟随国泰君安净持仓的反网格策略",
    description=(
        "「跟随国泰君安净持仓」与「反网格策略」的结合：每天的开仓点、加仓、止损、收盘平仓与反网格策略完全一致，"
        "只是每一轮的开仓方向由国泰君安期货的龙虎榜净持仓决定。"
        "龙虎榜数据读自「数据库管理 → 龙虎榜」导入的席位数据库（合约级数据，回测时不联网）。"
        "把国泰君安期货视为主力，看该合约龙虎榜里国泰君安期货的净持仓（净持仓 = 多头持仓 − 空头持仓）："
        "净持仓为正 → 当天各轮首单做多；净持仓为负 → 当天各轮首单做空（顺着主力，不反向）。"
        "龙虎榜在信号日 D 收盘后公布：D 日的榜单用于 D 日夜盘（21:05 轮）和 D+1 日日盘（09:05、13:35 轮），同一个榜单决定这三轮的方向。"
        f"开仓后越赚越加：首单 1 手，价格相对首单价每朝有利方向走 {GW_STEP_TICKS} 跳加 1 手（累计）；"
        f"持仓均价朝不利方向走 {GW_STOP_TICKS} 跳全部平仓止损；未止损则分别在 11:30、15:00、夜盘收盘时点收盘全部平仓。"
        "每轮只做一次，止损后本时段不再开仓；每笔加仓单独记一笔成交。"
        "国泰君安期货当天没有同时上多头榜和空头榜（任一侧不在前 20 名）、没有龙虎榜数据或净持仓为 0，则对应的轮次不开仓。"
        f"{ROUNDS_NOTE}"
    ),
    category="龙虎榜",
    period="1",
    params={
        "席位": "国泰君安期货（龙虎榜里「国泰君安期货」或「国泰君安」写法均认；不含带「（代客）」后缀的席位）",
        "数据源": "数据库管理「龙虎榜」导入的席位数据（lhb_seat.db，合约级、非汇总行），不联网",
        "方向": "信号日 D 的净持仓量 = 多头持仓 − 空头持仓：为正 → 做多，为负 → 做空",
        "榜单对应": "D 日榜单用于 D 日夜盘（21:05 轮）和 D+1 日日盘（09:05、13:35 轮）",
        "开仓时点": "09:05 / 13:35 / 21:05，各开 1 手首单，每轮仅一次（同反网格策略）",
        "加仓规则": f"价格相对首单价每朝有利方向走 {GW_STEP_TICKS} 跳加 1 手（累计）：第 2 手 {GW_STEP_TICKS} 跳、第 3 手 {GW_STEP_TICKS * 2} 跳 …",
        "止损": f"持仓均价朝不利方向走 {GW_STOP_TICKS} 跳，全部平仓（加仓后止损价随均价移动）",
        "跳": "1 跳 = 该品种的最小变动价位（燃料油 1 元/吨）",
        "收盘平仓": ROUNDS_CLOSE_TEXT,
        "不交易": "国泰君安期货多单榜或空单榜任一侧不在前 20 名 / 净持仓为 0 / 没有龙虎榜数据 / 缺对应的上一个交易日行情",
        "手数": "首单及每次加仓固定 1 手（不使用页面的「每笔手数」）",
    },
    managed=True,
)
def strategy_lhb_guotai_net_grid(bars: list[dict], ctx: StrategyContext, lots: int = 1) -> list[dict]:
    """跟随国泰君安净持仓的反网格：方向按国泰君安期货净持仓（多头持仓 − 空头持仓）的正负定，其余同反网格。lots 参数不参与（每次固定 1 手）。

    方向函数见 _lhb_grid_side_fn；加仓 / 止损 / 收盘平仓见 _anti_grid。
    """
    net = _lhb_net_position_by_day(ctx.symbol, LHB_GUOTAI_SEATS)
    if not net:
        return []
    return _anti_grid(bars, ctx, _lhb_grid_side_fn(bars, ctx.symbol, net), "主力网格")


def _main_grid_meta(what: str, rule: str, sign_pos: str, sign_neg: str) -> tuple[str, dict]:
    """「跟随主力（全体上榜期货公司合计）的反网格」两个策略共用的说明文案。
    what = 「净持仓」/「净持仓变化」；rule = 合计口径的说明；sign_pos / sign_neg = 为正 / 为负时的方向描述。"""
    description = (
        f"「跟随主力{what}」与「反网格策略」的结合：每天的开仓点、加仓、止损、收盘平仓与反网格策略完全一致，"
        f"只是每一轮的开仓方向由龙虎榜上主力的{what}合计决定。"
        "龙虎榜数据读自「数据库管理 → 龙虎榜」导入的席位数据库（合约级数据，回测时不联网）。"
        f"统计该合约当天同时上多头榜和空头榜的所有期货公司的{what}总和（{rule}）："
        f"总和大于 0 → 当天各轮首单做多；总和小于 0 → 当天各轮首单做空（顺着主力，不反向）。"
        "龙虎榜在信号日 D 收盘后公布：D 日的榜单用于 D 日夜盘（21:05 轮）和 D+1 日日盘（09:05、13:35 轮），同一个榜单决定这三轮的方向。"
        f"开仓后越赚越加：首单 1 手，价格相对首单价每朝有利方向走 {GW_STEP_TICKS} 跳加 1 手（累计）；"
        f"持仓均价朝不利方向走 {GW_STOP_TICKS} 跳全部平仓止损；未止损则分别在 11:30、15:00、夜盘收盘时点收盘全部平仓。"
        "每轮只做一次，止损后本时段不再开仓；每笔加仓单独记一笔成交。"
        f"当天没有任何期货公司同时上多头榜和空头榜、没有龙虎榜数据或{what}总和为 0，则对应的轮次不开仓。"
        f"{ROUNDS_NOTE}"
    )
    params = {
        "统计范围": "该合约当天同时上多头榜和空头榜的所有期货公司（只上一侧榜单的不计入）",
        "数据源": "数据库管理「龙虎榜」导入的席位数据（lhb_seat.db，合约级、非汇总行），不联网",
        "方向": f"信号日 D 的{what}总和（{rule}）：{sign_pos}；{sign_neg}",
        "榜单对应": "D 日榜单用于 D 日夜盘（21:05 轮）和 D+1 日日盘（09:05、13:35 轮）",
        "开仓时点": "09:05 / 13:35 / 21:05，各开 1 手首单，每轮仅一次（同反网格策略）",
        "加仓规则": f"价格相对首单价每朝有利方向走 {GW_STEP_TICKS} 跳加 1 手（累计）：第 2 手 {GW_STEP_TICKS} 跳、第 3 手 {GW_STEP_TICKS * 2} 跳 …",
        "止损": f"持仓均价朝不利方向走 {GW_STOP_TICKS} 跳，全部平仓（加仓后止损价随均价移动）",
        "跳": "1 跳 = 该品种的最小变动价位（燃料油 1 元/吨）",
        "收盘平仓": ROUNDS_CLOSE_TEXT,
        "不交易": f"当天没有期货公司同时上多、空两榜 / {what}总和为 0 / 没有龙虎榜数据 / 缺对应的上一个交易日行情",
        "手数": "首单及每次加仓固定 1 手（不使用页面的「每笔手数」）",
    }
    return description, params


_main_net_grid_desc, _main_net_grid_params = _main_grid_meta(
    "净持仓", "每家 多头持仓 − 空头持仓，再相加", "总和大于 0 → 做多", "总和小于 0 → 做空")
_main_follow_grid_desc, _main_follow_grid_params = _main_grid_meta(
    "净持仓变化", "每家 多头变动 − 空头变动，再相加", "总和大于 0 → 做多", "总和小于 0 → 做空")


@register(
    id="lhb_main_net_grid",
    created="2026-12-11 11:30",
    name="跟随主力净持仓的反网格策略",
    description=_main_net_grid_desc,
    category="龙虎榜",
    period="1",
    params=_main_net_grid_params,
    managed=True,
)
def strategy_lhb_main_net_grid(bars: list[dict], ctx: StrategyContext, lots: int = 1) -> list[dict]:
    """跟随主力净持仓的反网格：方向按当天同时上多、空两榜的所有期货公司净持仓（多头持仓 − 空头持仓）之和的正负定，
    其余同反网格。lots 参数不参与（每次固定 1 手）。"""
    net = _lhb_all_seats_sum_by_day(ctx.symbol, "net_position")
    if not net:
        return []
    return _anti_grid(bars, ctx, _lhb_grid_side_fn(bars, ctx.symbol, net), "主力网格")


@register(
    id="lhb_main_follow_grid",
    created="2026-12-11 11:31",
    name="跟随主力净持仓变化的反网格策略",
    description=_main_follow_grid_desc,
    category="龙虎榜",
    period="1",
    params=_main_follow_grid_params,
    managed=True,
)
def strategy_lhb_main_follow_grid(bars: list[dict], ctx: StrategyContext, lots: int = 1) -> list[dict]:
    """跟随主力净持仓变化的反网格：方向按当天同时上多、空两榜的所有期货公司净持仓变化（多头变动 − 空头变动）之和的正负定，
    其余同反网格。lots 参数不参与（每次固定 1 手）。"""
    net = _lhb_all_seats_sum_by_day(ctx.symbol, "net_change")
    if not net:
        return []
    return _anti_grid(bars, ctx, _lhb_grid_side_fn(bars, ctx.symbol, net), "主力网格")


# ---------------------------------------------------------------------------
# 龙虎榜·做空散户：平安期货 / 徽商期货 / 东方财富期货三家席位净持仓变化打分，按总分次日开盘做多/做空、收盘平仓
# ---------------------------------------------------------------------------
# 每家一个组：组内是龙虎榜里这家公司可能出现的席位写法（交易所写法不统一，如「东方财富」「东方财富期货」），精确匹配；
# 「东方财富（代客）」等带后缀的是另一个席位，不在其中
LHB_RETAIL_SEATS: dict[str, tuple[str, ...]] = {
    "平安期货": ("平安期货",),
    "徽商期货": ("徽商期货",),
    "东方财富期货": ("东方财富期货", "东方财富"),
}


def _lhb_retail_score_by_day(symbol: str) -> dict[str, tuple[int, dict[str, int]]]:
    """该合约每个交易日三家散户席位的得分 -> {trade_date: (总分, {席位: 单家得分})}。

    单家得分（散户反向）：净持仓变化（多头变动 − 空头变动）> 0 记 −1，< 0 记 +1，= 0 记 0；
    那天该席位没有同时上多头榜和空头榜（任一侧持仓 / 变动为 NULL，或根本没上榜）记 0。
    三家全部没有数据的日子不出现在结果里。"""
    per_seat: dict[str, dict[str, float]] = {}
    for name, aliases in LHB_RETAIL_SEATS.items():
        merged: dict[str, float] = {}
        for alias in aliases:
            for day, chg in _lhb_net_change_by_day(symbol, alias).items():
                merged.setdefault(day, chg)
        per_seat[name] = merged
    days = sorted({d for m in per_seat.values() for d in m})
    out: dict[str, tuple[int, dict[str, int]]] = {}
    for day in days:
        parts: dict[str, int] = {}
        for name, m in per_seat.items():
            chg = m.get(day)
            parts[name] = 0 if not chg else (-1 if chg > 0 else 1)
        out[day] = (sum(parts.values()), parts)
    return out


# 「参数设置」弹窗：开仓所需的最低总分。总分绝对值 >= 该值才开仓（> 0 做多，< 0 做空），默认 1 = 原有行为
LHB_RETAIL_OPTIONS_SCHEMA = [
    {
        "key": "min_score",
        "label": "开仓条件",
        "default": 1,
        "choices": [
            {"value": 1, "label": "龙虎榜总分绝对值 ≥ 1 分开仓"},
            {"value": 2, "label": "龙虎榜总分绝对值 ≥ 2 分开仓"},
            {"value": 3, "label": "龙虎榜总分绝对值 ≥ 3 分开仓"},
        ],
        "help": "龙虎榜总分的绝对值必须达到 N 分才开仓：总分 ≥ N 做多，总分 ≤ −N 做空，其余不操作。",
    }
]


def _min_score(ctx: "StrategyContext") -> int:
    """开仓所需的最低总分（绝对值），来自参数设置，默认 1。"""
    return int(ctx.options.get("min_score", 1))


def _lhb_retail_score_series(symbol: str) -> dict:
    """详情页「总分」图的数据：该合约每个有龙虎榜数据的交易日三家散户席位的总分和各家得分。

    -> {"title": 图标题, "seats": [席位名...], "points": [{"date", "total", "parts": {席位: 得分}}, ...]}（按日期升序）"""
    scores = _lhb_retail_score_by_day(symbol)
    return {
        "title": "龙虎榜总分",
        "seats": list(LHB_RETAIL_SEATS),
        "points": [{"date": d, "total": total, "parts": parts} for d, (total, parts) in sorted(scores.items())],
    }


@register(
    id="lhb_short_retail",
    created="2026-12-09 10:00",
    name="做空散户",
    description=(
        "龙虎榜数据读自「数据库管理 → 龙虎榜」导入的席位数据库（合约级数据，回测时不联网）。"
        "把平安期货、徽商期货、东方财富期货视为散户的代表，看这三家当天龙虎榜里的净持仓变化（净持仓变化 = 多头变动 − 空头变动）："
        "散户反向：每家净持仓变化为正（加仓）记 −1 分，为负（减仓）记 +1 分；某家那天没有同时上多头榜和空头榜（或变化为 0）记 0 分。"
        "三家得分相加得到总分：总分 > 0（如 3 分）→ 做多，总分 < 0 → 做空，总分 = 0 → 不操作。"
        "买卖点：有夜盘的品种，龙虎榜当天收盘后出榜，就在同一天的夜盘开盘买入，一直拿到第二天午盘（日盘最后一根）收盘卖出；"
        "没有夜盘的品种，第二天早盘开盘买入，当天午盘（日盘最后一根）收盘卖出。每个信号日只做一次。"
        "持仓跨过夜盘收盘（23:00 / 01:00 / 02:30）不平仓，夜盘收盘时点与出场无关。"
        "当天龙虎榜缺失、或当天与下一个交易日之间缺行情则不交易。"
    ),
    category="龙虎榜",
    period="1",
    params={
        "席位": "平安期货、徽商期货、东方财富期货（龙虎榜里「东方财富期货」或「东方财富」写法均认；不含「东方财富（代客）」）",
        "数据源": "数据库管理「龙虎榜」导入的席位数据（lhb_seat.db，合约级、非汇总行），不联网",
        "打分": "每家信号日 D 净持仓变化 = 多头变动 − 空头变动：> 0 记 −1，< 0 记 +1，= 0 记 0；总分 = 三家之和（−3 ~ +3）",
        "上榜规则": "某家那天没有同时上多头榜和空头榜 → 该家当天记 0 分",
        "做多": "总分 > 0 → 买入 1 手",
        "做空": "总分 < 0 → 卖出 1 手",
        "不交易": "总分 = 0 / D 日无龙虎榜数据 / D 日与下一个交易日之间缺行情 / 有夜盘品种缺 D 日夜盘数据",
        "开仓价（有夜盘品种）": "D 日夜盘第一根 1 分钟线（21:01）的开盘价，与榜单同一天",
        "开仓价（无夜盘品种）": "D+1 日早盘第一根 1 分钟线（09:01，中金所 09:31）的开盘价",
        "平仓价": "D+1 日午盘（日盘最后一根 1 分钟线）收盘价（多数品种 15:00，国债 15:15）",
        "止盈止损": "无",
        "手数": "固定 1 手（不使用页面的「每笔手数」）",
    },
    managed=True,
    score_series=_lhb_retail_score_series,
    options_schema=LHB_RETAIL_OPTIONS_SCHEMA,
)
def strategy_lhb_short_retail(bars: list[dict], ctx: StrategyContext, lots: int = 1) -> list[dict]:
    """龙虎榜·做空散户：按信号日 D 三家散户席位的总分定方向。lots 参数不参与。

    买卖点同 strategy_lhb_eastmoney（见 _lhb_entry_plans）：有夜盘 D 日夜盘开盘买、D+1 日午盘收盘卖；无夜盘 D+1 日早盘开盘买、午盘收盘卖。
    """
    scores = _lhb_retail_score_by_day(ctx.symbol)
    if not scores:
        return []
    tick = ctx.tick_size
    threshold = _min_score(ctx)
    fills: list[dict] = []
    for p in _lhb_entry_plans(bars, ctx.symbol):
        day = p["signal_day"]
        got = scores.get(day)
        if not got or abs(got[0]) < threshold:
            continue
        total, parts = got
        entry, exit_ = bars[p["entry"]]["open"], bars[p["exit"]]["close"]
        if not entry or entry <= 0 or not exit_ or exit_ <= 0:
            continue
        detail = "、".join(f"{n[:2]}{v:+d}" for n, v in parts.items())
        fills.append({
            "side": "long" if total > 0 else "short",
            "entryIndex": p["entry"], "entryPrice": _snap(entry, tick),
            "exitIndex": p["exit"], "exitPrice": _snap(exit_, tick), "lots": 1,
            "reason": "收盘平仓" if _hhmm(bars[p["exit"]]["time"]) == p["close_hhmm"] else "强制平仓",
            "signal": (f"龙虎榜·做空散户{day[5:]}总分{total:+d}（{detail}）→{'做多' if total > 0 else '做空'}，"
                       f"{'夜盘' if p['night'] else '早盘'}开盘入"),
        })
    return fills


# ---------------------------------------------------------------------------
# 龙虎榜（不做夜盘版）：改成「夜盘开盘买入」之前的原始买卖点——只做日盘，昨天的榜单、今天日盘开盘进、日盘收盘出。
# 与上面两个策略用同一份信号，只有买卖点不同，方便对比夜盘对结果的影响。
# ---------------------------------------------------------------------------
def _lhb_day_only_fills(bars: list[dict], symbol: str, signal_of, tick: float) -> list[dict]:
    """不做夜盘的买卖点：每个交易日的日盘，按「昨天」（行情里的上一个交易日）的龙虎榜信号定方向，
    今天日盘第一根 1 分钟线的开盘价进、日盘最后一根 1 分钟线的收盘价出（数据在收盘前结束则按最后一根强平）。

    signal_of(昨天) -> (side, 说明) 或 None（不交易）。
    只用日盘 K 线（成交量 > 0 且在日盘时段内；夜盘 / 集合竞价单点 / 收盘后尾笔都不算）；
    昨天必须就是行情里的上一个交易日，龙虎榜缺一天时那天不做，避免拿更早的信号交易。
    """
    day_rounds = [r for r in _Rounds(symbol).plan if not r["night"]]
    if not day_rounds:
        return []
    day_from, day_to = day_rounds[0]["first"], day_rounds[-1]["close"]
    days: dict[str, list[int]] = {}
    for k, b in enumerate(bars):
        hhmm = _hhmm(b["time"])
        if not b.get("volume") or not (day_from <= hhmm <= day_to):
            continue
        days.setdefault(_trading_day_of_bar(b["time"]), []).append(k)
    order = sorted(days)

    fills: list[dict] = []
    for pos, day in enumerate(order):
        if pos == 0:
            continue                                   # 第一个交易日没有「昨天」的行情日，无法确认上一个交易日
        prev_day = order[pos - 1]
        sig = signal_of(prev_day)
        if sig is None:
            continue
        side, text = sig
        idx = days[day]
        first_i, last_i = idx[0], idx[-1]
        entry, exit_ = bars[first_i]["open"], bars[last_i]["close"]
        if not entry or entry <= 0 or not exit_ or exit_ <= 0:
            continue
        fills.append({
            "side": side, "entryIndex": first_i, "entryPrice": _snap(entry, tick),
            "exitIndex": last_i, "exitPrice": _snap(exit_, tick), "lots": 1,
            "reason": "收盘平仓" if _hhmm(bars[last_i]["time"]) == day_to else "强制平仓",
            "signal": text,
        })
    return fills


@register(
    id="lhb_eastmoney_day",
    created="2026-12-09 13:20",
    name="东方财富反向（不做夜盘）",
    description=(
        "「东方财富反向」改成夜盘买点之前的原始版本，只做日盘，用来和夜盘版对比。"
        "龙虎榜数据读自「数据库管理 → 龙虎榜」导入的席位数据库（合约级数据，回测时不联网）。"
        "看该合约昨天龙虎榜里东方财富席位的净持仓量变化（净持仓变化 = 多头变动 − 空头变动）："
        "昨天东方财富净持仓减少 → 今天日盘开盘做多；昨天净持仓增加 → 今天日盘开盘做空；"
        "每个交易日只做一次，收盘（日盘最后一根）全部平仓。"
        "交易所只公布多、空头各前 20 名：昨天东方财富只要有一侧（多单榜或空单榜）不在榜上，就算不出真实的净持仓变化，"
        "当天不开仓；昨天没有龙虎榜数据或净持仓变化为 0 同样不开仓。"
        "只做日盘，不做夜盘，夜盘收盘时点（23:00 / 01:00 / 02:30）与本策略无关。"
    ),
    category="龙虎榜",
    period="1",
    params={
        "席位": "东方财富（不含「东方财富（代客）」）",
        "数据源": "数据库管理「龙虎榜」导入的席位数据（lhb_seat.db，合约级、非汇总行），不联网",
        "信号": "昨天（上一个有龙虎榜数据的交易日）净持仓变化 net_change = 多头变动 − 空头变动",
        "做多": "昨天净持仓减少（net_change < 0）→ 今天日盘开盘价买入 1 手",
        "做空": "昨天净持仓增加（net_change > 0）→ 今天日盘开盘价卖出 1 手",
        "不交易": "昨天东方财富多单榜或空单榜任一侧不在前 20 名 / 净持仓变化为 0 / 昨天不是上一个交易日（缺数据）",
        "开仓价": "今天日盘第一根 1 分钟线（09:01，中金所 09:31）的开盘价",
        "平仓价": "今天日盘最后一根 1 分钟线收盘价（多数品种 15:00，国债 15:15）",
        "止盈止损": "无",
        "手数": "固定 1 手（不使用页面的「每笔手数」）",
    },
    managed=True,
)
def strategy_lhb_eastmoney_day(bars: list[dict], ctx: StrategyContext, lots: int = 1) -> list[dict]:
    """龙虎榜·东方财富（不做夜盘版）：昨天东方财富净持仓减少做多、增加做空，今天日盘开盘进、日盘收盘出。lots 参数不参与。"""
    net = _lhb_net_change_by_day(ctx.symbol)
    if not net:
        return []

    def signal_of(prev_day: str):
        chg = net.get(prev_day)
        if not chg:                                    # 没数据 / 变化为 0
            return None
        word = "减少→做多" if chg < 0 else "增加→做空"
        return ("long" if chg < 0 else "short"), f"龙虎榜·东方财富{prev_day[5:]}净持仓{chg:+g}（{word}）"

    return _lhb_day_only_fills(bars, ctx.symbol, signal_of, ctx.tick_size)


@register(
    id="lhb_short_retail_day",
    created="2026-12-09 13:21",
    name="做空散户（不做夜盘）",
    description=(
        "「做空散户」改成夜盘买点之前的原始版本，只做日盘，用来和夜盘版对比。"
        "龙虎榜数据读自「数据库管理 → 龙虎榜」导入的席位数据库（合约级数据，回测时不联网）。"
        "把平安期货、徽商期货、东方财富期货视为散户的代表，看这三家昨天龙虎榜里的净持仓变化（净持仓变化 = 多头变动 − 空头变动）："
        "散户反向：每家净持仓变化为正（加仓）记 −1 分，为负（减仓）记 +1 分；某家那天没有同时上多头榜和空头榜（或变化为 0）记 0 分。"
        "三家得分相加得到总分：总分 > 0（如 3 分）→ 今天日盘开盘做多，总分 < 0 → 开盘做空，总分 = 0 → 不操作；"
        "每个交易日只做一次，收盘（日盘最后一根）全部平仓。"
        "只做日盘，不做夜盘，夜盘收盘时点（23:00 / 01:00 / 02:30）与本策略无关；"
        "昨天不是行情里的上一个交易日（龙虎榜缺一天）则不交易。"
    ),
    category="龙虎榜",
    period="1",
    params={
        "席位": "平安期货、徽商期货、东方财富期货（龙虎榜里「东方财富期货」或「东方财富」写法均认；不含「东方财富（代客）」）",
        "数据源": "数据库管理「龙虎榜」导入的席位数据（lhb_seat.db，合约级、非汇总行），不联网",
        "打分": "每家昨天净持仓变化 = 多头变动 − 空头变动：> 0 记 −1，< 0 记 +1，= 0 记 0；总分 = 三家之和（−3 ~ +3）",
        "上榜规则": "某家那天没有同时上多头榜和空头榜 → 该家当天记 0 分",
        "做多": "总分 > 0 → 今天日盘开盘价买入 1 手",
        "做空": "总分 < 0 → 今天日盘开盘价卖出 1 手",
        "不交易": "总分 = 0 / 昨天无龙虎榜数据 / 昨天不是上一个交易日（缺数据）",
        "开仓价": "今天日盘第一根 1 分钟线（09:01，中金所 09:31）的开盘价",
        "平仓价": "今天日盘最后一根 1 分钟线收盘价（多数品种 15:00，国债 15:15）",
        "止盈止损": "无",
        "手数": "固定 1 手（不使用页面的「每笔手数」）",
    },
    managed=True,
    score_series=_lhb_retail_score_series,
    options_schema=LHB_RETAIL_OPTIONS_SCHEMA,
)
def strategy_lhb_short_retail_day(bars: list[dict], ctx: StrategyContext, lots: int = 1) -> list[dict]:
    """龙虎榜·做空散户（不做夜盘版）：按昨天三家散户席位总分定方向，今天日盘开盘进、日盘收盘出。lots 参数不参与。"""
    scores = _lhb_retail_score_by_day(ctx.symbol)
    if not scores:
        return []
    threshold = _min_score(ctx)

    def signal_of(prev_day: str):
        got = scores.get(prev_day)
        if not got or abs(got[0]) < threshold:
            return None
        total, parts = got
        detail = "、".join(f"{n[:2]}{v:+d}" for n, v in parts.items())
        return ("long" if total > 0 else "short"), \
            f"龙虎榜·做空散户{prev_day[5:]}总分{total:+d}（{detail}）→{'做多' if total > 0 else '做空'}"

    return _lhb_day_only_fills(bars, ctx.symbol, signal_of, ctx.tick_size)


def _snap(price: float, tick: float) -> float:
    """价格规整到最小变动价位的整数倍（去浮点尾巴）。"""
    if not tick or tick <= 0:
        return price
    n = round(price / tick)
    s = f"{tick:.10f}".rstrip("0").rstrip(".")
    decimals = len(s.split(".")[1]) if "." in s else 0
    return round(n * tick, decimals)


# ---------------------------------------------------------------------------
# 引擎
# ---------------------------------------------------------------------------
def _round(v: float, n: int = 2) -> float:
    return round(float(v), n)


def run_backtest(
    bars: list[dict],
    strategy_id: str,
    symbol: str,
    lots: int = DEFAULT_LOTS,
    initial_capital: float = INITIAL_CAPITAL,
    options: Optional[dict] = None,
) -> dict:
    """在 bars 上回测一个策略，返回统计、成交明细、净值曲线。options = 详情页「参数设置」里的策略参数。"""
    if strategy_id not in STRATEGIES:
        raise KeyError(f"未知策略: {strategy_id}")
    sdef = STRATEGIES[strategy_id]
    cfg = get_instrument_config(symbol)
    tick_size, multiplier = cfg["tickSize"], cfg["multiplier"]
    ctx = StrategyContext(symbol, tick_size, multiplier, cfg.get("marginRate", DEFAULT_MARGIN_RATE),
                          normalize_options(strategy_id, options))

    if not bars:
        return _build_result(sdef, symbol, lots, initial_capital, [], [], bars)

    if sdef.managed:
        trades = _settle_managed(sdef.func(bars, ctx, lots), bars, multiplier, initial_capital)
        return _build_result(sdef, symbol, lots, initial_capital, trades, [], bars)

    signals = sdef.func(bars, ctx)
    capital = initial_capital
    trades: list[dict] = []
    position: Optional[dict] = None

    def pnl_of(side: str, entry: float, exit_: float) -> float:
        diff = exit_ - entry if side == "long" else entry - exit_
        return diff * multiplier * lots

    def close_position(idx: int, price: float, reason: str):
        nonlocal capital, position
        profit = pnl_of(position["side"], position["entryPrice"], price)
        capital += profit
        trades.append(
            {
                "no": len(trades) + 1,
                "side": position["side"],
                "entryTime": position["entryTime"],
                "entryIndex": position["entryIndex"],
                "entryPrice": _round(position["entryPrice"], 4),
                "exitTime": bars[idx]["time"],
                "exitIndex": idx,
                "exitPrice": _round(price, 4),
                "lots": lots,
                "reason": reason,
                "signal": position["signal"],
                "takeProfit": _round(position["takeProfit"], 4) if position["takeProfit"] is not None else None,
                "stopLoss": _round(position["stopLoss"], 4),
                "profit": _round(profit),
                "capital": _round(capital),
                "holdBars": idx - position["entryIndex"],
            }
        )
        position = None

    pending: Optional[dict] = None  # 等待成交的限价挂单

    def levels(s: Signal, entry: float) -> tuple[Optional[float], float]:
        """按成交价算出 (止盈价或 None, 止损价)。给了绝对止损价就用它，否则用距离。"""
        if s.side == "long":
            tp = None if s.take_profit is None else entry + s.take_profit
            sl = s.stop_price if s.stop_price is not None else entry - s.stop_loss
        else:
            tp = None if s.take_profit is None else entry - s.take_profit
            sl = s.stop_price if s.stop_price is not None else entry + s.stop_loss
        return tp, sl

    def open_position(i: int, s: Signal, entry: float, limit: bool = False):
        nonlocal position
        tp, sl = levels(s, entry)
        position = {
            "side": s.side,
            "entryPrice": entry,
            "entryTime": bars[i]["time"],
            "entryIndex": i,
            "takeProfit": tp,
            "stopLoss": sl,
            "signal": s.reason,
            "limit": limit,  # 限价挂单成交：成交那根 K 线内也要检查止损
        }

    for i, b in enumerate(bars):
        # 0) 处理挂单：信号出现的【下一根】起才可能成交（本根收盘才产生的信号，不能用本根的价格成交）
        if position is None and pending is not None and i > pending["index"]:
            s = pending["signal"]
            _tp, sl = levels(s, s.entry_price)
            long_ = s.side == "long"
            if (long_ and b["low"] <= sl) or (not long_ and b["high"] >= sl):
                # 价格先破了止损位：这笔单的前提（止损位有效）已不成立，作废。
                # 同一根 K 线既触及挂单价又触及止损位时也按作废处理（无法判断先后，保守）
                pending = None
            elif (long_ and b["low"] <= s.entry_price) or (not long_ and b["high"] >= s.entry_price):
                # 开盘价已经越过挂单价（跳空）时按开盘价成交，更真实也更不乐观
                fill = min(s.entry_price, b["open"]) if long_ else max(s.entry_price, b["open"])
                open_position(i, s, fill, limit=True)
                pending = None
                # 成交当根继续往下走，让下面的止损判断也适用于这一根（成交后同一根打到止损要算出局）
            elif s.expire_bars is not None and i - pending["index"] >= s.expire_bars:
                pending = None  # 挂单超时未成交，撤单

        # 1) 先处理已有仓位的止盈止损（市价开仓当根不检查，开仓价就是该根收盘；挂单成交当根要检查）
        if position is not None and (position["entryIndex"] != i or position["limit"]):
            hit_price = hit_reason = None
            if position["side"] == "long":
                # 同一根 K 线内无法判断先后，按保守原则先判止损
                if b["low"] <= position["stopLoss"]:
                    hit_price, hit_reason = position["stopLoss"], "止损"
                elif position["takeProfit"] is not None and b["high"] >= position["takeProfit"]:
                    hit_price, hit_reason = position["takeProfit"], "止盈"
            else:
                if b["high"] >= position["stopLoss"]:
                    hit_price, hit_reason = position["stopLoss"], "止损"
                elif position["takeProfit"] is not None and b["low"] <= position["takeProfit"]:
                    hit_price, hit_reason = position["takeProfit"], "止盈"
            if hit_price is not None:
                close_position(i, hit_price, hit_reason)

        # 2) 空仓且没有挂单时才接收新信号
        if position is None and pending is None and signals[i] is not None:
            s: Signal = signals[i]
            if s.entry_price is None:
                open_position(i, s, b["close"])      # 市价：以收盘价开仓
            else:
                pending = {"signal": s, "index": i}  # 限价：挂出，下一根起才可能成交

    # 3) 数据结束仍有持仓：按最后收盘价强平
    if position is not None:
        close_position(len(bars) - 1, bars[-1]["close"], "强制平仓")

    return _build_result(sdef, symbol, lots, initial_capital, trades, signals, bars)


def _settle_managed(fills: list[dict], bars: list[dict], multiplier: float, initial_capital: float) -> list[dict]:
    """把自管仓位策略返回的成交结算成标准成交明细（盈亏、账户权益、序号）。

    fills 每项：{side, entryIndex, entryPrice, exitIndex, exitPrice, lots, reason, signal,
                 takeProfit(可选), stopLoss(可选)}。
    一轮里的多笔加仓共用同一个出场点，按平仓时间排序后逐笔累计权益，
    这样净值曲线、胜率、盈亏比等统计与普通策略完全同一口径（每笔加仓单独计一笔）。
    """
    ordered = sorted(fills, key=lambda f: (f["exitIndex"], f["entryIndex"]))
    capital = initial_capital
    trades: list[dict] = []
    for f in ordered:
        diff = f["exitPrice"] - f["entryPrice"] if f["side"] == "long" else f["entryPrice"] - f["exitPrice"]
        profit = diff * multiplier * f["lots"]
        capital += profit
        tp, sl = f.get("takeProfit"), f.get("stopLoss")
        trades.append(
            {
                "no": len(trades) + 1,
                "side": f["side"],
                "entryTime": bars[f["entryIndex"]]["time"],
                "entryIndex": f["entryIndex"],
                "entryPrice": _round(f["entryPrice"], 4),
                "exitTime": bars[f["exitIndex"]]["time"],
                "exitIndex": f["exitIndex"],
                "exitPrice": _round(f["exitPrice"], 4),
                "lots": f["lots"],
                "reason": f["reason"],
                "signal": f.get("signal", ""),
                "takeProfit": _round(tp, 4) if tp is not None else None,
                "stopLoss": _round(sl, 4) if sl is not None else None,
                "profit": _round(profit),
                "capital": _round(capital),
                "holdBars": f["exitIndex"] - f["entryIndex"],
            }
        )
    return trades


def _build_result(sdef, symbol, lots, initial_capital, trades, signals, bars) -> dict:
    stats = compute_stats(trades, initial_capital)
    equity = build_equity_curve(trades, initial_capital, bars)
    stats["maxDrawdown"], stats["maxDrawdownPct"] = _max_drawdown([p["equity"] for p in equity])
    stats["timeSpan"] = (
        f"{bars[0]['time'][:10].replace('-', '/')} ~ {bars[-1]['time'][:10].replace('-', '/')}" if bars else "--"
    )
    return {
        "strategy": {
            "id": sdef.id,
            "name": sdef.name,
            "description": sdef.description,
            "category": sdef.category,
            "period": sdef.period,
            "params": sdef.params or {},
            "managed": sdef.managed,   # 自管仓位：手数由策略自己决定，不使用页面的「每笔手数」
            "created": sdef.created,
        },
        "symbol": symbol,
        "marginRate": get_instrument_config(symbol).get("marginRate", DEFAULT_MARGIN_RATE),   # 保证金率（杠杆 = 1 / 保证金率）
        "lots": lots,
        "initialCapital": initial_capital,
        "stats": stats,
        "trades": trades,
        "equity": equity,
    }


def compute_stats(trades: list[dict], initial_capital: float) -> dict:
    n = len(trades)
    wins = [t["profit"] for t in trades if t["profit"] > 0]
    losses = [t["profit"] for t in trades if t["profit"] < 0]
    total = sum(t["profit"] for t in trades)
    avg_win = sum(wins) / len(wins) if wins else 0.0
    avg_loss = abs(sum(losses) / len(losses)) if losses else 0.0
    # 盈亏比 = 平均盈利 / 平均亏损；没有亏损单时无法计算，返回 None（前端显示 "--"/"∞"）
    if avg_loss > 0:
        pl_ratio = avg_win / avg_loss
    else:
        pl_ratio = None
    gross_win, gross_loss = sum(wins), abs(sum(losses))
    profit_factor = gross_win / gross_loss if gross_loss > 0 else None

    max_win_streak = max_loss_streak = cur_w = cur_l = 0
    for t in trades:
        if t["profit"] > 0:
            cur_w, cur_l = cur_w + 1, 0
        elif t["profit"] < 0:
            cur_l, cur_w = cur_l + 1, 0
        else:
            cur_w = cur_l = 0
        max_win_streak, max_loss_streak = max(max_win_streak, cur_w), max(max_loss_streak, cur_l)

    longs = [t for t in trades if t["side"] == "long"]
    shorts = [t for t in trades if t["side"] == "short"]

    def win_rate(ts):
        return _round(len([t for t in ts if t["profit"] > 0]) / len(ts) * 100) if ts else 0.0

    return {
        "tradeCount": n,
        "winCount": len(wins),
        "lossCount": len(losses),
        "winRate": _round(len(wins) / n * 100) if n else 0.0,
        "totalProfit": _round(total),
        "returnPct": _round(total / initial_capital * 100) if initial_capital else 0.0,
        "avgProfit": _round(total / n) if n else 0.0,
        "avgWin": _round(avg_win),
        "avgLoss": _round(avg_loss),
        "plRatio": _round(pl_ratio) if pl_ratio is not None else None,
        "profitFactor": _round(profit_factor) if profit_factor is not None else None,
        "maxWin": _round(max(wins)) if wins else 0.0,
        "maxLoss": _round(min(losses)) if losses else 0.0,
        "maxWinStreak": max_win_streak,
        "maxLossStreak": max_loss_streak,
        "longCount": len(longs),
        "shortCount": len(shorts),
        "longWinRate": win_rate(longs),
        "shortWinRate": win_rate(shorts),
        "longProfit": _round(sum(t["profit"] for t in longs)),
        "shortProfit": _round(sum(t["profit"] for t in shorts)),
        "avgHoldBars": _round(sum(t["holdBars"] for t in trades) / n, 1) if n else 0.0,
    }


def build_equity_curve(trades: list[dict], initial_capital: float, bars: list[dict]) -> list[dict]:
    """按成交（平仓）时间生成净值曲线，起点为第一根 K 线。"""
    if not bars:
        return []
    curve = [{"time": bars[0]["time"], "equity": _round(initial_capital), "tradeNo": 0}]
    for t in trades:
        curve.append({"time": t["exitTime"], "equity": t["capital"], "tradeNo": t["no"]})
    return curve


def _max_drawdown(equity: list[float]) -> tuple[float, float]:
    peak = None
    max_dd = max_dd_pct = 0.0
    for v in equity:
        peak = v if peak is None else max(peak, v)
        dd = peak - v
        if dd > max_dd:
            max_dd = dd
            max_dd_pct = dd / peak * 100 if peak > 0 else 0.0
    return _round(max_dd), _round(max_dd_pct)


def list_strategies() -> list[dict]:
    """策略列表，新创建的在最前（按创建日期由新到旧）。"""
    return [
        {
            "id": s.id,
            "name": s.name,
            "description": s.description,
            "category": s.category,
            "period": s.period,
            "params": s.params or {},
            "managed": s.managed,
            "created": s.created,
            "optionsSchema": s.options_schema or [],
        }
        for s in sorted_strategies()
    ]


def slice_recent_days(bars: list[dict], days: int) -> list[dict]:
    """取数据中最后 days 个自然日的 K 线（以数据最后一根的日期为基准，而不是今天）。"""
    if not bars or days <= 0:
        return bars
    from datetime import datetime, timedelta

    last = datetime.strptime(bars[-1]["time"], "%Y-%m-%d %H:%M:%S")
    start = (last - timedelta(days=days)).strftime("%Y-%m-%d %H:%M:%S")
    return [b for b in bars if b["time"] >= start]


def span_days(bars: list[dict]) -> int:
    """K 线数据覆盖的自然日数（首尾日期之差 + 1）。"""
    if not bars:
        return 0
    from datetime import datetime

    first = datetime.strptime(bars[0]["time"][:10], "%Y-%m-%d")
    last = datetime.strptime(bars[-1]["time"][:10], "%Y-%m-%d")
    return (last - first).days + 1


def data_coverage(all_bars: list[dict], days: int) -> dict:
    """所选 days 天相对于实际可得数据的覆盖情况。

    本地行情库里该合约导入的 tick 只覆盖有限的交易日，数据不足 days 天时，
    实际回测用的是全部可得数据，必须明确告诉用户，不能让「60 天」「90 天」悄悄变成同一份结果。
      availableDays：数据覆盖的自然日数
      requestedDays：用户选择的天数
      usedDays：本次回测实际覆盖的天数 = min(requested, available)
      truncated：所选范围超出可得数据（True 时前端提示「实际只有 N 天」）
    """
    available = span_days(all_bars)
    used = min(days, available) if available else 0
    return {
        "availableDays": available,
        "requestedDays": days,
        "usedDays": used,
        "truncated": bool(available) and days > available,
        "dataFrom": all_bars[0]["time"] if all_bars else None,
        "dataTo": all_bars[-1]["time"] if all_bars else None,
    }
