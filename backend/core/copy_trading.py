"""量化监控：跟单引擎（多策略框架：目前只有「跟单」一个策略，可通过开关启停，以后可继续新增策略）。

策略开关见 config["strategies"]。
「跟单」策略内部用 follow_mode 选方向：reverse 反向跟单（默认）/ forward 正向跟单。
下面的数据流与「反向规则」按反向跟单描述；正向跟单则我方动作与对方相同（对方开多 -> 我开多），
限价偏移规则不变：我开空 = 成交价 + N 跳，我开多 = 成交价 - N 跳，见 FORWARD_ACTION / follow_open_price。

数据流：被监控账号（ctp_service 的只读监控会话）产生成交回报 -> on_source_trade()
        -> 入队 -> 工作线程按配置过滤信号并计算手数 / 价格 -> 通过【主会话】发出限价委托
        -> 追踪委托：开仓限价单一直挂着，直到对方平仓或该品种当前交易时段收盘才撤单（并记录），
           全部过程写入跟单记录。

反向规则：与被监控账号做相反的操作。
  * 对方开多（成交价 P）-> 我开空，限价 = P + 偏移跳数 × 最小变动价位（对方成交价上方）
  * 对方开空（成交价 P）-> 我开多，限价 = P - 偏移跳数 × 最小变动价位（对方成交价下方）
  * 对方平多 -> 我平空（买入平仓）；对方平空 -> 我平多（卖出平仓）；平仓固定市价

安全原则（涉及真实资金）：
  * 默认关闭；必须显式 start()，且 start() 之后才产生的成交才会被跟随（启动时记录基线）。
  * 开始前交易账号必须是空仓（_flat_check）：异常退出期间遗留的老仓位没有跟单记录对应，必须人工先处理。
  * 监控账号只读，本模块永远只通过主会话下单。
  * 任何拿不准的情况（行情缺失、合约未就绪、手数算出 0、信号过期）一律放弃并留痕，
    绝不"猜"一个价格或手数去下单。
  * 平仓类信号只平主账号【实际持有】的手数，绝不会因为多平而反向开仓。
  * 同一笔源成交（vt_tradeid）只处理一次。
  * 开仓单挂着期间不会被遗忘：对方平仓撤、收盘撤、停止跟单撤，三条路都有，不留无人管理的挂单。
"""
import json
import math
import os
import threading
import time
import queue
import collections

from backend.core import ctp_service, log_store, record_store, settings_store, db, notifier, trading_sessions

# 策略登记。每个策略在 config["strategies"][id] 里有自己独立的一份配置：
#   {"enabled": 开关, ...该策略自己的参数}，策略之间互不共用任何参数（包括品种白名单）。
# 以后新增策略：
#   1. 在 STRATEGIES 里登记 id / 名称 / 默认开关；2. 在 _strategy_defaults / _validate_strategy 里加该策略的默认值与校验；
#   3. 在 CopyEngine._handle 里加该策略的信号处理分支。
STRATEGY_REVERSE = "reverse"          # 跟单策略的 id（沿用旧 id 以兼容已保存的配置）；方向由 follow_mode 决定
STRATEGIES = {
    STRATEGY_REVERSE: {"label": "条件跟单", "default": True},      # 沿用旧版行为：默认开启，升级后不改变原有运行方式
}

# 跟单方向
FOLLOW_REVERSE = "reverse"  # 反向跟单：对方开多 -> 我开空
FOLLOW_FORWARD = "forward"  # 正向跟单：对方开多 -> 我开多
FOLLOW_MODES = (FOLLOW_REVERSE, FOLLOW_FORWARD)

# 手数模式
SIZE_MULTIPLE = "multiple"  # 固定倍数：源手数 × multiplier
SIZE_FIXED = "fixed"     # 固定手数：每笔成交固定跟 fixed_volume 手
SIZE_MODES = (SIZE_MULTIPLE, SIZE_FIXED)

# 开仓下单方式
ORDER_LIMIT = "limit"       # 限价下单：对方成交价 ± price_offset_ticks 跳
ORDER_MARKET = "market"     # 市价下单：直接市价（涨跌停价模拟）开仓，不用偏移
ORDER_TYPES = (ORDER_LIMIT, ORDER_MARKET)

# 跟单记录状态
ST_SUBMITTED = "已委托"
ST_FILLED = "已成交"
ST_PARTIAL = "部分成交"
ST_CANCELLED = "已撤单"
ST_REJECTED = "已拒绝"
ST_SKIPPED = "已跳过"
ST_FAILED = "失败"

# 跟单记录「说明」里的策略前缀：多个策略共用同一张记录表，靠它分清是哪个策略写的
REVERSE_TAG = "[反向跟单]"
FORWARD_TAG = "[正向跟单]"
_FOLLOW_TAGS = {FOLLOW_REVERSE: REVERSE_TAG, FOLLOW_FORWARD: FORWARD_TAG}

MAX_RECORDS = 500
MAX_LOGS = 300

# 跟单策略自己的参数
REVERSE_DEFAULTS = {
    "follow_mode": FOLLOW_REVERSE,  # 跟单方向：reverse 反向 / forward 正向
    "size_mode": SIZE_MULTIPLE,
    "multiplier": 1.0,          # multiple 模式的倍数
    "fixed_volume": 1,          # fixed 模式的每笔手数
    "order_type": ORDER_LIMIT,  # 开仓下单方式：limit 限价（按偏移跳数）/ market 市价（不用偏移）
    "price_offset_ticks": 2,    # 开仓限价相对对方成交价的偏移跳数（我开空 +N 跳，我开多 -N 跳，两种方向一致）；仅限价下单用；
                                # 平仓固定用市价，见 CLOSE_PRICE_MODE
    "symbol_whitelist": [],     # 品种白名单（合约代码前缀字母，如 ["rb", "ag"]），空 = 全部
}

# 信号有效期（秒，从对方成交算起，固定值、不可配置）：信号到达时已过期的开仓信号直接丢弃。
# 防的是掉线重连后回放的当日旧成交、网络严重延迟时用过期价格开仓。
# 注意它只管「要不要跟」，与「已挂出的开仓单何时撤」无关：开仓单挂出后一直挂着，
# 直到对方平仓（见 _cancel_pending_opens）或该品种当前交易时段收盘（见 _track / trading_sessions.session_close_at）。
SIGNAL_MAX_AGE = 60.0


def _strategy_defaults(sid):
    """某个策略的默认配置（含 enabled），每次返回新对象。"""
    base = REVERSE_DEFAULTS
    d = dict(base)
    d["symbol_whitelist"] = list(base["symbol_whitelist"])
    d["enabled"] = STRATEGIES[sid]["default"]
    return d


DEFAULT_CONFIG = {"strategies": {sid: _strategy_defaults(sid) for sid in STRATEGIES}}

# 平仓一律用市价（用涨跌停价模拟的限价单）：平仓信号不管多久才到，到达即平，
# 不受信号有效期约束，也不存在“未成交撤单”
CLOSE_PRICE_MODE = "market"

# 开仓偏移跳数的允许范围
PRICE_OFFSET_TICKS_MIN = 0
PRICE_OFFSET_TICKS_MAX = 100

# 平仓单（市价、不撤单）下单后最多追踪多久（秒）；超过就按当前状态写回记录
_CLOSE_TRACK_SECONDS = 30
_PNL_RETRY_SECONDS = 2.0     # 平仓单结束后等成交回报入库、重试算平仓盈亏的最长时间
# 开仓单下单时算不出所在时段的收盘时间（时段表异常 / 下单时恰在休市）的兜底保留时长（秒）。
# 正常情况用不到：开仓信号来自对方刚成交的操作，下单那一刻必然在某个交易时段内
_FALLBACK_OPEN_HOLD_SECONDS = 300
# 收盘撤单：最多发几次、每次间隔多久（秒）。撤单请求可能丢（网络抖动 / 柜台繁忙），发一次不确认不可靠
_CLOSE_CANCEL_TRIES = 3
_CLOSE_CANCEL_RETRY_SECONDS = 5.0


