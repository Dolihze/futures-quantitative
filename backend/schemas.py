"""接口响应契约（pydantic）。

作用：
  1. 生成 OpenAPI（scripts/gen-openapi.py -> openapi.json），再生成前端类型，前后端字段不再靠人工对齐。
  2. tests/test_contract.py 用真实响应校验这些模型：后端改了字段而没同步这里，测试会失败。

这里的模型只描述响应，运行时不参与校验、不影响路由行为。
extra="allow"：没有逐字段列出的部分（如回测的 stats 明细）不会让校验失败，列出来的字段才是契约。
"""
from __future__ import annotations

from typing import Any, Optional

from pydantic import BaseModel, ConfigDict


class _Model(BaseModel):
    model_config = ConfigDict(extra="allow")


# ---------------------------------------------------------------------------
# 通用外壳
# ---------------------------------------------------------------------------
class ApiResult(_Model):
    """业务接口统一外壳。失败时 success=false + message；部分接口还带下面的标志。"""
    success: bool
    message: Optional[str] = None
    expired: Optional[bool] = None       # reviewId / depthId 已失效（后端重启）
    exists: Optional[bool] = None        # 409：同名文件已存在，需 overwrite 确认
    fileMissing: Optional[bool] = None   # 文件已被移动或删除


# ---------------------------------------------------------------------------
# 账号
# ---------------------------------------------------------------------------
class BrokerItem(_Model):
    value: str
    name: str
    tag: Optional[str] = None


class BrokerGroup(_Model):
    label: str
    items: list[BrokerItem]


class SavedAccount(_Model):
    broker: str
    username: str
    password: str


class SavedCredentials(_Model):
    saved: bool
    broker: Optional[str] = None
    username: Optional[str] = None
    password: Optional[str] = None
    # 全部已保存账号（最近登录的在前）；量化监控的接口不返回，所以可选
    accounts: Optional[list[SavedAccount]] = None


class LoginResult(ApiResult):
    data: Optional[Any] = None
    password_saved: Optional[bool] = None
    warning: Optional[str] = None


# ---------------------------------------------------------------------------
# 量化回测
# ---------------------------------------------------------------------------
class BacktestContract(_Model):
    """本地历史行情库里已导入的合约（回测页下拉用）。"""
    symbol: str
    name: str
    label: str
    dayCount: int                # 已导入的交易日数
    spanDays: int                # 这些交易日覆盖的自然日数（回测「全部」档位的天数，与 coverage.availableDays 同口径）
    start: str
    end: str
    tickCount: int


class BacktestContracts(ApiResult):
    default: str                 # 进页面默认加载的合约：最近使用的第一个，没有记录时是库里第一个
    recent: list[str] = []       # 最近手动选过的合约，最新在前，最多 5 个
    data: list[BacktestContract]


class BacktestRecentSymbol(ApiResult):
    recent: list[str] = []       # 记录后的最新列表，最新在前


class BacktestStrategyConfig(ApiResult):
    strategy: str
    saved: bool                  # 库里是否有该策略已保存的参数设置
    options: dict[str, Any]      # 按策略声明校验补全后的完整取值（没保存过 = 默认值）


class SessionDef(_Model):
    """品种的一个交易时段（北京时间）。nightTail=True 表示收盘在次日凌晨（跨零点）。"""
    key: str            # night / am1 / am2 / pm / am（中金所）
    name: str           # 夜盘 / 早盘一 / 早盘二 / 午盘 / 上午 / 下午
    start: str          # 'HH:MM'
    end: str            # 'HH:MM'
    startMin: int       # 从 0 点起算的分钟数
    endMin: int         # 同上；跨零点的段 > 1440
    nightTail: bool


class SessionInfo(_Model):
    """某个品种的交易时段，K 线按它剔除时段外的数据并画分界线。known=False：品种未收录，按默认模板。"""
    product: str
    productName: str
    exchange: str
    known: bool
    template: str
    templateName: str
    hasNight: bool
    sessions: list[SessionDef]


class SessionResult(SessionInfo, ApiResult):
    pass


class SessionProduct(_Model):
    product: str
    name: str
    exchange: str
    template: str
    templateName: str
    hasNight: bool
    sessions: list[str]   # ['21:00-23:00', '09:00-10:15', ...]


class SessionsAll(ApiResult):
    products: list[SessionProduct]
    meta: dict[str, Any]   # 数据来源 / 核对日期
    source: str            # bundled（内置）/ user（用户自定义文件覆盖）
    default: str


class KlineBar(_Model):
    time: str  # 'YYYY-MM-DD HH:mm:ss'
    open: float
    high: float
    low: float
    close: float
    volume: float
    session: Optional[int] = None   # 所属交易时段的下标（对应 sessions.sessions[i]）