def _product_of(symbol):
    """rb2610 -> rb（合约代码里的字母前缀，转小写）。"""
    letters = []
    for ch in symbol:
        if ch.isalpha():
            letters.append(ch)
        else:
            break
    return "".join(letters).lower()


def normalize_whitelist(wl):
    """品种白名单规整：支持逗号 / 空格分隔的字符串或列表，去重、转小写、排序。"""
    if isinstance(wl, str):
        wl = wl.replace("，", ",").replace(" ", ",").split(",")
    return sorted({str(x).strip().lower() for x in (wl or []) if str(x).strip()})


def _validate_reverse(raw):
    """校验跟单策略自己的参数。返回规整后的 dict；不合法抛 ValueError。"""
    d = dict(REVERSE_DEFAULTS)

    def num(key, lo=0.0, hi=None, allow_zero=True):
        v = raw.get(key, d[key])
        try:
            v = float(v)
        except (TypeError, ValueError):
            raise ValueError(f"{key} 必须是数字")
        if not math.isfinite(v) or v < lo or (hi is not None and v > hi) or (not allow_zero and v == 0):
            raise ValueError(f"{key} 超出允许范围")
        return v

    follow_mode = str(raw.get("follow_mode", d["follow_mode"]))
    if follow_mode not in FOLLOW_MODES:
        raise ValueError("跟单方向不正确")
    d["follow_mode"] = follow_mode
    mode = str(raw.get("size_mode", d["size_mode"]))
    if mode not in SIZE_MODES:
        raise ValueError("手数模式不正确")
    d["size_mode"] = mode
    d["multiplier"] = num("multiplier", 0.0, 100.0, allow_zero=False)
    fv = num("fixed_volume", 0.0, 10000.0, allow_zero=False)
    if fv != int(fv):
        raise ValueError("固定手数必须是整数")
    d["fixed_volume"] = int(fv)
    order_type = str(raw.get("order_type", d["order_type"]))
    if order_type not in ORDER_TYPES:
        raise ValueError("下单方式不正确")
    d["order_type"] = order_type
    ticks = num("price_offset_ticks", PRICE_OFFSET_TICKS_MIN, PRICE_OFFSET_TICKS_MAX)
    if ticks != int(ticks):
        raise ValueError("偏移跳数必须是整数")
    d["price_offset_ticks"] = int(ticks)
    # 旧配置里的 follow_timeout（开仓时限）已废弃：多余字段不报错、不保留，这里不读它
    d["symbol_whitelist"] = normalize_whitelist(raw.get("symbol_whitelist", d["symbol_whitelist"]))
    return d


def _migrate_legacy(raw):
    """旧版本的扁平配置（顶层就是 size_mode / multiplier / ... / symbol_whitelist）-> 新结构。

    这些参数原本只属于反向跟单，迁移到 strategies.reverse 下；已有新结构的不动。"""
    if not isinstance(raw, dict):
        return raw
    sw = raw.get("strategies")
    if sw is not None and not isinstance(sw, dict):
        return raw                          # 类型非法：不当旧格式处理，交给 validate_config 报错
    # 新结构：strategies 里至少有一个值是 dict（每个策略一份独立配置）
    if isinstance(sw, dict) and any(isinstance(v, dict) for v in sw.values()):
        return raw
    # 旧版扁平配置：这些参数原本只属于反向跟单；上一个过渡版本里 strategies 是 {id: bool}，保留其中的开关值
    flat = {k: raw[k] for k in REVERSE_DEFAULTS if k in raw}
    if any(not isinstance(v, bool) for v in (sw or {}).values()):
        return raw                          # 既不是新结构也不是合法的旧格式：交给 validate_config 报错，不静默忽略
    new = {"strategies": {STRATEGY_REVERSE: dict(flat)}}
    for sid, v in (sw or {}).items():
        if sid in STRATEGIES:
            new["strategies"].setdefault(sid, {})["enabled"] = v
    return new


def validate_config(raw):
    """校验并规整配置。返回 (config, error)。不信任前端。

    结构：{"strategies": {策略 id: {"enabled": bool, ...该策略自己的参数}}}。
    每个策略的参数各自校验、各自存放，互不共用。"""
    raw = _migrate_legacy(raw or {})
    try:
        sw = raw.get("strategies", None)
        if sw is not None and not isinstance(sw, dict):
            raise ValueError("策略配置格式不正确")
        sw = sw or {}
        strategies = {}
        for sid in STRATEGIES:
            s = sw.get(sid)
            if s is None:
                s = {}
            if not isinstance(s, dict):
                raise ValueError(f"策略「{STRATEGIES[sid]['label']}」配置格式不正确")
            enabled = s.get("enabled", STRATEGIES[sid]["default"])
            if not isinstance(enabled, bool):
                raise ValueError(f"策略「{STRATEGIES[sid]['label']}」的开关必须是 true / false")
            try:
                params = _validate_reverse(s)       # 目前只有反向跟单；新增策略时在这里按 sid 分派各自的校验
            except ValueError as e:
                raise ValueError(f"{STRATEGIES[sid]['label']}：{e}")
            params["enabled"] = enabled
            strategies[sid] = params
        # 未知 / 已移除的策略 id 直接丢弃（例如旧版本保存的 anti_grid 配置）
    except ValueError as e:
        return None, str(e)
    return {"strategies": strategies}, ""


def default_config():
    """默认配置（每次返回全新对象，调用方可随意修改）。"""
    return {"strategies": {sid: _strategy_defaults(sid) for sid in STRATEGIES}}


def enabled_strategies(cfg):
    return {sid: bool(cfg["strategies"][sid]["enabled"]) for sid in STRATEGIES}


# ----------------------------------------------------------------------------
# 配置本地存储：下次打开软件时恢复上次的跟单配置
# ----------------------------------------------------------------------------
# 存放在统一设置库 settings.db（键 copy.config，见 settings_store），和自选、交易设置一起备份 / 迁移。
# 配置里没有账号密码等敏感信息。
#
# 旧版本把配置存成 %LOCALAPPDATA%\futures-quantitative\copy_config.json。升级后第一次读取时：
#   库里已有配置 -> 以库为准；库里没有 -> 读旧文件，合法就导入库，并把旧文件改名为 .migrated 留作备份。
# 库不可用（写失败）时退回写旧文件，保证配置不会因为数据库故障而丢失。
CONFIG_FILENAME = "copy_config.json"      # 旧版文件名：仅用于一次性导入，和库写失败时的兜底


def config_path():
    """旧版 JSON 配置文件的路径（升级导入 / 库故障兜底用）。"""
    return os.path.join(db.data_dir(), CONFIG_FILENAME)


def _write_config_file(cfg):
    """写旧版 JSON 文件（原子替换，避免写到一半崩溃留下坏文件）。失败返回 False。"""
    path = config_path()
    try:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        tmp = path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(cfg, f, ensure_ascii=False)
        os.replace(tmp, path)
        return True
    except OSError as e:
        print(f"[Copy] 配置文件保存失败: {e}")
        return False


def save_config(cfg):
    """保存（已校验的）配置到设置库。库写失败时退回旧版文件兜底。失败只打印，不影响跟单本身。返回是否保存成功。"""
    if settings_store.set(settings_store.KEY_COPY_CONFIG, cfg):
        return True
    print("[Copy] 配置写入设置库失败，退回保存到配置文件")
    return _write_config_file(cfg)


def _validated(raw, source):
    """校验读到的原始配置：不是对象 / 校验不通过返回 None，否则返回补齐、清洗后的配置。"""
    if not isinstance(raw, dict):
        return None
    cfg, err = validate_config(raw)
    if err:
        print(f"[Copy] 已保存的配置不合法（{err}，来源：{source}），使用默认配置")
        return None
    return cfg


def _read_config_file():
    """读旧版 JSON 文件的原始内容。没有文件返回 (None, False)；文件存在但读不出来返回 (None, True)。"""
    path = config_path()
    try:
        with open(path, "r", encoding="utf-8") as f:
            return json.load(f), True
    except FileNotFoundError:
        return None, False
    except (OSError, ValueError) as e:
        print(f"[Copy] 配置文件读取失败: {e}")
        return None, True


def load_config():
    """读取上次保存的配置并重新校验；没有记录、数据损坏或校验不通过都返回默认配置（不抛异常）。
    校验会补齐新版本新增的字段、丢弃已移除的旧字段（如 price_mode）。"""
    if settings_store.has(settings_store.KEY_COPY_CONFIG):
        cfg = _validated(settings_store.get(settings_store.KEY_COPY_CONFIG), "设置库")
        return cfg if cfg is not None else default_config()

    # 库里还没有：可能是旧版本升级上来的，尝试一次性导入旧文件
    raw, existed = _read_config_file()
    if not existed:
        return default_config()
    cfg = _validated(raw, "配置文件")
    if cfg is None:
        return default_config()          # 旧文件坏了 / 不合法：不导入，也不改名，留着让人排查
    path = config_path()
    if settings_store.set(settings_store.KEY_COPY_CONFIG, cfg):
        try:
            os.replace(path, path + ".migrated")
            print(f"[Copy] 已把旧配置文件导入设置库：{os.path.basename(path)}")
        except OSError as e:
            print(f"[Copy] 旧配置文件改名失败（已导入，下次以设置库为准）: {e}")
    return cfg


def compute_volume(cfg, src_volume, remainder=0.0):
    """计算跟单手数。返回 (手数 int, 新的取整余量 float, 说明)。

    取整规则：向下取整，但把被舍掉的小数累积进 remainder，下一笔一并计入——
    这样长期来看跟单总量不会因为每笔都被向下取整而系统性偏小。"""
    if cfg["size_mode"] == SIZE_FIXED:
        return int(cfg["fixed_volume"]), 0.0, f"固定 {cfg['fixed_volume']} 手"

    raw = src_volume * cfg["multiplier"]
    note = f"{src_volume:g} × 倍数 {cfg['multiplier']:g}"

    total = raw + remainder
    vol = int(math.floor(total + 1e-9))
    return vol, max(total - vol, 0.0), f"{note} = {raw:.3f}（含余量 {remainder:.3f}）→ {vol} 手"


def classify(trade_offset, trade_direction):
    """把源成交的 (开平, 买卖方向) 转成 action。

    trade_offset: vnpy Offset.value（开 / 平 / 平今 / 平昨）；trade_direction: 多 / 空（买入 / 卖出方向）。
    返回 action（open_long / open_short / close_long / close_short）或 None。"""
    is_open = trade_offset == "开"
    is_close = trade_offset in ("平", "平今", "平昨")
    if not (is_open or is_close):
        return None
    if is_open:
        return "open_long" if trade_direction == "多" else "open_short"
    # 买入平仓 = 平空；卖出平仓 = 平多
    return "close_short" if trade_direction == "多" else "close_long"


# 反向跟单：对方的动作 -> 我方的动作
REVERSE_ACTION = {
    "open_long": "open_short",
    "open_short": "open_long",
    "close_long": "close_short",     # 对方卖出平多 -> 我买入平空
    "close_short": "close_long",     # 对方买入平空 -> 我卖出平多
}

# 正向跟单：对方的动作 -> 我方的动作（与对方相同）
FORWARD_ACTION = {
    "open_long": "open_long",
    "open_short": "open_short",
    "close_long": "close_long",      # 对方卖出平多 -> 我也卖出平多
    "close_short": "close_short",    # 对方买入平空 -> 我也买入平空
}

FOLLOW_ACTION = {FOLLOW_REVERSE: REVERSE_ACTION, FOLLOW_FORWARD: FORWARD_ACTION}


def reverse_open_price(src_action, src_price, pricetick, offset_ticks):
    """反向开仓限价：对方开多 -> 我开空，价格 = 成交价 + N 跳；对方开空 -> 我开多，价格 = 成交价 - N 跳。
    结果规整到最小变动价位。返回 (price, error)。"""
    return follow_open_price(REVERSE_ACTION[src_action], src_price, pricetick, offset_ticks)


def follow_open_price(my_action, src_price, pricetick, offset_ticks):
    """开仓限价（正反向通用，只看我方动作）：我开空 -> 成交价 + N 跳（卖得更高）；我开多 -> 成交价 - N 跳（买得更低）。
    结果规整到最小变动价位。返回 (price, error)。"""
    try:
        src_price = float(src_price)
        tick = float(pricetick)
    except (TypeError, ValueError):
        return None, "对方成交价或合约最小变动价位无效"
    if not math.isfinite(src_price) or src_price <= 0 or not math.isfinite(tick) or tick <= 0:
        return None, "对方成交价或合约最小变动价位无效"
    sign = 1 if my_action == "open_short" else -1
    n = round(src_price / tick) + sign * int(offset_ticks)
    s = f"{tick:.10f}".rstrip("0").rstrip(".")
    decimals = len(s.split(".")[1]) if "." in s else 0
    price = round(n * tick, decimals)
    if price <= 0:
        return None, f"计算出的限价 {price:g} 无效"
    return price, ""


def _alert(event, text, key=None):
    """发异常提醒。提醒模块出任何问题都不能影响跟单本身（暂停 / 停止 / 信号处理都在关键路径上）。"""
    try:
        notifier.alert(event, text, key=key)
    except Exception as e:  # noqa: BLE001
        print(f"[Copy] 异常提醒失败（已忽略）：{type(e).__name__}: {e}")


def _notifier_call(func):
    try:
        func()
    except Exception as e:  # noqa: BLE001
        print(f"[Copy] 提醒模块调用失败（已忽略）：{type(e).__name__}: {e}")