class BacktestKline(ApiResult):
    data: list[KlineBar]
    symbol: str
    symbolName: str
    count: int


class BacktestCoverage(_Model):
    availableDays: int
    requestedDays: int
    usedDays: int
    truncated: bool
    dataFrom: Optional[str] = None
    dataTo: Optional[str] = None


class EquityPoint(_Model):
    time: str
    equity: float
    tradeNo: int


class BacktestOverviewItem(_Model):
    id: str
    name: str
    description: str
    category: str
    period: str
    managed: bool = False   # 自管仓位策略：手数由策略决定，不使用页面的「每笔手数」
    created: str = ""       # 策略创建日期 'YYYY-MM-DD HH:MM'，总览按它由新到旧排序
    stats: Optional[dict[str, Any]] = None
    equity: list[EquityPoint]
    error: Optional[str] = None
    coverage: Optional[BacktestCoverage] = None


class BacktestOverview(ApiResult):
    symbol: str
    symbolName: str
    days: int
    lots: int
    availableDays: int
    data: list[BacktestOverviewItem]


class StrategyInfo(_Model):
    id: str
    name: str
    description: str
    category: str
    period: str
    params: dict[str, Any]
    managed: bool = False
    created: str = ""


class BacktestStrategies(ApiResult):
    data: list[StrategyInfo]


class BacktestRun(ApiResult):
    strategy: StrategyInfo
    symbol: str
    symbolName: str
    marginRate: float = 0.11   # 该品种的保证金率；杠杆 = 1 / marginRate
    lots: int
    days: int
    period: str
    initialCapital: float
    stats: dict[str, Any]
    trades: list[dict[str, Any]]
    equity: list[EquityPoint]
    kline: list[KlineBar]
    coverage: BacktestCoverage


# ---------------------------------------------------------------------------
# 交易复盘
# ---------------------------------------------------------------------------
class ReviewOpenResult(ApiResult):
    """上传 / 打开交易记录文件的响应（两者结构一致）。"""
    reviewId: str
    filename: str
    products: list[str]
    start: str
    end: str
    tradeCount: int
    hasFee: bool
    days: list[str]
    warnings: list[str]
    saved: Optional[bool] = None
    overwritten: Optional[bool] = None
    removed: Optional[list[str]] = None     # 同日重复导入时被删除的旧文件名


class ReviewFile(_Model):
    name: str
    size: int
    mtime: int  # 秒级时间戳


class ReviewFiles(ApiResult):
    dir: str
    files: list[ReviewFile]


class ReviewFileDetail(ReviewFile):
    products: Optional[list[str]] = None
    days: Optional[list[str]] = None
    tradeCount: Optional[int] = None
    start: Optional[str] = None
    end: Optional[str] = None
    hasFee: Optional[bool] = None
    importedAt: Optional[int] = None  # 入库时间（秒级时间戳）；没入库的文件没有
    error: Optional[str] = None


class ReviewFilesDetail(ApiResult):
    dir: str
    files: list[ReviewFileDetail]


class SkippedFile(_Model):
    name: str
    error: str


class ReviewOverviewStats(_Model):
    totalPnl: float
    grossPnl: float
    totalFee: float
    closeCount: int
    winCount: int
    lossCount: int
    winRate: float
    maxDrawdown: float
    maxProfit: float
    maxLoss: float
    profitLossRatio: float
    tradingDays: int
    winDays: int
    lossDays: int
    dayWinRate: float
    volume: float
    turnover: float


class ReviewOverviewDay(_Model):
    day: str
    pnl: float
    grossPnl: float
    fee: float
    closeCount: int
    winCount: int
    lossCount: int
    volume: float
    cumPnl: float


class ReviewOverviewProduct(_Model):
    product: str
    pnl: float
    volume: float
    turnover: float
    turnoverRatio: float
    closeCount: int
    winCount: int
    lossCount: int
    winRate: float


class ReviewOverview(ApiResult):
    reviewId: str
    fileCount: int
    skipped: list[SkippedFile]
    warnings: list[str]
    allStart: str
    allEnd: str
    hasFee: bool
    days: list[ReviewOverviewDay]
    products: list[ReviewOverviewProduct]
    stats: ReviewOverviewStats
    start: str
    end: str


class ReviewDayTrades(ApiResult):
    day: str
    days: list[str]
    symbols: list[dict[str, Any]]


class ReviewDayKline(ApiResult):
    available: bool
    data: list[KlineBar]
    symbol: Optional[str] = None
    day: Optional[str] = None
    period: Optional[int] = None
    count: Optional[int] = None
    partial: Optional[bool] = None