class CopyEngine:
    def __init__(self):
        self._lock = threading.RLock()
        self.config = default_config()
        self.running = False
        self.paused_reason = ""          # 非空 = 因账号断连被自动暂停
        self.started_at = 0.0
        self.baseline_ts = 0.0           # 只跟 baseline_ts 之后到达的成交
        self.follow_count = 0            # 本次运行已发起的跟单次数
        self.seen = set()                # 已处理过的源 vt_tradeid
        self.remainders = collections.defaultdict(float)   # (vt_symbol, action) -> 取整余量
        # 已委托、尚未结束的开仓跟单：(vt_symbol, 我方 action) -> [rec, ...]。
        # 对方随后平仓时据此撤掉还没成交的部分
        self.pending_opens = collections.defaultdict(list)
        self.records = collections.deque(maxlen=MAX_RECORDS)   # 最新在左
        self.logs = collections.deque(maxlen=MAX_LOGS)
        self._loaded_acc = None          # 内存里的记录 / 日志当前属于哪个交易账号 (broker, username)；None = 还没加载过
        self._seq = 0
        self._q = queue.Queue()
        self._worker = None
        self._watch = None
        self._stop_evt = threading.Event()

    # ------------------------------------------------------------------ 日志 / 记录
    def log(self, msg, level="info"):
        now = time.time()
        local = time.localtime(now)
        entry = {"ts": now, "date": time.strftime("%Y-%m-%d", local), "time": time.strftime("%H:%M:%S", local),
                 "level": level, "msg": msg}
        acc = self._account()
        self._ensure_account(acc)       # 账号变了（换号登录）先把内存列表换成新账号的，再追加这一条
        with self._lock:
            self.logs.appendleft(entry)
        log_store.add(now, level, msg, acc[0], acc[1])      # 同时写入数据库（带账号），关闭客户端后不丢
        print(f"[Copy] {msg}")

    def load_saved_logs(self, purge=True):
        """启动软件时：清理超过保留期的旧日志，并把最近的日志载入内存供界面展示。

        purge=False：只重新载入、不清理（导入数据后刷新界面用——清理是启动时的职责，不能把刚导入的日志顺手删掉）。"""
        if purge:
            log_store.purge_old()
        acc = self._account()
        with self._lock:
            self._loaded_acc = acc
        self._reload_logs(acc)

    @staticmethod
    def _logged_in(acc):
        return bool(acc[0] or acc[1])

    def _reload_logs(self, acc):
        """把内存里的运行日志换成交易账号 acc 的（最近 MAX_LOGS 条）。没登录交易账号时为空——不显示任何账号的日志。"""
        rows = log_store.recent(MAX_LOGS, acc[0], acc[1]) if self._logged_in(acc) else []
        entries = [
            {"ts": r["ts"], "date": time.strftime("%Y-%m-%d", time.localtime(r["ts"])),
             "time": time.strftime("%H:%M:%S", time.localtime(r["ts"])),
             "level": r["level"], "msg": r["msg"]}
            for r in rows
        ]
        with self._lock:
            self.logs.clear()
            self.logs.extend(entries)      # recent() 已是最新在前，与 appendleft 的顺序一致

    def _ensure_account(self, acc):
        """界面展示的跟单记录 / 运行日志按【交易账号】区分：账号变了（换号登录 / 退出登录）就把内存列表换成新账号的。

        不在登录 / 退出的路由里挂钩，而是每次读写前对一下账号：不管账号是怎么变的（重新登录、会话断开后重连、
        测试里直接换会话），列表都不会错位。账号没变时只比较两个字符串，开销可忽略。"""
        with self._lock:
            if self._loaded_acc == acc:
                return
            self._loaded_acc = acc          # 先占位：reload 里还会调用 log() / 取锁，避免重复触发
        self._reload_logs(acc)
        self._reload_records(acc)

    def _new_record(self, **kw):
        now = time.time()
        local = time.localtime(now)
        rec = {"id": 0, "ts": now, "day": time.strftime("%Y-%m-%d", local), "time": time.strftime("%H:%M:%S", local),
               "symbol": "", "src_action": "", "src_volume": 0, "src_price": 0,
               "action": "", "volume": 0, "price": None, "status": "", "message": "",
               "vt_orderids": [], "traded": 0, "close_pnl": None}
        rec.update(kw)
        acc = self._account()
        self._ensure_account(acc)
        # 入库拿到数据库分配的 id（重启后编号接着往下排）；入库失败退回内存自增编号，界面照常显示
        db_id = record_store.add(now, rec["day"], acc[0], acc[1], rec)
        with self._lock:
            if db_id is None:
                self._seq += 1
                db_id = self._seq
            rec["id"] = db_id
            self.records.appendleft(rec)
        return rec

    @staticmethod
    def _account():
        """当前交易账号 (broker, username)；还没登录（或会话正在退出）时为 ("", "")。"""
        try:
            return ctp_service.current_user() or ("", "")
        except Exception:  # noqa: BLE001
            return ("", "")

    def _save_record(self, rec):
        """记录的状态 / 成交手数 / 说明变了：同步写回数据库（失败只打印，不影响跟单）。"""
        with self._lock:
            snapshot = dict(rec)
        record_store.update(snapshot["id"], snapshot)

    def load_saved_records(self):
        """启动软件时：把数据库里最近的跟单记录载入内存，重启后界面仍能看到之前的记录。

        只载入【当前内存里还没有的】，且按 id 倒序（最新在左，与 appendleft 的顺序一致）。"""
        acc = self._account()
        with self._lock:
            self._loaded_acc = acc
        self._reload_records(acc)

    def _reload_records(self, acc):
        """把内存里的跟单记录换成交易账号 acc 的（最近 MAX_RECORDS 条）。没登录交易账号时为空。"""
        saved = record_store.recent(MAX_RECORDS, acc[0], acc[1]) if self._logged_in(acc) else []
        entries = []
        for r in saved:
            r["time"] = time.strftime("%H:%M:%S", time.localtime(r["ts"]))
            entries.append(r)
        with self._lock:
            self.records.clear()
            self.records.extend(entries)

    # ------------------------------------------------------------------ 启停
    @staticmethod
    def _start_precheck():
        """启动前置：监控账号数据（权益 / 合约 / 当日历史成交）与交易账号合约都已就绪。返回 (ok, 原因)。"""
        try:
            ok, why = ctp_service.monitor_ready()
            if not ok:
                return False, why
            ok, why = ctp_service.my_ready()
            if not ok:
                return False, why
            return CopyEngine._flat_check()
        except Exception:  # noqa: BLE001
            return False, "账号数据状态获取失败"

    @staticmethod
    def _data_precheck():
        """只看账号数据是否加载完（不含「空仓」校验）。前端据此决定启动按钮是否置灰：
        有未平仓持仓时按钮仍可点，点击后由 start() 拒绝并提示。返回 (ok, 原因)。"""
        try:
            ok, why = ctp_service.monitor_ready()
            if not ok:
                return False, why
            return ctp_service.my_ready()
        except Exception:  # noqa: BLE001
            return False, "账号数据状态获取失败"

    @staticmethod
    def _flat_check():
        """量化（交易）账号必须是空仓才能开始跟单。返回 (ok, 原因)。

        为什么：程序异常退出 / 断线期间对方平了仓而我方没平，重启后这些老仓位没有任何跟单记录对应，
        跟单引擎按「合约 + 方向」的账户总持仓平仓，会和新仓位混在一起，既可能该平的平不掉，也可能误平。
        所以开始前强制人工清掉。持仓数据还没从柜台返回时无法确认是否空仓，同样拒绝。"""
        positions, err = ctp_service.my_open_positions()
        if positions is None:
            return False, err
        if positions:
            detail = "、".join(f"{p['symbol']} {p['direction']}{p['volume']:g}手" for p in positions[:5])
            more = f" 等共 {len(positions)} 个" if len(positions) > 5 else ""
            return False, f"当前交易账号还有未平仓的持仓（{detail}{more}），请先手动平仓后再开始跟单"
        return True, ""

    def start(self, config):
        cfg, err = validate_config(config)
        if err:
            return {"success": False, "message": f"配置不正确：{err}"}
        if not ctp_service.monitor_connected():
            return {"success": False, "message": "请先登录被监控账号"}
        if not ctp_service.is_connected():
            return {"success": False, "message": "当前交易账号未连接，无法跟单"}
        if not any(enabled_strategies(cfg).values()):
            return {"success": False, "message": "请至少开启一个策略"}
        # 数据未加载完不能开始：权益 / 合约 / 当日历史成交回放没完成时启动，回放的历史成交会被当成新信号
        ok, why = self._start_precheck()
        if not ok:
            return {"success": False, "message": why}
        with self._lock:
            if self.running:
                return {"success": False, "message": "跟单已在运行"}
            self.config = cfg
            save_config(cfg)
            self.running = True
            self.paused_reason = ""
            self.started_at = time.time()
            self.baseline_ts = self.started_at     # 基线：此刻之前的成交一律不跟
            self.follow_count = 0
            self.remainders.clear()
            self.pending_opens.clear()
            # 每次运行用全新的停止事件：旧线程只认旧事件，绝不会被新一轮 start() 复活
            self._stop_evt = threading.Event()
            # 清空启动前可能残留在队列里的信号
            try:
                while True:
                    self._q.get_nowait()
                    self._q.task_done()     # 取走的信号也要计数，否则 join() 会永远等不到
            except queue.Empty:
                pass
        self._worker = threading.Thread(target=self._run, args=(self._stop_evt,), daemon=True, name="copy-worker")
        self._worker.start()
        self._watch = threading.Thread(target=self._watchdog, args=(self._stop_evt,), daemon=True, name="copy-watch")
        self._watch.start()
        on = "、".join(STRATEGIES[k]["label"] for k, v in enabled_strategies(cfg).items() if v)
        self.log(f"跟单已启动（策略：{on}），只跟随此刻之后的新成交", "warn")
        _notifier_call(notifier.start_heartbeat)    # 外部心跳：进程崩溃 / 断网 / 关机时靠它兜底（未配置则什么都不做）
        return {"success": True, "message": "跟单已启动"}

    def _cancel_all_pending_opens(self, why):
        """撤掉所有还挂着的开仓单（跟单停止 / 自动暂停时用）。返回发出了撤单请求的笔数。

        为什么必须撤：开仓单现在是一直挂着的，只有「对方平仓」或「收盘」才撤。停止 / 暂停期间对方的平仓信号不再处理，
        这些单子若留着，之后一旦成交就会变成没有任何跟单逻辑管理的孤儿仓位（也正是启动前要求空仓所防的情形）。
        已成交的部分不动（那是真实持仓，需要人工处理）；这里只撤未成交的部分。

        日志区分两种结果：撤单请求已发出的笔数；以及「撤单时委托已经结束」（刚好成交 / 已撤）的笔数——
        后者没有东西可撤，但若有成交，说明停止的同时多了一笔仓位，提醒人工核对。"""
        with self._lock:
            recs = [r for lst in self.pending_opens.values() for r in lst if not r.get("cancel_by_close")]
            for r in recs:
                r["cancel_by_stop"] = True          # 让 _track 收尾时写入正确的说明
        sent_n = ended_n = 0
        for r in recs:
            sent = False
            for oid in r["vt_orderids"]:
                try:
                    sent = ctp_service.my_cancel(oid) or sent
                except Exception as e:  # noqa: BLE001  一笔撤单失败不能挡住其余的
                    print(f"[Copy] {why}时撤单失败 {oid}: {type(e).__name__}: {e}")
            if sent:
                sent_n += 1
            else:
                ended_n += 1
        if sent_n:
            self.log(f"{why}：已撤销 {sent_n} 笔还没成交的开仓委托", "warn")
        if ended_n:
            self.log(f"{why}：另有 {ended_n} 笔开仓委托在撤单时已结束（可能刚好成交），请核对持仓", "warn")
        return sent_n

    def stop(self, reason="用户停止"):
        """停止跟单：不再处理新的对方成交，并撤掉还挂着的开仓单；已发出的平仓单仍由各自的追踪线程跟到结束。"""
        with self._lock:
            was = self.running
            self.running = False
            self._stop_evt.set()
        if was:
            self.log(f"跟单已停止：{reason}", "warn")
            self._cancel_all_pending_opens("跟单已停止")
            _notifier_call(notifier.stop_heartbeat)
            # 用户自己点的「停止」「断开监控账号」不需要短信；其余原因（程序内部触发的停止）要通知
            if reason not in _QUIET_STOP_REASONS:
                _alert(notifier.EV_STOPPED, f"跟单已停止:{reason}")
        return {"success": True, "message": "跟单已停止"}

    def update_config(self, config):
        """运行中改配置（仅对之后的信号生效），并保存到本地。

        策略开关（enabled）在运行中不允许变更，必须停止后再改。各策略自己的参数可以改，只对之后的信号生效。"""
        cfg, err = validate_config(config)
        if err:
            return {"success": False, "message": f"配置不正确：{err}"}
        with self._lock:
            if self.running and enabled_strategies(cfg) != enabled_strategies(self.config):
                return {"success": False, "message": "运行中不能修改策略开关，请先停止跟单"}
            self.config = cfg
            save_config(cfg)
        self.log("跟单配置已更新", "info")
        return {"success": True, "message": "配置已更新"}

    def load_saved_config(self):
        """启动软件时加载上次保存的配置（只在未运行时生效）。"""
        cfg = load_config()
        with self._lock:
            if not self.running:
                self.config = cfg
        return cfg

    def save_draft_config(self, config):
        """未启动时也保存表单里的配置（不启动跟单），下次打开软件时恢复。"""
        cfg, err = validate_config(config)
        if err:
            return {"success": False, "message": f"配置不正确：{err}"}
        with self._lock:
            if self.running:
                # 运行中表单是置灰的，正常不会走到这里；万一走到，也不能把落盘配置改成和运行配置不一致的策略开关
                for sid in STRATEGIES:
                    cfg["strategies"][sid]["enabled"] = self.config["strategies"][sid]["enabled"]
            else:
                self.config = cfg
            save_config(cfg)
        return {"success": True, "message": "配置已保存"}

    def resume(self):
        """人工确认后，解除断连造成的自动暂停。"""
        with self._lock:
            if not self.running:
                return {"success": False, "message": "跟单未运行"}
            if not self.paused_reason:
                return {"success": True, "message": "当前没有暂停"}
            self.paused_reason = ""
            # 恢复时重置基线：暂停期间的成交不补跟
            self.baseline_ts = time.time()
        self.log("已手动恢复跟单（暂停期间的成交不补跟）", "warn")
        return {"success": True, "message": "已恢复"}

    def _pause(self, reason, event=None):
        with self._lock:
            if self.paused_reason:
                return
            self.paused_reason = reason
        self.log(f"跟单已自动暂停：{reason}", "error")
        # 暂停期间对方的平仓信号会被丢弃（见 _handle），「对方平仓就撤」这条路失效，挂着的开仓单只剩收盘才撤，
        # 而掉线正是最容易错位的时候：先把还没成交的开仓单撤掉，已成交的部分留给人工核对。
        # 撤单走交易账号；若掉线的正是交易账号，my_cancel 会失败并只记日志，不影响暂停与提醒
        try:
            self._cancel_all_pending_opens("跟单已暂停")
        except Exception as e:  # noqa: BLE001  撤单出问题不能挡住暂停提醒
            print(f"[Copy] 暂停时撤单异常：{type(e).__name__}: {e}")
        # 掉线 = 可能漏掉对方的成交，仓位随时会错位，必须立刻让人知道。
        # 暂停期间对方的操作不会被补跟，所以短信里明确写「需人工处理」
        _alert(event or notifier.EV_PAUSED, f"跟单已暂停:{reason},请人工核对持仓", key=event or notifier.EV_PAUSED)

    # ------------------------------------------------------------------ 信号入口
    def on_source_trade(self, session, trade):
        """监控会话的成交回报（vnpy 事件线程，只做轻量入队）。"""
        recv = time.time()
        with self._lock:
            if not self.running:
                return
            tid = getattr(trade, "vt_tradeid", None) or f"{trade.vt_orderid}:{trade.tradeid}"
            if tid in self.seen:
                return
            self.seen.add(tid)
            # 防止集合无限增长（一次运行里几万笔成交不现实，这里只是兜底）
            if len(self.seen) > 50000:
                self.seen = set(list(self.seen)[-20000:])
            # 基线过滤：CTP 登录 / 重连时会把当日历史成交回放一遍，不能跟
            if recv < self.baseline_ts:
                return
            dt = getattr(trade, "datetime", None)
            trade_ts = dt.timestamp() if dt else None
        self._q.put({
            "tid": tid,
            "vt_symbol": trade.vt_symbol,
            "symbol": trade.symbol,
            "offset": trade.offset.value if trade.offset else "",
            "direction": trade.direction.value if trade.direction else "",
            "price": trade.price,
            "volume": trade.volume,
            "recv": recv,
            "trade_ts": trade_ts,
        })

    # ------------------------------------------------------------------ 工作线程
    def _run(self, stop_evt):
        while not stop_evt.is_set():
            try:
                sig = self._q.get(timeout=0.5)
            except queue.Empty:
                continue
            try:
                if not self.running:
                    continue
                try:
                    self._handle(sig)
                except Exception as e:  # noqa: BLE001  一个信号出错不能让整个跟单线程退出
                    import traceback
                    self.log(f"处理信号异常：{type(e).__name__}: {e}", "error")
                    print(traceback.format_exc())
                    # 这个信号没处理成：对方做了操作而我方可能没跟上，仓位可能错位
                    _alert(notifier.EV_ERROR, f"跟单处理信号异常:{type(e).__name__},请核对持仓")
            finally:
                self._q.task_done()     # 标记「这个信号已处理完」：测试用 _q.join() 等真正处理完，而不是猜一个时间

    def _skip(self, sig, action, message, status=ST_SKIPPED, volume=0, price=None, level="warn", tag=""):
        """tag：记录说明的策略前缀（跟单传 REVERSE_TAG / FORWARD_TAG）；不传表示不属于任何一个策略（如无法识别的开平标志）。"""
        rec = self._new_record(
            symbol=sig["symbol"], src_action=f"{sig['offset']}{sig['direction']}",
            src_volume=sig["volume"], src_price=sig["price"], action=action or "",
            volume=volume, price=price, status=status, message=f"{tag} {message}" if tag else message)
        self.log(f"{sig['symbol']} {sig['offset']}{sig['direction']} {sig['volume']:g}手：{message}", level)
        return rec

    def _handle(self, sig):
        """信号分发：同一笔对方成交，交给每个已开启的策略各自处理（互不影响，一个策略出错不拖累另一个）。

        以后新增策略：在这里加一个分支，调用该策略的处理函数。"""
        with self._lock:
            strategies = {sid: dict(s) for sid, s in self.config["strategies"].items()}
            paused = self.paused_reason

        src_action = classify(sig["offset"], sig["direction"])
        if not src_action:
            self._skip(sig, None, f"无法识别的开平标志「{sig['offset']}」")
            return

        if paused:
            fm = strategies[STRATEGY_REVERSE].get("follow_mode", FOLLOW_REVERSE)
            self._skip(sig, FOLLOW_ACTION[fm][src_action], f"跟单已暂停（{paused}），信号丢弃")
            return

        # 每个策略只拿到自己的那份配置
        if strategies[STRATEGY_REVERSE]["enabled"]:
            self._handle_reverse(sig, src_action, strategies[STRATEGY_REVERSE])

    def _handle_reverse(self, sig, src_action, cfg):
        """跟单策略：按 cfg["follow_mode"] 与对方做相反（反向）或相同（正向）的操作。
        cfg 是跟单策略【自己的】那份配置。（函数名沿用旧名。）"""
        follow_mode = cfg.get("follow_mode", FOLLOW_REVERSE)
        tag = _FOLLOW_TAGS[follow_mode]
        action = FOLLOW_ACTION[follow_mode][src_action]   # 反向：与对方相反；正向：与对方相同
        is_open = action.startswith("open")      # 开平属性不变：对方开仓 -> 我开仓

        # ---- 对方平仓：先撤掉我方为这个仓位挂着、还没成交的开仓单 ----
        # 反向：对方平多 -> 我之前挂的是 open_short；对方平空 -> open_long。
        # 正向：对方平多 -> 我之前挂的是 open_long；对方平空 -> open_short。
        # 放在白名单 / 合约等检查之前：撤单只会减少风险，不该被这些过滤条件挡住
        if not is_open:
            src_open = "open_long" if src_action == "close_long" else "open_short"   # 对方当初的开仓动作
            open_action = FOLLOW_ACTION[follow_mode][src_open]
            cancelled_recs = self._cancel_pending_opens(sig, open_action)
            if cancelled_recs:
                self._wait_orders_done(cancelled_recs)   # 撤单异步，等结果出来再算持仓，避免按旧持仓平仓

        # ---- 信号有效期（只对开仓）：从对方成交算起，信号到达时已超过 SIGNAL_MAX_AGE 秒就不跟，留痕 ----
        # 防掉线重连后回放的旧成交 / 严重网络延迟时用过期价格开仓。
        # 平仓信号不管多久才到都立即按市价平，不受限制
        ref_ts = sig["trade_ts"] or sig["recv"]       # 对方成交时刻（没有成交时间就用收到回报的时刻）
        if is_open:
            delay = time.time() - ref_ts
            if delay > SIGNAL_MAX_AGE:
                self._skip(sig, action, f"信号延迟 {delay:.1f}s 超过有效期 {SIGNAL_MAX_AGE:g}s，已丢弃",
                           tag=tag)
                return

        # ---- 白名单 ----
        if cfg["symbol_whitelist"] and _product_of(sig["symbol"]) not in cfg["symbol_whitelist"]:
            self._skip(sig, action, "不在品种白名单内", tag=tag)
            return

        # ---- 合约 ----
        contract = ctp_service.my_contract(sig["vt_symbol"])
        if not contract:
            self._skip(sig, action, "当前交易账号查不到该合约（未就绪或不可交易）", tag=tag)
            return

        # ---- 手数 ----
        vt = sig["vt_symbol"]
        key = (vt, action)
        with self._lock:
            rem = self.remainders[key]
        vol, new_rem, note = compute_volume(cfg, sig["volume"], rem)
        with self._lock:
            self.remainders[key] = new_rem

        if not is_open:
            # 平仓：只平我实际持有的，绝不多平（多平会变成开反向仓）
            side = "多" if action == "close_long" else "空"
            avail = ctp_service.my_available_close(vt, side)
            held = ctp_service.my_position_volume(vt, side)
            if held <= 0:
                self._skip(sig, action, f"我方没有该合约的{side}单可平（{note}）", tag=tag)
                return
            if vol > avail:
                note += f"；可平仅 {avail} 手，已下调"
                vol = avail
            if vol <= 0:
                self._skip(sig, action, f"可平手数为 0（持仓 {held} 手，可能已被挂单冻结）", tag=tag)
                return

        if vol <= 0:
            self._skip(sig, action, f"计算手数为 0，已跳过（{note}）；余量已累积到下次", tag=tag)
            return

        # 合约的最小 / 最大手数
        if contract.max_volume and vol > contract.max_volume:
            vol = int(contract.max_volume)
        if vol < max(1, int(contract.min_volume or 1)):
            self._skip(sig, action, f"低于合约最小手数（{note}）", tag=tag)
            return

        # ---- 价格：开仓 = 市价，或对方成交价 ± N 跳（限价）；平仓固定市价 ----
        if is_open and cfg.get("order_type") == ORDER_MARKET:
            price, perr = ctp_service.follow_price(vt, action, "market")
            if price is not None:
                note += f"；市价下单 → {price:g}"
        elif is_open:
            price, perr = follow_open_price(action, sig["price"], contract.pricetick,
                                            cfg["price_offset_ticks"])
            if price is not None:
                note += f"；对方成交 {sig['price']:g}，{'上' if action == 'open_short' else '下'}方 {cfg['price_offset_ticks']} 跳 → {price:g}"
        else:
            price, perr = ctp_service.follow_price(vt, action, CLOSE_PRICE_MODE)
        if price is None:
            self._skip(sig, action, f"取不到下单价格：{perr}", volume=vol, tag=tag)
            return

        # ---- 真实下单（只走主会话）----
        res = ctp_service.send_limit_order(vt, action, price, vol)
        with self._lock:
            self.follow_count += 1
        ids = res.get("vt_orderids") or []
        if not res.get("success"):
            self._new_record(symbol=sig["symbol"], src_action=f"{sig['offset']}{sig['direction']}",
                             src_volume=sig["volume"], src_price=sig["price"], action=action,
                             volume=vol, price=price, status=ST_REJECTED if ids else ST_FAILED,
                             message=f"{tag} {res.get('message', '下单失败')}", vt_orderids=ids)
            self.log(f"{sig['symbol']} {_ACTION_TEXT[action]} {vol} 手 @ {price:g} 失败：{res.get('message')}", "error")
            return

        rec = self._new_record(symbol=sig["symbol"], src_action=f"{sig['offset']}{sig['direction']}",
                               src_volume=sig["volume"], src_price=sig["price"], action=action,
                               volume=vol, price=price, status=ST_SUBMITTED,
                               message=f"{tag} {res.get('message', '')}（{note}）", vt_orderids=ids)
        self.log(f"{sig['symbol']} {_ACTION_TEXT[action]} {vol} 手 @ {price:g} 已委托", "info")
        # 开仓：限价单一直挂着，不按时间撤；只在两种情况撤——对方平仓（_cancel_pending_opens）、
        # 该品种当前交易时段收盘（_track 里按 session_close_at 撤）。
        # 平仓是市价，不撤单，追踪线程只负责把最终成交结果写回记录
        late_cancel = False
        if is_open:
            with self._lock:
                self.pending_opens[(vt, action)].append(rec)
                # 下单（send_limit_order）到登记之间有空档：期间若跟单被停止 / 暂停，stop() / _pause() 收集挂单时
                # 还看不到这一笔，它就会在「已停止」之后继续挂着。登记完在同一把锁内再看一次状态，
                # 已停止 / 已暂停就当场撤掉（锁内只做判断，撤单在锁外）
                if not self.running or self.paused_reason:
                    rec["cancel_by_stop"] = True
                    late_cancel = True
        if late_cancel:
            for oid in ids:
                try:
                    ctp_service.my_cancel(oid)
                except Exception as e:  # noqa: BLE001
                    print(f"[Copy] 下单后发现跟单已停止 / 暂停，撤单失败 {oid}: {type(e).__name__}: {e}")
            self.log(f"{sig['symbol']} 下单时跟单已停止 / 暂停，已撤销刚发出的开仓委托（记录 #{rec['id']}）", "warn")
        threading.Thread(target=self._track, args=(rec, ids, is_open, sig["symbol"]), daemon=True).start()

    # ------------------------------------------------------------------ 对方平仓 -> 撤我方未成交的开仓单
    def _cancel_pending_opens(self, sig, open_action):
        """对方平仓了：此前为同一仓位发出、还没成交完的开仓委托，撤掉未成交的部分，不再跟。

        open_action 是我方那笔开仓单的 action（对方平多 -> 我挂的是 open_short；对方平空 -> open_long）。
        已经成交的部分保留，由后面的平仓流程按我方实际持仓平掉。
        返回确实发出了撤单请求的记录列表。"""
        key = (sig["vt_symbol"], open_action)
        with self._lock:
            recs = [r for r in self.pending_opens.get(key, []) if not r.get("cancel_by_close")]
            for r in recs:
                r["cancel_by_close"] = True       # 让 _track 结束时写入正确的状态说明
        for r in recs:
            self._save_record(r)                  # 标记也落库：撤单过程中软件被关掉，重启后记录里仍能看出原因
        sent_recs = []
        for r in recs:
            sent = False
            for oid in r["vt_orderids"]:
                sent = ctp_service.my_cancel(oid) or sent
            if sent:
                sent_recs.append(r)
                self.log(f"{sig['symbol']} 对方已平仓，撤销尚未成交的{_ACTION_TEXT[open_action]}委托（记录 #{r['id']}）", "warn")
        return sent_recs

    def _wait_orders_done(self, recs, timeout=3.0):
        """撤单是异步的：等这些记录的委托都不再活跃（或超时），再去算我方持仓 / 可平手数。"""
        end = time.time() + timeout
        while time.time() < end:
            orders = [ctp_service.my_order(i) for r in recs for i in r["vt_orderids"]]
            if all(o is None or not o["active"] for o in orders):
                return
            time.sleep(0.1)

    # ------------------------------------------------------------------ 委托追踪
    @staticmethod
    def _close_deadline(symbol):
        """这笔开仓单最晚撤单的时刻（epoch 秒）：下单此刻所在连续交易时段的收盘时间，按品种区分
        （螺纹 23:00 / 有色次日 01:00 / 贵金属原油次日 02:30 / 无夜盘品种只有日盘 / 股指 15:00 / 国债 15:15）。

        此刻不在任何时段内（时段表缺失、或下单时恰在休市）时返回 None，由调用方兜底。"""
        from datetime import datetime
        try:
            end = trading_sessions.session_close_at(symbol, datetime.now())
        except Exception as e:  # noqa: BLE001  时段表出问题不能挡住下单后的追踪
            print(f"[Copy] 取交易时段收盘时间失败：{type(e).__name__}: {e}")
            return None
        return end.timestamp() if end else None

    def _track(self, rec, ids, is_open, symbol):
        """等委托结束。

        平仓单（市价）：应当立刻成交，最多追踪 _CLOSE_TRACK_SECONDS 秒，之后按当前状态写回记录，不撤单。
        开仓单（限价）：一直挂着，只有两种情况撤——
          1. 对方平仓：由 _cancel_pending_opens 在别的线程里发撤单，这里只负责等它结束；
          2. 到该品种当前交易时段收盘：这里撤单（收盘前最后一刻必须全部撤掉，不能把委托留到下个时段）。
        """
        cancelled = False
        cancel_tries = 0              # 收盘撤单已发出的次数
        next_cancel_at = 0.0          # 下一次（重）发撤单的时刻
        close_at = self._close_deadline(symbol) if is_open else None
        if is_open and close_at is None:
            # 下单时算不出收盘时间（休市 / 时段表异常）：不能放任单子无限期挂着，兜底给一个较短的期限
            close_at = time.time() + _FALLBACK_OPEN_HOLD_SECONDS
            self.log(f"{symbol} 取不到所在交易时段的收盘时间，开仓单最多保留 {_FALLBACK_OPEN_HOLD_SECONDS // 60:g} 分钟", "warn")
        give_up_at = None if is_open else time.time() + _CLOSE_TRACK_SECONDS
        while True:
            orders = [ctp_service.my_order(i) for i in ids]
            orders = [o for o in orders if o]
            if orders and all(not o["active"] for o in orders):
                break
            now = time.time()
            if close_at and now >= close_at and cancel_tries < _CLOSE_CANCEL_TRIES and now >= next_cancel_at:
                # 收盘撤单：发出后委托还活跃（撤单请求丢了 / 柜台繁忙）就隔几秒再发，最多 _CLOSE_CANCEL_TRIES 次
                for i in ids:
                    try:
                        ctp_service.my_cancel(i)
                    except Exception as e:  # noqa: BLE001  一次撤单异常不能让追踪线程退出
                        print(f"[Copy] 收盘撤单失败 {i}: {type(e).__name__}: {e}")
                cancel_tries += 1
                next_cancel_at = now + _CLOSE_CANCEL_RETRY_SECONDS
                if not cancelled:
                    self.log(f"{rec['symbol']} 已到本交易时段收盘时间 {time.strftime('%H:%M', time.localtime(close_at))}，"
                             f"开仓单仍未全部成交，已撤单", "warn")
                else:
                    self.log(f"{rec['symbol']} 收盘撤单后委托仍未结束，第 {cancel_tries} 次重发撤单", "warn")
                cancelled = True
            if give_up_at and now >= give_up_at:
                break
            if cancel_tries >= _CLOSE_CANCEL_TRIES and now >= next_cancel_at:
                break   # 撤单已重发到上限、又等了一轮仍没结束：不再死等，下面按真实状态记录并告警
            time.sleep(0.3)

        orders = [ctp_service.my_order(i) for i in ids]
        orders = [o for o in orders if o]
        traded = sum(o["traded"] for o in orders)
        still_active = any(o["active"] for o in orders)
        if cancelled and still_active:
            # 重试后委托仍挂在柜台：如实记录，不能写成「已撤单」，并提醒人工处理——
            # 否则这张单子会跨过收盘留到下个时段，开盘后可能成交成无人管理的仓位
            self.log(f"{rec['symbol']} 收盘撤单重试 {cancel_tries} 次后委托仍未结束，请立即手动撤单", "error")
            _alert(notifier.EV_ERROR, f"{rec['symbol']}收盘撤单失败,委托仍挂着,请立即手动撤单",
                   key=f"cancel_fail_{rec['id']}")
        with self._lock:
            # 委托已结束，不再是“待撤”的开仓单
            for lst in self.pending_opens.values():
                if rec in lst:
                    lst.remove(rec)
            by_close = rec.get("cancel_by_close", False)
            by_stop = rec.get("cancel_by_stop", False)
            rec["traded"] = traded
            if traded >= rec["volume"]:
                rec["status"] = ST_FILLED
            elif traded > 0:
                rec["status"] = ST_PARTIAL if not (cancelled or by_close or by_stop) else ST_CANCELLED
                if by_close:
                    rec["message"] += f"；对方已平仓，成交 {traded:g}/{rec['volume']} 手后撤销剩余"
                elif by_stop:
                    rec["message"] += f"；跟单已停止 / 暂停，成交 {traded:g}/{rec['volume']} 手后撤销剩余"
                elif cancelled:
                    rec["message"] += f"；成交 {traded:g}/{rec['volume']} 手后收盘撤单"
            elif any(o["status"] == "已拒绝" for o in orders):
                rec["status"] = ST_REJECTED
            elif cancelled and still_active:
                # 收盘撤单重试后委托仍挂在柜台：不能写成「已撤单」，保持「已委托」并写明，等人工处理
                rec["status"] = ST_SUBMITTED
                rec["message"] += "；收盘撤单未成功，委托仍挂着，请手动撤单"
            else:
                rec["status"] = ST_CANCELLED
                if by_close:
                    rec["message"] += "；对方已平仓，撤单且不再跟单"
                elif by_stop:
                    rec["message"] += "；跟单已停止 / 暂停，已撤单"
                elif cancelled:
                    rec["message"] += "；到收盘时间仍未成交，已撤单"
        # 平仓盈亏：只有平仓单、且有成交才有；开仓单 / 算不出来保持 None（界面显示 -）
        if rec["action"].startswith("close") and traded > 0:
            # 委托状态（已全成）和成交回报是两条独立的推送，成交回报可能晚到一点：算不出时短暂重试，最多等 2 秒。
            # 重试后仍是 None 就是真的算不出（如平的是昨仓、没有今日开仓价），显示 -
            pnl = None
            end = time.time() + _PNL_RETRY_SECONDS
            while True:
                try:
                    pnl = ctp_service.my_close_pnl(ids)
                except Exception as e:  # noqa: BLE001  算不出盈亏不能影响记录收尾
                    self.log(f"平仓盈亏估算失败：{type(e).__name__}: {e}", "warn")
                    break
                if pnl is not None or time.time() >= end:
                    break
                time.sleep(0.2)
            with self._lock:
                rec["close_pnl"] = pnl
        self._save_record(rec)      # 最终状态写回数据库（已委托 -> 已成交 / 已撤单 / 已拒绝…）

    # ------------------------------------------------------------------ 看门狗
    def _watchdog(self, stop_evt):
        """监控账号 / 交易账号断连时自动暂停；两边都恢复也【不】自动继续（避免漏单后悄悄接着跟，导致仓位错位）。"""
        while not stop_evt.wait(2.0):
            if not self.running:
                return
            if not ctp_service.monitor_connected():
                self._pause("被监控账号连接已断开", notifier.EV_MONITOR_DOWN)
            elif not ctp_service.is_connected():
                self._pause("当前交易账号连接已断开", notifier.EV_TRADE_DOWN)

    # ------------------------------------------------------------------ 状态
    @staticmethod
    def _safe_call(func):
        """取权益这类会进入 CTP 会话的调用：会话正在退出 / 重登时可能抛异常，状态接口不能因此 500。"""
        try:
            return func()
        except Exception:  # noqa: BLE001
            return None

    def status(self):
        # 启动前置条件（权益 / 合约 / 当日历史成交是否加载完），前端据此禁用启动按钮并提示原因
        start_ready, start_block = self._start_precheck()
        # 按钮是否置灰只看数据加载；未平仓持仓不置灰、不提示，点击启动时由 start() 拒绝
        data_ready, data_block = self._data_precheck()
        # 今日统计（交易日起点起）：直接从数据库聚合，不受界面 500 条内存列表限制；
        # 查库放在引擎锁外，慢查询不能阻塞跟单线程。只统计当前交易账号的记录
        day_start = trading_day_start()
        acc = self._account()
        today = record_store.stats_since(day_start, acc[0], acc[1])
        today["day_start"] = day_start
        with self._lock:
            cfg = {"strategies": {sid: dict(s) for sid, s in self.config["strategies"].items()}}
            return {
                "today": today,
                "start_ready": start_ready,
                "start_block_reason": start_block,
                "data_ready": data_ready,
                "data_block_reason": data_block,
                "running": self.running,
                "paused_reason": self.paused_reason,
                "started_at": self.started_at,
                "follow_count": self.follow_count,
                "config": cfg,
                "strategies": [{"id": k, "label": v["label"], "enabled": bool(cfg["strategies"][k]["enabled"])}
                               for k, v in STRATEGIES.items()],
                "monitor_connected": ctp_service.monitor_connected(),
                "trade_connected": ctp_service.is_connected(),
                "my_balance": self._safe_call(ctp_service.my_balance),
                "src_balance": self._safe_call(ctp_service.monitor_balance),
            }

    def get_records(self):
        self._ensure_account(self._account())      # 换号登录后，界面下一次轮询就看到新账号的记录
        with self._lock:
            return [dict(r) for r in self.records]

    def drop_records_before(self, day):
        """手动清理历史记录后，同步把内存里 day（YYYY-MM-DD）之前的记录也去掉（日期字符串可直接比较大小）。
        还没结束追踪的委托都是今天的，不会被误删。"""
        with self._lock:
            keep = [r for r in self.records if r.get("day", "") >= day]
            self.records.clear()
            self.records.extend(keep)

    def get_logs(self):
        self._ensure_account(self._account())
        with self._lock:
            return list(self.logs)