# ---------------------------------------------------------------------------
# 深度行情
# ---------------------------------------------------------------------------
class DepthOpenResult(ApiResult):
    depthId: str
    filename: str
    symbol: str
    name: str
    tickCount: int
    levels: int
    days: list[str]
    start: str
    end: str
    hasBs: bool
    warnings: list[str]
    fileCount: Optional[int] = None
    saved: Optional[bool] = None
    overwritten: Optional[bool] = None
    savedName: Optional[str] = None
    originalName: Optional[str] = None


class DepthArchiveItem(_Model):
    label: str      # 压缩包内路径，如 202611/20261102/fu2611.zip
    status: str     # imported / overwritten / skipped / failed
    name: str       # 入库后的数据单元名（合约名_YYYYMMDD），失败时可能为空
    message: str
    symbol: str


class DepthArchiveFile(_Model):
    name: str       # 压缩包原文件名
    matched: int    # 该压缩包里命中的合约文件数
    ok: bool        # 压缩包本身是否正常处理（打不开 / 损坏 / 没有所选品种为 False）
    message: str


class DepthArchiveResult(ApiResult):
    products: list[str]
    archives: list[DepthArchiveFile] = []   # 逐个压缩包的处理情况
    perProduct: dict[str, int]   # 每个品种命中的合约文件数（0 表示压缩包里没有该品种）
    matched: int
    imported: int
    overwritten: int
    skipped: int
    failed: int
    contracts: list[str]
    items: list[DepthArchiveItem]
    originalName: Optional[str] = None


class DepthArchiveStage(ApiResult):
    stageId: str    # 分批上传会话 ID


class DepthArchiveStart(ApiResult):
    taskId: str
    products: list[str]
    originalName: str           # 展示名：单个压缩包为文件名，多个为「首个 等 N 个压缩包」
    archiveNames: list[str] = []


class DepthArchiveTask(ApiResult):
    taskId: str
    status: str     # running / done / error
    products: list[str]
    originalName: str
    archiveNames: list[str] = []
    done: int       # 已处理的合约文件数
    total: int      # 命中的合约文件总数（扫描完成前为 0）
    current: str    # 正在处理的压缩包内路径
    message: str    # status=error 时的原因
    result: Optional[DepthArchiveResult] = None


class DepthContractFile(_Model):
    """行情库里的一份数据单元（台账条目）：导入时 CSV 解析后存成列式文件，CSV 本身不保留。"""
    name: str           # 单元名，如 fu2611_20261102
    size: int           # 库文件大小（字节）
    mtime: int          # 导入时间（Unix 秒）
    tickCount: int
    days: list[str]
    start: str
    end: str
    hasBs: bool
    importedAt: int = 0     # 导入时间（Unix 秒），同 mtime
    source: str = ''        # 来源：单个导入是原文件名，批量导入是压缩包内路径


class DepthContract(_Model):
    symbol: str
    name: str
    fileCount: int
    files: list[DepthContractFile]
    tickCount: int
    days: list[str]
    dayCount: int
    missingDays: Optional[list[str]] = None   # 起止范围内是交易日但没导入的日期；交易日历不可用时为 null
    start: str
    end: str
    hasBs: bool
    mtime: int
    size: int


class DepthUnrecognized(_Model):
    name: str
    size: int
    mtime: int
    error: str


class DepthMigration(_Model):
    """以前版本导入的 CSV 迁移进行情库的后台进度。"""
    running: bool
    total: int      # 本轮要迁移的文件数
    done: int
    current: str
    pending: int    # 还没迁移的 CSV 个数


class DepthContracts(ApiResult):
    dir: str
    contracts: list[DepthContract]
    unrecognized: list[DepthUnrecognized]
    migration: Optional[DepthMigration] = None


class DepthFiles(ApiResult):
    dir: str
    files: list[ReviewFile]   # 行情库里的数据单元（name 为单元名）


class LhbSeatProduct(_Model):
    """龙虎榜台账里的一个品种（按品种 x 交易所汇总）。"""
    product: str
    exchange: str
    contractCount: int
    days: int
    start: str
    end: str
    rows: int
    seatCount: int


class LhbSeatSummary(ApiResult):
    products: list[LhbSeatProduct]
    totalRows: int
    size: int           # 库文件占用（字节）


class LhbSeatContract(_Model):
    contract: str       # 品种级汇总行没有合约，为空串
    days: int
    start: str
    end: str
    rows: int


class LhbSeatContracts(ApiResult):
    product: str
    contracts: list[LhbSeatContract]