NIGHT_OPEN_HOUR = 20   # 夜盘 21:00 开盘（含集合竞价）；20:00 之后属于下一个交易日


def _is_trading_day(d, days):
    """days：交易日历（'YYYY-MM-DD' 集合，已剔除周末 / 节假日）；日历不可用（None）时只剔除周末。"""
    if days is None:
        return d.weekday() < 5
    return d.strftime("%Y-%m-%d") in days


def trading_day_start(now=None):
    """当前【交易日】的起点（时间戳）：昨晚夜盘 + 今天日盘，从上一个交易日 20:00 算起。

    期货的交易日不是自然日：夜盘（21:00 起）算下一个交易日。所以
      * 此刻 >= 20:00 且今天是交易日：今天的夜盘已经属于「下一个交易日」，起点 = 今天 20:00；
      * 否则：起点 = 上一个交易日（周一是上周五、节后是节前最后一个交易日）的 20:00。
    用交易日历判断周末 / 法定节假日；日历取不到时退化为只认周末（节假日会算偏，但不会报错）。"""
    from datetime import datetime, timedelta
    now = now or datetime.now()
    try:
        from backend.services import calendar_service
        cal = calendar_service.cached()
        days = set(cal["days"]) if cal else None
    except Exception:  # noqa: BLE001  日历读不到不能影响页面
        days = None
    today = now.replace(hour=0, minute=0, second=0, microsecond=0)
    if now.hour >= NIGHT_OPEN_HOUR and _is_trading_day(today, days):
        start_day = today
    else:
        start_day = today - timedelta(days=1)
        for _ in range(15):     # 最长的假期也不会超过 15 天，防止日历异常时死循环
            if _is_trading_day(start_day, days):
                break
            start_day -= timedelta(days=1)
    return start_day.replace(hour=NIGHT_OPEN_HOUR).timestamp()


_ACTION_TEXT = {
    "open_long": "买多开仓", "open_short": "卖空开仓",
    "close_long": "卖出平多", "close_short": "买入平空",
}

# 这些停止原因是用户自己的操作，不发短信（其余如「测试结束」以外的程序内部停止原因都会通知）
_QUIET_STOP_REASONS = ("用户停止", "断开被监控账号", "退出登录")

engine = CopyEngine()