class LhbSeatRankingRow(_Model):
    """龙虎榜一行：品种 x 合约 x 席位。

    某一侧持仓为 0 视为未上榜（不在这一侧的前 20 名，交易所没披露）：该侧的持仓和变动都为 null；
    net_position / net_change 在任一侧未上榜时为 null。"""
    trade_date: str
    exchange: str
    product: str
    contract: str       # 品种级汇总行为空串
    seat: str
    is_total: int       # 1 = 汇总行
    granularity: str
    long_position: Optional[float] = None
    long_change: Optional[float] = None
    short_position: Optional[float] = None
    short_change: Optional[float] = None
    net_position: Optional[float] = None    # 多头持仓 - 空头持仓
    net_change: Optional[float] = None      # 多头变动 - 空头变动


class LhbSeatRankingProduct(_Model):
    product: str
    exchange: str
    start: str
    end: str


class LhbSeatRanking(ApiResult):
    date: str           # 实际查询的交易日，库里没有任何数据时为空串
    product: str        # 筛选的品种，空串 = 全部
    rows: list[LhbSeatRankingRow]
    dates: list[str]    # 有数据的全部交易日（新到旧）
    products: list[LhbSeatRankingProduct]


class LhbSeatImportResult(ApiResult):
    name: str
    overwritten: bool
    rows: int
    days: int
    start: Optional[str] = None
    end: Optional[str] = None
    products: list[str]


class CalendarTradingDays(ApiResult):
    start: str
    end: str
    tradingDays: list[str]
    closedDays: list[str]     # 周末 + 法定节假日（只到 coveredTo）
    coveredTo: str            # 交易日历数据覆盖到的最后一天
    stale: bool               # true = 联网刷新失败，用的是过期缓存
    fetchedAt: int            # 日历拉取时间（Unix 秒）


# ---------------------------------------------------------------------------
# 契约注册表：(HTTP 方法, 路由规则) -> 响应模型。
# 未登记的接口（实盘交易、跟单等，字段由 CTP 决定、变化频繁）在 OpenAPI 里仍会出现，只是响应为通用 ApiResult。
# ---------------------------------------------------------------------------
RESPONSES: dict[tuple[str, str], type[BaseModel]] = {
    ("GET", "/api/brokers"): BrokerGroup,   # 实际返回 list[BrokerGroup]，见 gen-openapi 的特殊处理
    ("GET", "/api/credentials"): SavedCredentials,
    ("POST", "/api/login"): LoginResult,
    ("GET", "/api/backtest/contracts"): BacktestContracts,
    ("POST", "/api/backtest/recent-symbol"): BacktestRecentSymbol,
    ("GET", "/api/backtest/strategy-config/<strategy_id>"): BacktestStrategyConfig,
    ("PUT", "/api/backtest/strategy-config/<strategy_id>"): BacktestStrategyConfig,
    ("DELETE", "/api/backtest/strategy-config/<strategy_id>"): BacktestStrategyConfig,
    ("GET", "/api/backtest/kline"): BacktestKline,
    ("GET", "/api/backtest/strategies"): BacktestStrategies,
    ("GET", "/api/backtest/overview"): BacktestOverview,
    ("GET", "/api/backtest/run"): BacktestRun,
    ("POST", "/api/review/upload"): ReviewOpenResult,
    ("POST", "/api/review/open"): ReviewOpenResult,
    ("GET", "/api/review/files"): ReviewFiles,
    ("GET", "/api/review/files/detail"): ReviewFilesDetail,
    ("GET", "/api/review/overview"): ReviewOverview,
    ("GET", "/api/review/day-trades"): ReviewDayTrades,
    ("GET", "/api/review/day-kline"): ReviewDayKline,
    ("POST", "/api/depth/upload"): DepthOpenResult,
    ("POST", "/api/depth/upload-archive"): DepthArchiveStart,
    ("POST", "/api/depth/upload-archive/stage"): DepthArchiveStage,
    ("POST", "/api/depth/upload-archive/start"): DepthArchiveStart,
    ("GET", "/api/depth/archive-task"): DepthArchiveTask,
    ("POST", "/api/depth/open"): DepthOpenResult,
    ("POST", "/api/depth/open-contract"): DepthOpenResult,
    ("GET", "/api/depth/contracts"): DepthContracts,
    ("GET", "/api/depth/files"): DepthFiles,
    ("POST", "/api/lhb-seat/upload"): LhbSeatImportResult,
    ("GET", "/api/lhb-seat/summary"): LhbSeatSummary,
    ("GET", "/api/lhb-seat/contracts"): LhbSeatContracts,
    ("GET", "/api/lhb-seat/ranking"): LhbSeatRanking,
    ("GET", "/api/calendar/trading-days"): CalendarTradingDays,
    ("GET", "/api/sessions"): SessionResult,
    ("GET", "/api/sessions/all"): SessionsAll,
}
