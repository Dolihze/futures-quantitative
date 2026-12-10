#!/usr/bin/env python3
"""
CTP 实盘 / 仿真登录服务（基于 vnpy + vnpy_ctp）

职责：
  1. 读取各期货公司的 CTP 接入参数（data/ctp_brokers.json，可被 ctp_brokers.local.json 覆盖/追加）
  2. 用用户输入的账号、密码连接 CTP 交易 / 行情前置，完成「终端认证 + 登录」
  3. 登录成功后保持会话，对外提供资金、持仓快照
  4. 退出登录 / 重新登录时释放旧会话

约束：
  * 同一时间只保留一个 CTP 会话（单用户桌面应用）。重新登录会先关闭旧会话。
  * 密码只在连接时传给 CTP 接口，不写日志、不落盘、不保存在本模块里。
  * vnpy 在函数内延迟导入，未安装 vnpy 时后端其它功能不受影响。
"""
import atexit
import json
import os
import threading
import time

# 登录等待时间（秒）
LOGIN_TIMEOUT = 20
# 登录成功后等待首次资金回报的时间（秒），超时不算登录失败
FIRST_ACCOUNT_WAIT = 6

GATEWAY_NAME = "CTP"

_broker_configs = {}      # broker value -> CTP 参数
_lock = threading.Lock()  # 保护 _session 的创建 / 销毁
_session = None           # 当前 CTP 会话


def _safe_print(text):
    """print 在控制台编码不是 UTF-8（如被管道重定向成 GBK）时，遇到无法编码的字符会抛
    UnicodeEncodeError。日志回调运行在 vnpy 事件线程里，异常会让该线程退出，之后所有事件
    （登录结果、合约就绪、委托推送）都不再处理——打印失败绝不能影响业务。"""
    try:
        print(text)
    except Exception:  # noqa: BLE001
        try:
            print(text.encode("ascii", "backslashreplace").decode("ascii"))
        except Exception:  # noqa: BLE001
            pass


# ----------------------------------------------------------------------------
# 合约查询方案（见 _build_gateway_class）
# ----------------------------------------------------------------------------

# 没有期权膨胀的交易所：直接按交易所查询（实测各 1~3 秒）
_FULL_QUERY_EXCHANGES = ("CFFEX", "CZCE", "INE")
# 期权很多的交易所：按品种查询（实测每个品种 <1 秒）
_PRODUCT_QUERY_EXCHANGES = ("SHFE", "DCE", "GFEX")
# 内置品种清单（SimNow 实测）；新上市品种在某次登录被发现后会写入本地缓存，下次自动带上
_DEFAULT_PRODUCTS = {
    "SHFE": ("ad", "ag", "al", "ao", "au", "br", "bu", "cu", "fu", "hc", "ni", "op", "pb", "rb",
             "ru", "sn", "sp", "ss", "wr", "zn"),
    "DCE": ("a", "b", "bb", "bz", "c", "cs", "eb", "eg", "fb", "i", "j", "jd", "jm", "l", "lg",
            "lh", "m", "p", "pg", "pp", "rr", "v", "y"),
    "GFEX": ("lc", "pd", "ps", "pt", "si"),
}
# 额外要查询的品种（新品种上市但内置清单还没收录时，可在 data/ctp_brokers.local.json 的
# "_extra_products" 里补充：{"SHFE": ["xx"], "DCE": ["yy"]}；load_configs 会读入这里）
_EXTRA_PRODUCTS = {}
# 被流控（返回非 0）后的重试间隔（秒）。实测柜台约每秒接受 4 条查询
_QUERY_RETRY_INTERVAL = 0.1
# 单条合约查询因流控（返回非 0）反复重试的最长时间（秒）
_QUERY_SEND_TIMEOUT = 30
# 合约查询发出后等待全部应答的最长时间（秒）；超时就按已收到的合约放行，不能一直卡在「合约加载中」
_QUERY_FINISH_TIMEOUT = 45
# 登录后补查当日委托 / 成交：单次最多尝试次数、每次等应答的最长秒数、两次尝试的间隔秒数
# （实测柜台刚登录时对查询返回 -2 流控或不应答，要隔几秒重试）
_HISTORY_QUERY_TRIES = 20
_HISTORY_QUERY_WAIT = 6
_HISTORY_QUERY_INTERVAL = 1.5
# 按需补查单个合约（回报 / 持仓里出现了合约表里没有的合约，通常是整体合约查询被流控丢了）：
# 每次发出后等应答的最长秒数、最多尝试次数、两次尝试的间隔秒数
_CONTRACT_QUERY_WAIT = 5
_CONTRACT_QUERY_TRIES = 12
_CONTRACT_QUERY_INTERVAL = 1.0
# 整体合约查询兜底放行后，对仍未应答的查询后台重发：最多重发几轮、每轮间隔秒数
_QUERY_REDO_ROUNDS = 3
_QUERY_REDO_INTERVAL = 20
# 资金查询被柜台拒收（返回码非 0）时，同一个返回码最多每隔多少秒记一次日志（排查用，避免刷屏）
_ACCOUNT_REJECT_LOG_INTERVAL = 10


def _product_cache_path():
    base = os.environ.get("LOCALAPPDATA") or os.path.join(os.path.expanduser("~"), ".local", "share")
    return os.path.join(base, "futures-quantitative", "ctp_products.json")


def _load_product_cache():
    """上次登录发现的期货品种：{exchange: [product_id, ...]}。读取失败返回空字典。"""
    try:
        with open(_product_cache_path(), "r", encoding="utf-8") as f:
            data = json.load(f)
        return {ex: [str(p) for p in pids] for ex, pids in data.items()
                if isinstance(pids, list)}
    except Exception:  # noqa: BLE001
        return {}


def _save_product_cache(found):
    """found: {exchange: set(product_id)}。只补充不删除，且只保存按品种查询的那几个交易所。"""
    try:
        merged = _load_product_cache()
        for ex in _PRODUCT_QUERY_EXCHANGES:
            merged[ex] = sorted(set(merged.get(ex, ())) | set(found.get(ex, ())))
        path = _product_cache_path()
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w", encoding="utf-8") as f:
            json.dump(merged, f, ensure_ascii=False)
    except Exception as e:  # noqa: BLE001
        _safe_print(f"[CTP] 保存品种缓存失败：{e}")


# ----------------------------------------------------------------------------
# 配置
# ----------------------------------------------------------------------------

REQUIRED_FIELDS = ("broker_id", "td_address", "md_address")


def load_configs(paths):
    """加载 CTP 接入参数。paths 中靠后的文件会覆盖 / 追加前面的同名配置。

    文件格式：{ "<broker value>": { "name", "broker_id", "td_address", "md_address",
                                     "app_id", "auth_code", "environment" } }
    以 "_" 开头的键（如 "_说明"）会被忽略。
    """
    configs = {}
    for path in paths:
        if not path or not os.path.exists(path):
            continue
        try:
            with open(path, "r", encoding="utf-8") as f:
                data = json.load(f)
        except Exception as e:  # noqa: BLE001
            print(f"[CTP] 读取配置失败 {path}: {e}")
            continue
        for key, cfg in data.items():
            if key == "_extra_products" and isinstance(cfg, dict):
                _EXTRA_PRODUCTS.update({str(ex): [str(p) for p in pids]
                                        for ex, pids in cfg.items() if isinstance(pids, list)})
                continue
            if key.startswith("_") or not isinstance(cfg, dict):
                continue
            configs[key] = cfg
        print(f"[CTP] 已加载配置 {path}")
    _broker_configs.clear()
    _broker_configs.update(configs)
    print(f"[CTP] 已配置的期货公司: {sorted(_broker_configs) or '无'}")


def get_config(broker):
    """返回某个期货公司的 CTP 参数，未配置或参数不完整返回 None。"""
    cfg = _broker_configs.get(broker)
    if not cfg:
        return None
    if any(not str(cfg.get(k, "")).strip() for k in REQUIRED_FIELDS):
        return None
    return cfg


# ----------------------------------------------------------------------------
# 会话
# ----------------------------------------------------------------------------

class _Session:
    def __init__(self, broker, username, engine):
        self.broker = broker
        self.username = username
        self.engine = engine
        self.done = threading.Event()   # 交易端登录出结果（成功或失败）
        self.td_connected = False       # 已连上交易前置
        self.td_logged_in = False
        self.error = ""                 # 交易端失败原因
        self.logs = []                  # 最近日志（仅用于排障，不含密码）
        self.contracts_ready = False    # 合约信息已查询完成（登录后异步查询，下单 / 订阅前必须就绪）
        self.history_ready = False      # 当日历史委托 / 成交已回放完毕（回放完成前开始跟单，历史成交会被当成新信号）
        self.subscribed = set()         # 已订阅行情的 vt_symbol
        self.order_errors = {}          # vt_orderid -> 柜台拒单 / 撤单失败原因
        self.last_error = ("", 0.0)     # (最近一条委托 / 撤单错误日志, 时间戳)
        self.reverse_tasks = {}         # task_id -> 反手任务（先平仓，平仓全部成交后再反向开仓）
        self.reverse_lock = threading.Lock()   # 事件线程与 HTTP 线程都会改任务状态
        self.closed = False             # 已开始关闭：之后不能再调用任何会进入 C++ 接口的方法（订阅 / 查询）
        self.connected_at = 0.0         # 登录成功的时间戳（监控页的「连接时长」）
        self.collect_warning = ""       # 终端信息采集环境警告（wmic 缺失等），空串表示正常

    def on_log(self, event):
        msg = str(getattr(event.data, "msg", "") or "")
        self.logs.append(msg)
        del self.logs[:-30]
        _safe_print(f"[CTP] {msg}")

        if "交易服务器连接成功" in msg:
            self.td_connected = True
        elif "交易服务器登录成功" in msg:
            self.td_logged_in = True
            self.done.set()
        elif "交易服务器登录失败" in msg or "交易服务器授权验证失败" in msg:
            self.error = msg
            self.done.set()
        elif "合约信息查询成功" in msg:
            self.contracts_ready = True
            self.history_ready = False      # 重连后会重新查询并回放历史，回放完成前不算就绪
        elif "当日委托 / 成交加载完成" in msg:
            self.history_ready = True
        elif msg.startswith(("交易委托失败", "交易撤单失败", "委托请求发送失败", "请选择开平方向")) \
                or ("委托 " in msg and "状态更新" in msg):
            # 柜台拒单：详细原因只通过日志返回，记下来，下单接口 / 委托列表可以回显给用户
            self.last_error = (msg, time.time())


_FuturesOnlyGateway = None

# 内置两套 vnpy_ctp（同名包、同名 DLL，一个进程里只能加载其中一套，所以靠「启动时选定 + 重启切换」）：
#   backend/vendor/prod/vnpy_ctp  CTP API 6.7.13 P1 生产版：SimNow、期货公司生产 / 仿真前置用它（默认）
#   backend/vendor/eval/vnpy_ctp  CTP API 6.7.10 CP 看穿式监管评测版：只能连评测前置（穿透测试）
# 为什么分两套：采集库的密钥编译在 DLL 里，评测版用评测密钥，连生产前置会握手解密失败
# （日志：CTP:API Front shake hand err: decode err，随后交易前置反复断开 4097）；反过来生产版连不了评测前置。
# 评测版的结构体 / 接口和 vnpy 官方 vnpy_ctp 对不上，是按评测版头文件自己重新编译的绑定（见 backend/vendor/README.md）。
# 6.7.10 CP 的穿透式采集库只会调 wmic 命令取 CPU / BIOS / 硬盘序列号，
# Windows 11 24H2 起 wmic 被移除，所以评测模式登录前由 wmic_shim 注入兼容垫片（见 wmic_shim.py）；
# 6.7.13 P1 起采集库改用 COM(WMI)，不依赖 wmic。
_VENDOR_DIR = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "vendor")
CTP_MODE_PROD = "prod"
CTP_MODE_EVAL = "eval"
CTP_MODES = (CTP_MODE_PROD, CTP_MODE_EVAL)
CTP_MODE_ENV = "CTP_API_MODE"          # 环境变量，优先于文件
CTP_MODE_FILENAME = "ctp_api_mode.txt"  # 放在应用数据目录，内容 prod 或 eval
_MODE_LABELS = {CTP_MODE_PROD: "生产版（CTP API 6.7.13 P1）", CTP_MODE_EVAL: "评测版（CTP API 6.7.10 CP）"}
_ctp_mode = ""         # 本进程实际加载的模式；"" 表示还没加载 vnpy_ctp（此时 get_api_mode() 现读配置）
_wmic_shim_state = ""  # wmic 垫片状态："system" / "shim" / "missing" / "skip" / ""（尚未处理）


def _mode_file_path():
    base = os.environ.get("LOCALAPPDATA") or os.path.join(os.path.expanduser("~"), ".local", "share")
    return os.path.join(base, "futures-quantitative", CTP_MODE_FILENAME)


def configured_api_mode():
    """配置里指定的 CTP API 模式：环境变量 CTP_API_MODE > 数据目录下的 ctp_api_mode.txt > 默认 prod。
    取值无法识别时按 prod 处理并打印一行日志（不让一个写错的配置挡住登录）。"""
    raw = os.environ.get(CTP_MODE_ENV, "").strip().lower()
    source = f"环境变量 {CTP_MODE_ENV}"
    if not raw:
        try:
            with open(_mode_file_path(), "r", encoding="utf-8") as f:
                raw = f.read().strip().lower()
            source = _mode_file_path()
        except OSError:
            raw = ""
    if raw in CTP_MODES:
        return raw
    if raw:
        _safe_print(f"[CTP] {source} 的值 {raw!r} 无法识别（应为 prod 或 eval），按 prod 处理")
    return CTP_MODE_PROD


def get_api_mode():
    """当前生效的 CTP API 模式：已加载则是本进程实际加载的那套（改配置要重启才生效），否则是配置值。"""
    return _ctp_mode or configured_api_mode()


def api_mode_label(mode=None):
    return _MODE_LABELS.get(mode or get_api_mode(), "")


def required_mode_for(cfg):
    """某个期货公司配置需要哪套 API：environment 为 "测试" 的评测前置需要评测版，其余用生产版。"""
    return CTP_MODE_EVAL if str((cfg or {}).get("environment", "")).strip() == "测试" else CTP_MODE_PROD


def _mode_mismatch_message(cfg):
    """所选期货公司需要的 API 和本进程加载的不一致时的提示；一致返回 ""。"""
    need, have = required_mode_for(cfg), get_api_mode()
    if need == have:
        return ""
    return (f"该环境需要使用{api_mode_label(need)}登录，当前加载的是{api_mode_label(have)}。"
            f"请把环境变量 {CTP_MODE_ENV} 设为 {need}（或在 {_mode_file_path()} 中写入 {need}），"
            "然后完全退出并重新启动本软件。")


def _vendor_pkg_dir(mode):
    return os.path.join(_VENDOR_DIR, mode, "vnpy_ctp")


def _prefer_vendor_ctp():
    """导入 vnpy_ctp 前，按配置的模式让 backend/vendor/<mode> 排在 sys.path 最前，并记录本进程加载的模式。

    必须在 vnpy_ctp 第一次被导入之前调用——pyd 一旦加载进进程，就换不掉了（所以改模式要重启）。
    打包后（PyInstaller）两套分别由 spec 收集进 _internal/ctp_prod 和 _internal/ctp_eval，
    这里把对应目录插到 sys.path 最前即可。
    目录缺少当前 Python 版本对应的 pyd / dll 时直接报错，不回退到其他来源或另一套 API。"""
    import sys
    global _ctp_mode
    if "vnpy_ctp" in sys.modules:
        return
    mode = configured_api_mode()
    if getattr(sys, "frozen", False):
        root = os.path.join(getattr(sys, "_MEIPASS", ""), f"ctp_{mode}")
    else:
        root = os.path.join(_VENDOR_DIR, mode)
        pkg = _vendor_pkg_dir(mode)
        tag = "cp%d%d-win_amd64.pyd" % sys.version_info[:2]
        required = (f"vnctptd.{tag}", f"vnctpmd.{tag}", "thosttraderapi_se.dll", "thostmduserapi_se.dll")
        missing = [f for f in required if not os.path.exists(os.path.join(pkg, "api", f))]
        if missing:
            raise ImportError(
                f"缺少内置的 CTP API {api_mode_label(mode)}组件（{pkg}\\api）：{', '.join(missing)}。"
                f"该组件仅提供 Windows x64 + Python {sys.version_info[0]}.{sys.version_info[1]} 的版本")
    if not os.path.isdir(os.path.join(root, "vnpy_ctp")):
        raise ImportError(f"找不到 CTP API {api_mode_label(mode)}组件目录：{os.path.join(root, 'vnpy_ctp')}")
    if root in sys.path:
        sys.path.remove(root)
    sys.path.insert(0, root)
    _ctp_mode = mode


def _prepare_wmic():
    """登录前确保采集库调用的 wmic 命令可用：系统没有 wmic 就启用内置垫片。只处理一次（结果缓存）。
    只有评测版（6.7.10 CP）的采集库依赖 wmic；生产版（6.7.13 P1）改用 COM/WMI，不处理。出错不影响登录。"""
    global _wmic_shim_state
    if get_api_mode() != CTP_MODE_EVAL:
        return ""
    try:
        from backend.core import wmic_shim
        state, detail = wmic_shim.ensure_wmic()
    except Exception as e:  # noqa: BLE001
        _safe_print(f"[CTP] wmic 垫片准备失败，已跳过：{type(e).__name__}: {e}")
        return ""
    if state != _wmic_shim_state:
        _safe_print(f"[CTP] 终端信息采集：{detail}")
    _wmic_shim_state = state
    return state


def _build_gateway_class():
    """构造「只加载期货合约」的 CTP 网关类（延迟到 vnpy 导入之后）。

    为什么要改：vnpy_ctp 登录后会查询【全市场】合约，并且要等整个查询结束（last=True）才把
    contract_inited 置位——在此之前，委托 / 成交推送只缓存不处理，持仓查询也不发（见 query_position）。
    SimNow 现在会返回 1.7 万+ 合约（期货仅 852 个，其余全是期权 / 组合），期货 5 秒内就到齐，
    剩下的期权要流式返回两分钟以上，导致登录后长时间「合约加载中」，持仓 / 委托 / 成交也都是空的。

    更根本的问题（实测）：CTP 柜台对同一连接的查询是串行应答的——全市场合约查询还在流式返回时，
    资金 / 持仓查询一律返回 -2（未处理请求超限）并一直排队，直到合约查询整个结束（60~120 秒）才应答。
    所以光是提前放行合约还不够，必须【不再发全市场查询】。

    本应用只交易期货，因此改为精确查询（实测：按 ProductID 查询每次 <1 秒，43 个品种共 11 秒）：
      1. CFFEX / CZCE / INE 三个交易所没有期权膨胀，直接按交易所查（共约 5 秒），同时发现这些交易所的品种；
      2. SHFE / DCE / GFEX 的期权很多，按品种查：品种清单 = 内置清单 ∪ 上次登录缓存的清单；
      3. 所有查询应答完毕即视为合约加载完成（置位 contract_inited、回放缓存的委托 / 成交）；
      4. 过程中只登记期货合约，期权 / 组合直接丢弃。
    查询由独立线程顺序发出（遇到流控 -2 只重试，不阻塞 CTP 回调线程）。"""
    global _FuturesOnlyGateway
    if _FuturesOnlyGateway:
        return _FuturesOnlyGateway

    _prefer_vendor_ctp()
    from vnpy_ctp import CtpGateway
    from vnpy_ctp.gateway import ctp_gateway as g
    try:
        from vnpy_ctp.api import TdApi
        _safe_print(f"[CTP] API 模式={api_mode_label()} 交易API={TdApi().getApiVersion()} "
                    f"位置={os.path.dirname(g.__file__)}")
    except Exception as e:  # noqa: BLE001   版本读取失败不影响登录
        _safe_print(f"[CTP] 读取 API 版本失败：{type(e).__name__}: {e}")

    class _FuturesOnlyTdApi(g.CtpTdApi):
        def __init__(self, gateway):
            super().__init__(gateway)
            self._fut_finished = False
            self._q_lock = threading.Lock()
            self._q_pending = {}        # reqid -> 查询参数（尚未应答的合约查询）
            self._q_sent_all = False    # 所有查询都已发出
            self._q_products = {}       # exchange -> 本次发现的期货 ProductID 集合
            self._q_gen = 0             # 查询批次（断线重连后旧线程自动作废）
            self._hist_orders = []      # 当日历史委托查询的应答（原始 dict）
            self._hist_trades = []      # 当日历史成交查询的应答（原始 dict）
            self._hist_done = {}        # "order" / "trade" -> 应答已收完（last）
            self._hist_rid = {}         # "order" / "trade" -> 当前这次查询的 reqid（丢弃过期应答）
            self._sym_rid = {}          # reqid -> InstrumentID（按需单查合约的请求）
            self._sym_done = {}         # InstrumentID -> 应答已收完（last）
            self._deferred = []         # [("order" / "trade", data)] 合约未就绪而暂存的实时回报
            self._deferred_lock = threading.Lock()
            self._deferred_running = False   # 已有补查线程在处理暂存回报
            self._pos_missing = set()   # 当前这轮持仓应答里合约表缺失的合约
            self._acct_reject_log = {}  # 返回码 -> 上次记日志的时间（资金查询被拒收的排查日志限频）

        # ---- 资金查询（仅记录被拒收的返回码，不改变发送行为）----

        def query_account(self):
            """与 vnpy 原版一致：每次定时器只发一条资金查询，不重试、不等待。
            唯一区别：柜台拒收（返回码非 0）时把返回码写进日志，用来判断是「未处理请求超限」(-2)
            还是「每秒请求数超限」(-3)。同一返回码每 _ACCOUNT_REJECT_LOG_INTERVAL 秒最多记一条。"""
            self.reqid += 1
            n = self.reqQryTradingAccount({}, self.reqid)
            if n != 0:
                now = time.time()
                if now - self._acct_reject_log.get(n, 0) >= _ACCOUNT_REJECT_LOG_INTERVAL:
                    self._acct_reject_log[n] = now
                    self.gateway.write_log(f"资金查询被柜台拒收，返回码 {n}（-2 未处理请求超限，-3 每秒请求数超限）")

        # ---- 按需补查合约 ----

        @staticmethod
        def _known(symbol):
            return symbol in g.symbol_contract_map

        def missing_symbols(self, rows):
            """rows 里（委托 / 成交 / 持仓原始 dict）用到、但合约表里还没有的合约代码。"""
            return {r["InstrumentID"] for r in rows if r.get("InstrumentID") and not self._known(r["InstrumentID"])}

        def _query_one_contract(self, gen, symbol):
            """单查一个合约，等应答完（last）；流控（非 0）时间隔重试。批次作废返回 False。"""
            for _ in range(_CONTRACT_QUERY_TRIES):
                with self._q_lock:     # 检查批次 + 发请求同锁，原因同 _query_history
                    if gen != self._q_gen:
                        return False
                    self.reqid += 1
                    rid = self.reqid
                    self._sym_rid[rid] = symbol
                    self._sym_done[symbol] = False
                    n = self.reqQryInstrument({"InstrumentID": symbol}, rid)
                    if n != 0:
                        self._sym_rid.pop(rid, None)
                if n == 0:
                    deadline = time.time() + _CONTRACT_QUERY_WAIT
                    while time.time() < deadline and not self._sym_done.get(symbol):
                        if gen != self._q_gen:
                            return False
                        time.sleep(0.1)
                    if self._known(symbol):
                        return True
                    if self._sym_done.get(symbol):
                        return False    # 柜台明确应答了但没有这个合约（已下市 / 代码不对），不再重试
                time.sleep(_CONTRACT_QUERY_INTERVAL)
            return False

        def ensure_contracts(self, gen, symbols):
            """保证 symbols 里的合约都在合约表里（缺的逐个单查）。返回仍然缺失的合约集合。"""
            left = set()
            for symbol in sorted(symbols):
                if self._known(symbol):
                    continue
                if gen != self._q_gen:
                    return set(symbols)
                self.gateway.write_log(f"合约 {symbol} 不在合约表中，按需补查")
                if not self._query_one_contract(gen, symbol):
                    left.add(symbol)
            return left

        def _replay(self, rows, handler):
            """逐条回放；合约仍缺失的跳过（并记入日志），其余照常处理。"""
            for data in rows:
                if not self._known(data.get("InstrumentID", "")):
                    continue
                self._safe(handler, data)

        def _defer(self, kind, data):
            """实时回报遇到未知合约：暂存，并起后台线程补查合约后再重放（不丢回报）。"""
            with self._deferred_lock:
                self._deferred.append((kind, data))
                if self._deferred_running:
                    return
                self._deferred_running = True
            threading.Thread(target=self._drain_deferred, args=(self._q_gen,), daemon=True).start()

        def _drain_deferred(self, gen):
            try:
                while True:
                    with self._deferred_lock:
                        batch, self._deferred = self._deferred, []
                        if not batch:
                            self._deferred_running = False
                            return
                    symbols = {d["InstrumentID"] for _, d in batch}
                    left = self.ensure_contracts(gen, symbols)
                    if gen != self._q_gen:
                        with self._deferred_lock:
                            self._deferred_running = False
                        return
                    if left:
                        self.gateway.write_log(f"合约 {'、'.join(sorted(left))} 补查失败，相关回报已丢弃")
                    for kind, data in batch:
                        if not self._known(data["InstrumentID"]):
                            continue
                        self._safe(self.onRtnOrder if kind == "order" else self.onRtnTrade, data)
            except Exception as e:  # noqa: BLE001
                _safe_print(f"[CTP] 补查合约重放回报出错：{type(e).__name__}: {e}")
                with self._deferred_lock:
                    self._deferred_running = False

        def onRtnOrder(self, data):
            if self.contract_inited and not self._known(data.get("InstrumentID", "")):
                self._defer("order", data)
                return
            super().onRtnOrder(data)

        def onRtnTrade(self, data):
            if self.contract_inited and not self._known(data.get("InstrumentID", "")):
                self._defer("trade", data)
                return
            super().onRtnTrade(data)

        # ---- 收尾 ----

        def invalidate_queries(self):
            """作废所有进行中的查询线程（合约 / 历史委托 / 成交）。

            关闭会话前必须调用：线程只靠 _q_gen 判断「批次是否作废」，不递增的话，
            它们会在 C++ 的 TdApi 被 exit() 释放之后继续调用 reqQryInstrument / reqQryOrder / reqQryTrade，
            访问已销毁的对象，整个后端进程会被原生崩溃带走（表现为 ECONNREFUSED）。"""
            with self._q_lock:
                self._q_gen += 1

        def _finish_instruments(self):
            """合约加载收尾（只执行一次）：置位 + 回放登录期间缓存的委托、成交。"""
            with self._q_lock:
                if self._fut_finished:
                    return
                self._fut_finished = True

            self.contract_inited = True
            # 重新登录（含断线重连）：旧的持仓应答不再可信，等新一轮完整应答
            self.gateway.position_synced = False
            _save_product_cache(self._q_products)
            self.gateway.write_log("合约信息查询成功")

            # 登录期间缓存的回报：合约不在表里的（整体查询被流控丢了）交给 onRtnOrder / onRtnTrade 的暂存逻辑，
            # 补查到合约后再重放，不会 KeyError 丢掉
            orders, self.order_data = self.order_data, []
            for data in orders:
                self._safe(self.onRtnOrder, data)
            trades, self.trade_data = self.trade_data, []
            for data in trades:
                self._safe(self.onRtnTrade, data)

            # 重新登录后柜台不会重推当日已有的委托 / 成交（私有流只推登录之后的新回报，vnpy_ctp 也不查历史），
            # 不补查的话重进页面「当前委托 / 成交明细」就是空的
            threading.Thread(target=self._load_history, args=(self._q_gen,), daemon=True).start()

        # ---- 当日历史委托 / 成交 ----

        def _query_history(self, gen, name, req, store):
            """发一条历史查询（委托或成交），等柜台应答完（last）；流控（非 0）时间隔重试。
            应答数据按到达顺序放进 store。返回 False 表示批次已作废 / 一直没发出去。"""
            for _ in range(_HISTORY_QUERY_TRIES):
                # 「检查批次 + 发请求」必须在同一把锁里：invalidate_queries 也拿这把锁，
                # 它返回之后不会再有新的 reqQry* 发进（可能已释放的）C++ 接口
                with self._q_lock:
                    if gen != self._q_gen:
                        return False
                    self.reqid += 1
                    rid = self.reqid
                    self._hist_done[name] = False
                    self._hist_rid[name] = rid
                    store.clear()
                    n = req({"BrokerID": self.brokerid, "InvestorID": self.userid}, rid)
                if n == 0:
                    deadline = time.time() + _HISTORY_QUERY_WAIT
                    while time.time() < deadline and not self._hist_done[name]:
                        if gen != self._q_gen:
                            return False
                        time.sleep(0.1)
                    if self._hist_done[name]:
                        return True
                time.sleep(_HISTORY_QUERY_INTERVAL)
            return False

        def _load_history(self, gen):
            """合约就绪后补查当日委托、成交，交给原有的 onRtnOrder / onRtnTrade 处理（字段与推送一致）。

            先放委托再放成交：成交要靠委托回报登记的 OrderSysID -> 委托号 映射才能还原委托号。"""
            try:
                ok_o = self._query_history(gen, "order", self.reqQryOrder, self._hist_orders)
                ok_t = self._query_history(gen, "trade", self.reqQryTrade, self._hist_trades)
                if gen != self._q_gen:
                    return
                orders, trades = list(self._hist_orders), list(self._hist_trades)
                # 回放前先把历史里用到、但合约表里没有的合约单查补齐（整体合约查询被流控丢了的情况），
                # 否则这些委托 / 成交会因 KeyError 被丢掉，监控账号的当日成交就缺了
                left = self.ensure_contracts(gen, self.missing_symbols(orders + trades))
                if gen != self._q_gen:
                    return
                if left:
                    self.gateway.write_log(f"合约 {'、'.join(sorted(left))} 补查失败，相关委托 / 成交已跳过")
                # 先委托后成交：成交要靠委托回报登记的 OrderSysID -> 委托号 映射
                self._replay(orders, self.onRtnOrder)
                self._replay(trades, self.onRtnTrade)
                self.gateway.write_log(
                    f"当日委托 / 成交加载完成：委托 {len(orders)} 条{'' if ok_o else '（查询未完成）'}，"
                    f"成交 {len(trades)} 笔{'' if ok_t else '（查询未完成）'}"
                    f"{'，部分合约缺失' if left else ''}")
            except Exception as e:  # noqa: BLE001
                _safe_print(f"[CTP] 加载当日委托 / 成交出错：{type(e).__name__}: {e}")
                if gen == self._q_gen:
                    self.gateway.write_log("当日委托 / 成交加载完成：加载出错，已跳过")

        def onRspQryOrder(self, data, error, reqid, last):
            if data and reqid == self._hist_rid.get("order"):
                self._hist_orders.append(data)
            if last and reqid == self._hist_rid.get("order"):
                self._hist_done["order"] = True

        def onRspQryTrade(self, data, error, reqid, last):
            if data and reqid == self._hist_rid.get("trade"):
                self._hist_trades.append(data)
            if last and reqid == self._hist_rid.get("trade"):
                self._hist_done["trade"] = True

        def _safe(self, func, data):
            try:
                func(data)
            except Exception as e:  # noqa: BLE001  一条异常记录不能中断其余历史委托 / 成交的回放
                _safe_print(f"[CTP] 回放委托 / 成交出错，已跳过：{type(e).__name__}: {e}")

        def _maybe_finish(self):
            with self._q_lock:
                done = self._q_sent_all and not self._q_pending
            if done:
                self._finish_instruments()

        def _finish_watchdog(self, gen):
            """兜底：个别查询的应答丢失时，不能让界面永远停在「合约加载中」。
            超时后按已收到的合约放行（合约列表可能不全，但持仓 / 委托 / 成交必须能出来）。"""
            deadline = time.time() + _QUERY_FINISH_TIMEOUT
            while time.time() < deadline:
                if gen != self._q_gen or self._fut_finished:
                    return
                time.sleep(0.5)
            if gen == self._q_gen and not self._fut_finished:
                with self._q_lock:
                    left = list(self._q_pending.values())
                _safe_print(f"[CTP] 合约查询超时，仍有 {len(left)} 条未应答，按已收到的合约继续：{left[:5]}")
                self._finish_instruments()
                if left:
                    # 放行后仍低频重发没应答的查询，合约表尽量补全（缺的合约另有按需单查兜底）
                    threading.Thread(target=self._redo_queries, args=(gen, left), daemon=True).start()

        def _redo_queries(self, gen, params_list):
            """兜底放行后，对未应答（或发送超时）的合约查询每隔一段时间重发一轮，最多 _QUERY_REDO_ROUNDS 轮。
            应答照常经 onRspQryInstrument 登记合约；已登记的合约不会重复处理。"""
            try:
                pending = list(params_list)
                for _ in range(_QUERY_REDO_ROUNDS):
                    deadline = time.time() + _QUERY_REDO_INTERVAL
                    while time.time() < deadline:
                        if gen != self._q_gen:
                            return
                        time.sleep(0.5)
                    failed = []     # 本轮没能发出去的（持续被流控）
                    for params in pending:
                        if not self._send_query(gen, params):
                            if gen != self._q_gen:
                                return
                            failed.append(params)
                    # 下一轮只重发：本轮没发出去的 + 发出后下一轮开始前仍没应答的
                    time.sleep(_QUERY_REDO_INTERVAL)
                    if gen != self._q_gen:
                        return
                    with self._q_lock:
                        outstanding = list(self._q_pending.values())
                    pending = failed + [p for p in pending if p in outstanding and p not in failed]
                    if not pending:
                        return
            except Exception as e:  # noqa: BLE001
                _safe_print(f"[CTP] 重发合约查询出错：{type(e).__name__}: {e}")

        # ---- 合约查询 ----

        def onRspSettlementInfoConfirm(self, data, error, reqid, last):
            """结算单确认后：不发全市场查询，改为精确查询（见 _build_gateway_class 说明）。"""
            self.gateway.write_log("结算信息确认成功")
            with self._q_lock:
                self._fut_finished = False
                self._q_pending.clear()
                self._q_sent_all = False
                self._q_products = {}
                self._q_gen += 1
                gen = self._q_gen
            threading.Thread(target=self._run_queries, args=(gen,), daemon=True).start()
            threading.Thread(target=self._finish_watchdog, args=(gen,), daemon=True).start()

        def _plan_queries(self):
            """要发出的查询参数列表。"""
            plan = [{"ExchangeID": ex} for ex in _FULL_QUERY_EXCHANGES]
            cached = _load_product_cache()
            for ex in _PRODUCT_QUERY_EXCHANGES:
                pids = set(_DEFAULT_PRODUCTS.get(ex, ())) | set(cached.get(ex, ())) \
                    | set(_EXTRA_PRODUCTS.get(ex, ()))
                for pid in sorted(pids):
                    plan.append({"ExchangeID": ex, "ProductID": pid})
            return plan

        def _send_query(self, gen, params):
            """发一条合约查询，遇到流控（非 0）等待后重试。返回 False 表示批次已作废 / 超时。"""
            deadline = time.time() + _QUERY_SEND_TIMEOUT
            while time.time() < deadline:
                # 检查批次与发请求在同一把锁里，原因同 _query_history
                with self._q_lock:
                    if gen != self._q_gen:
                        return False
                    self.reqid += 1
                    rid = self.reqid
                    self._q_pending[rid] = params
                    n = self.reqQryInstrument(params, rid)
                    if n != 0:
                        self._q_pending.pop(rid, None)
                if n == 0:
                    return True
                time.sleep(_QUERY_RETRY_INTERVAL)
            return False

        def _run_queries(self, gen):
            try:
                for params in self._plan_queries():
                    if not self._send_query(gen, params):
                        if gen != self._q_gen:
                            return
                        _safe_print(f"[CTP] 合约查询发送超时，已跳过：{params}")
            except Exception as e:  # noqa: BLE001
                _safe_print(f"[CTP] 合约查询线程异常：{type(e).__name__}: {e}")
            if gen != self._q_gen:
                return
            with self._q_lock:
                self._q_sent_all = True
            self._maybe_finish()

        def onRspQryInstrument(self, data, error, reqid, last):
            if data and data.get("ProductClass") == g.THOST_FTDC_PC_Futures:
                if not self._fut_finished or data["InstrumentID"] not in g.symbol_contract_map:
                    super().onRspQryInstrument(data, error, reqid, False)  # 只登记合约，收尾由本类负责
                    pid = data.get("ProductID")
                    if pid:
                        self._q_products.setdefault(data["ExchangeID"], set()).add(pid)
            # 期权 / 组合：直接丢弃

            if last:
                symbol = self._sym_rid.pop(reqid, None)
                if symbol is not None:
                    # 按需单查的应答：只标记这个合约查完了，不参与整体合约加载的收尾
                    self._sym_done[symbol] = True
                    return
                with self._q_lock:
                    self._q_pending.pop(reqid, None)
                self._maybe_finish()

        def onRspQryInvestorPosition(self, data, error, reqid, last):
            """持仓回报：多记一个「本会话已收到过一次完整持仓应答」的标志。

            vnpy 的持仓只在应答收完（last）时整批推送，登录后到首次应答之间 get_all_positions() 恒为空——
            空仓检查若不等这个标志，会把「还没查到」误判成「空仓」放行。柜台没有任何持仓时 last 也会到达。"""
            if data and data.get("InstrumentID") and not self._known(data["InstrumentID"]):
                # vnpy 对合约表里没有的合约静默丢弃持仓，再标记「已同步」会把有持仓误判成空仓（空仓检查放行）。
                # 记下来，应答收完后补查合约并重新查一次持仓
                self._pos_missing.add(data["InstrumentID"])
            super().onRspQryInvestorPosition(data, error, reqid, last)
            if last:
                if self._pos_missing:
                    missing, self._pos_missing = set(self._pos_missing), set()
                    self.gateway.position_synced = False
                    threading.Thread(target=self._requery_position, args=(self._q_gen, missing),
                                     daemon=True).start()
                else:
                    self.gateway.position_synced = True

        def _requery_position(self, gen, symbols):
            """持仓里出现了合约表里没有的合约：补查合约。网关会定时轮询持仓，补齐后下一轮应答就完整了
            （届时 position_synced 才置位）；补查失败则保持「未同步」，空仓检查据此拒绝，而不是把缺失的持仓当空仓。"""
            try:
                left = self.ensure_contracts(gen, symbols)
                if gen != self._q_gen:
                    return
                if left:
                    self.gateway.write_log(f"持仓合约 {'、'.join(sorted(left))} 补查失败，持仓数据可能不完整")
            except Exception as e:  # noqa: BLE001
                _safe_print(f"[CTP] 补查持仓合约出错：{type(e).__name__}: {e}")

        def onRspQryTradingAccount(self, data, error, reqid, last):
            """资金回报：vnpy 的 AccountData 只保留权益 / 冻结 / 可用，把算「今日盈亏」要用的字段另存一份。

            今日盈亏 = 平仓盈亏 + 持仓盈亏 - 手续费。只看持仓盈亏的话，今天已平仓的盈亏、
            以及全部平仓后的盈亏都会丢掉（表现为一直 0 / 重进后变 0）。"""
            if data and "AccountID" in data:
                self.gateway.today_stats = {
                    "pre_balance": data.get("PreBalance", 0) or 0,          # 昨日权益
                    "close_profit": data.get("CloseProfit", 0) or 0,        # 平仓盈亏
                    "position_profit": data.get("PositionProfit", 0) or 0,  # 持仓盈亏
                    "commission": data.get("Commission", 0) or 0,           # 手续费
                    "deposit": data.get("Deposit", 0) or 0,                 # 入金
                    "withdraw": data.get("Withdraw", 0) or 0,               # 出金
                }
            super().onRspQryTradingAccount(data, error, reqid, last)

    class _FuturesOnlyGateway_(CtpGateway):
        default_name = "CTP"

        def __init__(self, event_engine, gateway_name):
            super().__init__(event_engine, gateway_name)
            self.today_stats = None     # 最近一次资金回报里算今日盈亏要用的字段，首次回报前为 None
            self.position_synced = False    # 本会话是否已收到过一次完整的持仓应答（空仓检查依赖它）
            self.td_api = _FuturesOnlyTdApi(self)

    _FuturesOnlyGateway = _FuturesOnlyGateway_
    return _FuturesOnlyGateway


def _import_vnpy():
    """延迟导入 vnpy，返回 (MainEngine, CtpGateway, EVENT_LOG)。"""
    from vnpy.trader.setting import SETTINGS
    # 关闭 vnpy 自带的 loguru 文件日志：每次登录都会新建 MainEngine，避免重复添加日志输出；
    # 日志由本模块通过 EVENT_LOG 统一处理。必须在创建 MainEngine 之前设置。
    SETTINGS["log.active"] = False

    from vnpy.trader.engine import MainEngine
    from vnpy.trader.event import EVENT_LOG
    return MainEngine, _build_gateway_class(), EVENT_LOG


def _close_session(session):
    if not session:
        return
    session.closed = True   # 先标记：监控页每 2 秒轮询会调 _subscribe，不能在释放过程中再进 C++
    # 先作废后台查询线程，再释放 C++ 接口。作废与发请求共用同一把锁：
    # 这里返回时，正在执行的 reqQry* 已经返回，之后的线程检查批次就会退出，不会再碰被释放的对象
    try:
        gw = session.engine.get_gateway(GATEWAY_NAME)
        td = getattr(gw, "td_api", None)
        if td is not None and hasattr(td, "invalidate_queries"):
            td.invalidate_queries()
    except Exception as e:  # noqa: BLE001
        print(f"[CTP] 作废后台查询时出错: {e}")
    try:
        session.engine.close()
    except Exception as e:  # noqa: BLE001
        print(f"[CTP] 关闭会话时出错: {e}")


def _fail(message):
    return {"success": False, "message": message}


# 穿透式监管：评测版 CTP 交易 API 6.7.10 CP 内置的采集库（sfit_*_1.0_20220124_1468）
# 在登录时通过这三条 wmic 命令自动采集 CPU / 主板 BIOS / 硬盘序列号并上报。命令执行不了不会让登录失败，
# 但上报的终端信息会缺这三项。
# 系统没有 wmic 时，登录前由 wmic_shim 注入内置垫片，这里检测的就是垫片（或系统 wmic）能不能取到值。
_COLLECT_COMMANDS = (
    ("CPU 序列号", ["wmic", "CPU", "get", "ProcessorID"], "ProcessorID"),
    ("主板 BIOS 序列号", ["wmic", "bios", "get", "serialnumber"], "SerialNumber"),
    ("硬盘序列号", ["wmic", "diskdrive", "get", "serialnumber"], "SerialNumber"),
)
_COLLECT_FIX_HINT = (
    "Windows 11 24H2 起 WMIC 不再默认安装，请用管理员 PowerShell 执行 "
    "DISM /Online /Add-Capability /CapabilityName:WMIC~~~~ 安装后重新登录"
)
_COLLECT_SHIM_MISSING_HINT = (
    "本机没有 wmic，且内置的 wmic 垫片（backend/vendor/wmic_shim/wmic.exe）缺失，请重新安装本软件；"
    "也可用管理员 PowerShell 执行 DISM /Online /Add-Capability /CapabilityName:WMIC~~~~ 安装 WMIC"
)


def _run_collect_command(cmd, header, timeout=10):
    """执行一条采集命令，返回 (是否采集到值, 说明)。命令存在、退出码为 0 且表头之外有非空内容才算采集到。"""
    import subprocess

    kwargs = {}
    if os.name == "nt":
        kwargs["creationflags"] = 0x08000000    # CREATE_NO_WINDOW：打包后不闪黑框
    try:
        proc = subprocess.run(cmd, capture_output=True, timeout=timeout, **kwargs)
    except FileNotFoundError:
        return False, "找不到 wmic 命令"
    except subprocess.TimeoutExpired:
        return False, f"执行超时（{timeout}秒）"
    except Exception as e:  # noqa: BLE001
        return False, f"{type(e).__name__}: {e}"

    out = (proc.stdout or b"").decode("utf-8", errors="ignore") or ""
    if "\x00" in out:   # wmic 偶尔输出 UTF-16
        out = (proc.stdout or b"").decode("utf-16", errors="ignore")
    values = [ln.strip() for ln in out.splitlines() if ln.strip() and ln.strip().lower() != header.lower()]
    if proc.returncode != 0:
        return False, f"命令执行失败（退出码 {proc.returncode}）"
    if not values:
        return False, "命令执行成功但没有返回值（虚拟机 / 云主机常见）"
    return True, "正常"


def check_collect_env():
    """检测穿透式监管信息采集依赖的系统命令。返回缺失项说明列表，全部正常返回 []。非 Windows 不检测。"""
    if os.name != "nt":
        return []
    problems = []
    for label, cmd, header in _COLLECT_COMMANDS:
        ok, detail = _run_collect_command(cmd, header)
        if not ok:
            problems.append(f"{label}（{' '.join(cmd)}）：{detail}")
    return problems


def _collect_warning():
    """采集环境检测 + 写日志。返回给用户看的警告文字，环境正常返回 ""。检测本身出错也不影响登录。

    评测版（6.7.10 CP）采集库依赖 wmic：先由 _prepare_wmic 在系统没有 wmic 时启用内置垫片，
    再检测三条命令，垫片没生效 / 取不到值才警告。生产版（6.7.13 P1）用 COM/WMI 采集，不依赖 wmic，直接跳过。"""
    if get_api_mode() != CTP_MODE_EVAL:
        _safe_print("[CTP] 终端信息采集：生产版 API 使用 COM/WMI 方式采集，不依赖 wmic，跳过 wmic 检测")
        return ""
    _prepare_wmic()
    try:
        problems = check_collect_env()
    except Exception as e:  # noqa: BLE001
        _safe_print(f"[CTP] 终端信息采集环境检测出错，已跳过：{type(e).__name__}: {e}")
        return ""
    if not problems:
        return ""
    hint = _COLLECT_SHIM_MISSING_HINT if _wmic_shim_state == "missing" else _COLLECT_FIX_HINT
    warning = ("本机无法采集到完整的终端信息，穿透式监管上报可能不完整："
               + "；".join(problems) + "。" + hint)
    _safe_print(f"[CTP] 警告 {warning}")
    return warning


# 常见 CTP 错误码 -> 用户可读说明（未收录的保留原始信息）
_ERROR_HINTS = {
    "3": "账号或密码错误",
    "4": "账号或密码错误，或该账号未激活 / 不在当前环境",
    "7": "账号或密码错误",
    "63": "终端认证失败：App ID 或认证码（auth_code）不正确",
    "68": "终端认证失败：该账号不允许使用此终端（需期货公司开通）",
    "75": "账号或密码错误（连续输错可能被临时锁定）",
    "81": "该账号需要先修改初始密码（请用期货公司官方客户端修改后再登录）",
}


def _friendly_error(raw):
    """把网关日志 '交易服务器登录失败，代码：4，信息：CTP:用户不活跃' 转成可读提示。"""
    import re
    m = re.search(r"代码：(\d+)，信息：(.*)$", raw)
    if not m:
        return raw
    code, info = m.group(1), m.group(2).strip()
    hint = _ERROR_HINTS.get(code)
    stage = "终端认证失败" if "授权验证失败" in raw else "登录失败"
    return f"{hint}（{info}）" if hint else f"{stage}：{info}（代码 {code}）"


def _parse_front(address):
    """'tcp://182.254.243.31:30001' -> ('182.254.243.31', 30001)；解析不了返回 None。"""
    import re
    m = re.match(r"^(?:\w+://)?\[?([^\]/:]+)\]?:(\d+)/?$", str(address or "").strip())
    if not m:
        return None
    return m.group(1), int(m.group(2))


def _probe_tcp(address, timeout=3.0):
    """探测前置地址的 TCP 端口是否可达。返回 (是否可达, 说明)。"""
    import errno
    import socket

    target = _parse_front(address)
    if not target:
        return False, "地址格式无法解析"
    host, port = target
    started = time.time()
    try:
        with socket.create_connection((host, port), timeout=timeout):
            return True, f"可连接（{int((time.time() - started) * 1000)}ms）"
    except socket.timeout:
        return False, f"连接超时（{timeout:g}秒无响应，端口可能被网络 / 防火墙拦截）"
    except socket.gaierror as e:
        return False, f"域名解析失败（{e}）"
    except OSError as e:
        if e.errno in (errno.ECONNREFUSED, 10061):
            return False, "连接被拒绝（该端口无服务监听）"
        if e.errno in (errno.ENETUNREACH, errno.EHOSTUNREACH, 10051, 10065):
            return False, "网络不可达（本机到该地址没有路由）"
        if e.errno in (errno.ETIMEDOUT, 10060):
            return False, "连接超时（端口可能被网络 / 防火墙拦截）"
        return False, f"{type(e).__name__}: {e}"


def _diagnose_fronts(setting):
    """探测交易 / 行情前置端口，返回 (诊断文字, 交易前置是否可达)。同时写日志。"""
    from concurrent.futures import ThreadPoolExecutor

    targets = (("交易前置", setting["交易服务器"]), ("行情前置", setting["行情服务器"]))
    with ThreadPoolExecutor(max_workers=len(targets)) as pool:
        results = list(pool.map(lambda t: _probe_tcp(t[1]), targets))

    lines = []
    td_ok = True
    for (label, address), (ok, detail) in zip(targets, results):
        if label == "交易前置":
            td_ok = ok
        line = f"{label} {address}：{'正常' if ok else '不通'}，{detail}"
        lines.append(line)
        _safe_print(f"[CTP] 网络诊断 {line}")
    return "；".join(lines), td_ok


def _connect(broker, username, password, on_trade=None):
    """建立一个新的 CTP 会话并登录（不改任何全局状态）。

    返回 (session, None) 或 (None, 错误信息)。阻塞至多 LOGIN_TIMEOUT 秒。
    on_trade：可选，成交回报回调 on_trade(session, trade)，运行在 vnpy 事件线程，不能阻塞。
    主账号 login() 与量化监控的只读会话共用这段流程。"""
    cfg = get_config(broker)
    if not cfg:
        return None, "该期货公司暂未开通实盘接入（缺少 CTP 前置地址等参数），请联系管理员配置"

    # 评测版 / 生产版 API 的采集库密钥不同，连错前置只会握手失败（decode err），提前给出明确提示
    mismatch = _mode_mismatch_message(cfg)
    if mismatch:
        print(f"[CTP] {mismatch}")
        return None, mismatch

    try:
        MainEngine, CtpGateway, EVENT_LOG = _import_vnpy()
    except Exception as e:  # noqa: BLE001
        import traceback
        print(f"[CTP] 导入 vnpy 失败:\n{traceback.format_exc()}")
        # 不能一律说“未安装”：打包后缺依赖、DLL 加载失败、版本不兼容等都会走到这里，
        # 把真实异常带给界面，才能定位问题
        kind = "未安装 CTP 接口组件（vnpy / vnpy_ctp）" if isinstance(e, ModuleNotFoundError) \
            else "CTP 接口组件加载失败"
        return None, f"{kind}：{type(e).__name__}: {e}"

    # 登录前检测终端信息采集环境：缺失只警告，不拦截登录
    collect_warning = _collect_warning()

    engine = MainEngine()
    session = _Session(broker, username, engine)
    session.collect_warning = collect_warning
    engine.event_engine.register(EVENT_LOG, session.on_log)
    # 反手任务靠委托状态推送推进：平仓全部成交 -> 开仓；被撤 / 被拒 -> 取消
    from vnpy.trader.event import EVENT_ORDER, EVENT_TRADE
    engine.event_engine.register(EVENT_ORDER, lambda event, _s=session: _on_order_event(_s, event))
    if on_trade:
        engine.event_engine.register(
            EVENT_TRADE, lambda event, _s=session: on_trade(_s, event.data))
    engine.add_gateway(CtpGateway, GATEWAY_NAME)

    setting = {
        "用户名": username,
        "密码": password,
        "经纪商代码": str(cfg["broker_id"]).strip(),
        "交易服务器": str(cfg["td_address"]).strip(),
        "行情服务器": str(cfg["md_address"]).strip(),
        "产品名称": str(cfg.get("app_id", "")).strip(),
        "授权编码": str(cfg.get("auth_code", "")).strip(),
        "柜台环境": cfg.get("environment", "实盘"),
    }
    print(f"[CTP] 开始登录 broker={broker} user={username} "
          f"td={setting['交易服务器']} md={setting['行情服务器']}")

    try:
        engine.connect(setting, GATEWAY_NAME)
    except Exception as e:  # noqa: BLE001
        print(f"[CTP] 连接异常: {e}")
        _close_session(session)
        return None, f"连接 CTP 失败：{e}"

    session.done.wait(LOGIN_TIMEOUT)

    if not session.td_logged_in:
        _close_session(session)
        if session.error:
            return None, _friendly_error(session.error)
        if not session.td_connected:
            diag, td_ok = _diagnose_fronts(setting)
            if td_ok and any("shake hand err" in m for m in session.logs):
                # 端口通、握手阶段被拒：采集库密钥和前置不匹配（评测版 API 连生产前置，或反过来）
                return None, (f"CTP 握手失败（{api_mode_label()}与该前置的认证密钥不匹配）。"
                              f"请确认环境变量 {CTP_MODE_ENV} 与所选期货公司一致："
                              "评测系统用 eval，SimNow / 生产 / 仿真用 prod，修改后需完全退出并重启本软件。\n"
                              f"网络诊断：{diag}")
            if td_ok:
                # 端口能连上但 CTP 握手没成功：多半是不在服务时间 / 前置繁忙 / API 与前置版本不匹配
                return None, (f"交易服务器（{setting['交易服务器']}）端口可连接，但 CTP 前置无响应，"
                              "请确认该环境当前是否在服务时间内，或稍后重试。\n"
                              f"网络诊断：{diag}")
            return None, (f"无法连接交易服务器（{setting['交易服务器']}），"
                          "请检查网络，或确认该环境当前是否在服务时间内。\n"
                          f"网络诊断：{diag}")
        return None, "登录超时，期货公司未返回登录结果，请稍后重试"

    return session, None


def login(broker, username, password):
    """连接 CTP 并登录，返回 {"success", "message", "data"?}。阻塞至多 LOGIN_TIMEOUT 秒。"""
    global _session

    with _lock:
        # 先关闭旧会话（重新登录 / 切换账号）
        _close_session(_session)
        _session = None
        _clear_guards()

        session, err = _connect(broker, username, password)
        if not session:
            return _fail(err)
        _session = session

    # 首次资金回报由网关定时查询触发（约 2 秒一次），这里尽量等一下，拿不到也不算失败
    engine = session.engine
    deadline = time.time() + FIRST_ACCOUNT_WAIT
    while time.time() < deadline and not engine.get_all_accounts():
        time.sleep(0.3)

    res = {"success": True, "message": "登录成功", "data": snapshot()}
    if session.collect_warning:
        res["message"] = "登录成功，但" + session.collect_warning
        res["warning"] = session.collect_warning
    return res


# ----------------------------------------------------------------------------
# 量化监控：第二个【只读】会话（被监控的账号）
#
# 与主会话 _session 完全独立：独立的 MainEngine / CTP 连接，主账号重新登录不会影响它。
# 本模块不提供任何「用监控会话下单」的函数——监控账号只订阅委托 / 成交回报，
# 绝不会被本程序下单；跟单单子永远只通过主会话（send_limit_order 等）发出。
# ----------------------------------------------------------------------------

_monitor_session = None
_monitor_lock = threading.Lock()


def monitor_login(broker, username, password, on_trade):
    """登录被监控账号。on_trade(session, trade) 在成交回报到达时被调用（vnpy 事件线程）。"""
    global _monitor_session
    me = current_user()
    if me and me == (broker, username):
        # 同一个账号两个会话在 CTP 上是允许的，但极大概率是误操作（自己跟自己），直接拦住
        return _fail("被监控账号不能与当前交易账号相同")

    with _monitor_lock:
        _close_session(_monitor_session)
        _monitor_session = None
        session, err = _connect(broker, username, password, on_trade=on_trade)
        if not session:
            return _fail(err)
        session.connected_at = time.time()
        _monitor_session = session

    engine = session.engine
    deadline = time.time() + FIRST_ACCOUNT_WAIT
    while time.time() < deadline and not engine.get_all_accounts():
        time.sleep(0.3)
    res = {"success": True, "message": "监控账号登录成功", "data": monitor_snapshot()}
    if session.collect_warning:
        res["message"] = "监控账号登录成功，但" + session.collect_warning
        res["warning"] = session.collect_warning
    return res


def monitor_logout():
    global _monitor_session
    with _monitor_lock:
        _close_session(_monitor_session)
        _monitor_session = None


def monitor_connected():
    s = _monitor_session
    if not s or s.closed:
        return False
    try:
        return bool(s.engine.get_gateway(GATEWAY_NAME).td_api.login_status)
    except Exception:  # noqa: BLE001
        return False


def monitor_user():
    s = _monitor_session
    return (s.broker, s.username) if s else None


def monitor_snapshot():
    """监控账号的权益与持仓快照（只读）；未连接返回 None。"""
    s = _monitor_session
    if not s or s.closed or not monitor_connected():
        return None
    accounts = s.engine.get_all_accounts()
    account = None
    if accounts:
        a = accounts[0]
        account = {"account": a.accountid, "balance": a.balance,
                   "available": a.available, "frozen": a.frozen}
    positions = []
    position_profit = 0.0
    for p in s.engine.get_all_positions():
        if not p.volume:
            continue
        position_profit += p.pnl
        # 最新价用来算前端的「盈利价差」；持仓合约要先订阅行情才有 tick（首次为 None，下一次轮询即可拿到）
        tick = s.engine.get_tick(p.vt_symbol)
        contract = s.engine.get_contract(p.vt_symbol)
        last = tick.last_price if tick and tick.last_price else None
        if last and contract:
            last = _round_to_tick(last, contract.pricetick)
        if contract:
            _subscribe(s, contract)
        positions.append({
            "vt_symbol": p.vt_symbol, "symbol": p.symbol, "direction": p.direction.value,
            "volume": p.volume, "price": p.price, "pnl": p.pnl, "last_price": last,
        })
    return {"broker": s.broker, "username": s.username, "account": account, "positions": positions,
            "today_profit": _today_profit(s, position_profit),   # 今日盈亏（平仓盈亏 + 持仓盈亏 - 手续费）
            "today": _today_trading_stats(s),
            "connected_at": s.connected_at or None}


def _today_trading_stats(s):
    """会话今日的下单笔数与平仓胜率（监控页「监控账号」模块展示的是被监控账号自己的数据）。

    orders：今日有成交的【开仓委托】笔数（平仓不算；撤单 / 拒绝 / 未成交的委托没有成交，也不算）。开仓用来计笔数，平仓用来计胜率；
    closed / wins：今日平仓成交里，能按先进先出配对算出盈亏的笔数 / 其中盈利（> 0）的笔数。
    算不出盈亏的（平的是昨仓、没有今日开仓价）不参与胜率，胜率没有可统计的样本时由前端显示 -。
    登录后会回放当日历史委托 / 成交（见 history_ready），回放完成前数字可能偏小。"""
    from vnpy.trader.constant import Offset
    try:
        trades = s.engine.get_all_trades()
        pnls = _close_pnls(s, trades)
    except Exception:  # noqa: BLE001  会话正在关闭等：不影响账号快照
        return {"orders": 0, "closed": 0, "wins": 0}
    # 一笔委托可能拆成多笔成交回报：按委托号去重，数「有成交的开仓委托」
    opens = len({t.vt_orderid for t in trades if t.offset == Offset.OPEN})
    values = [v for v in pnls.values() if v is not None]
    return {"orders": opens, "closed": len(values), "wins": sum(1 for v in values if v > 0)}


def monitor_balance():
    """监控账号权益；拿不到返回 None。"""
    snap = monitor_snapshot()
    acc = snap and snap.get("account")
    return acc["balance"] if acc else None


def _backfilling(s):
    """会话是否还有按需补查合约后才能处理的回报（实时回报暂存中）。读取失败按「没有」处理。"""
    try:
        td = s.engine.get_gateway(GATEWAY_NAME).td_api
        with td._deferred_lock:
            return bool(td._deferred) or td._deferred_running
    except Exception:  # noqa: BLE001
        return False


def monitor_ready():
    """监控账号数据是否已加载完：权益已到、合约已就绪、当日历史委托 / 成交已回放完。

    返回 (ready, reason)。开始跟单前必须就绪，否则登录后回放的当日历史成交会被当作启动之后的新信号。"""
    s = _monitor_session
    if not s or s.closed or not monitor_connected():
        return False, "请先登录被监控账号"
    if not s.engine.get_all_accounts():
        return False, "被监控账号信息尚未加载完成，请稍后重试"
    if not s.contracts_ready:
        return False, "被监控账号合约信息加载中，请稍候再试"
    if not s.history_ready:
        return False, "监控账号当日成交记录加载中，请稍后再试"
    if _backfilling(s):
        return False, "被监控账号合约信息补查中，请稍候再试"
    return True, ""


def my_ready():
    """当前交易账号的合约信息是否已就绪（跟单下单前提）。返回 (ready, reason)。"""
    s = _session
    if not s or s.closed or not is_connected():
        return False, "当前交易账号未连接，无法跟单"
    if not s.contracts_ready:
        return False, "当前交易账号合约信息加载中，请稍候再试"
    return True, ""


def my_open_positions():
    """当前交易账号尚未平掉的持仓。返回 (positions, error)。

    positions 是 [{"symbol", "direction": "多"/"空", "volume"}]；error 非空表示【无法确认】持仓状态
    （未连接 / 持仓数据还没从柜台返回），此时 positions 为 None，调用方必须按「不确定」处理，不能当成空仓。"""
    s = _session
    if not s or s.closed or not is_connected():
        return None, "当前交易账号未连接，无法确认持仓"
    try:
        synced = s.engine.get_gateway(GATEWAY_NAME).position_synced
    except Exception:  # noqa: BLE001
        synced = False
    if not synced:
        return None, "当前交易账号持仓数据加载中，请稍候再试"
    return [{"symbol": p.symbol, "direction": p.direction.value, "volume": p.volume}
            for p in s.engine.get_all_positions() if p.volume], ""


def monitor_contract(vt_symbol):
    """监控会话里的合约信息（用来在主会话合约未就绪时兜底判断）。没有返回 None。"""
    s = _monitor_session
    return s.engine.get_contract(vt_symbol) if s else None


def logout():
    """关闭当前 CTP 会话（没有会话也安全）。"""
    global _session
    with _lock:
        _close_session(_session)
        _session = None
        _clear_guards()


def _clear_guards():
    """旧会话的止损止盈任务作废（它们依赖旧会话的委托 / 持仓）。"""
    try:
        from backend.core import order_guard
        order_guard.clear()
    except Exception as e:  # noqa: BLE001
        _safe_print(f"[CTP] 清理止损止盈任务出错: {e}")


def is_connected():
    s = _session
    if not s or s.closed:
        return False
    try:
        return bool(s.engine.get_gateway(GATEWAY_NAME).td_api.login_status)
    except Exception:  # noqa: BLE001
        return False


def current_user():
    """当前 CTP 会话对应的 (broker, username)，没有会话返回 None。"""
    s = _session
    return (s.broker, s.username) if s else None


def snapshot():
    """当前会话的资金、持仓快照；没有可用会话返回 None。"""
    s = _session
    if not s or not is_connected():
        return None

    accounts = s.engine.get_all_accounts()
    account = None
    if accounts:
        a = accounts[0]
        account = {
            "account": a.accountid,
            "balance": a.balance,
            "available": a.available,
            "frozen": a.frozen,
        }

    positions = []
    profit = 0.0
    for p in s.engine.get_all_positions():
        if not p.volume:
            continue
        profit += p.pnl
        positions.append({
            "symbol": p.symbol,
            "exchange": p.exchange.value,
            "direction": p.direction.value,
            "volume": p.volume,
            "yd_volume": p.yd_volume,
            "frozen": p.frozen,
            "price": p.price,
            "pnl": p.pnl,
        })

    return {
        "broker": s.broker,
        "username": s.username,
        "account": account,          # 首次资金回报到达前为 None
        "positions": positions,
        "position_profit": profit,   # 持仓盈亏合计
        "today_profit": _today_profit(s, profit),   # 今日盈亏（含已平仓部分、扣手续费）
    }


def _today_profit(s, fallback_position_profit):
    """今日盈亏 = 平仓盈亏 + 持仓盈亏 - 手续费，来自柜台资金回报（见 _FuturesOnlyTdApi.onRspQryTradingAccount）。

    以前只累加各持仓的 pnl：今天已经平掉的盈亏、全部平仓后的盈亏都算不进来，
    重新登录后（持仓的浮动盈亏被柜台按昨结算重算、已平仓部分丢失）就显示成 0。
    柜台还没回资金时退回到持仓盈亏合计。"""
    try:
        stats = s.engine.get_gateway(GATEWAY_NAME).today_stats
    except Exception:  # noqa: BLE001
        stats = None
    if not stats:
        return fallback_position_profit
    return round(stats["close_profit"] + stats["position_profit"] - stats["commission"], 2)


# ----------------------------------------------------------------------------
# 交易：合约、行情、限价下单、撤单、委托与成交
# ----------------------------------------------------------------------------

# 下单后等待柜台首次应答（拒单 / 排队）的时间（秒）
ORDER_ACK_WAIT = 1.5
# 价格校验的浮点容差
_EPS = 1e-6


def _ready_session():
    """返回可交易的会话；未登录 / 连接断开 / 合约未就绪时返回 (None, 原因)。"""
    s = _session
    if not s or not is_connected():
        return None, "未连接期货账户或连接已断开，请重新登录"
    if not s.contracts_ready:
        return None, "合约信息正在加载，请稍后几秒再试"
    return s, ""


def _contract_dict(c):
    return {
        "vt_symbol": c.vt_symbol,
        "symbol": c.symbol,
        "exchange": c.exchange.value,
        "name": c.name,
        "size": c.size,
        "pricetick": c.pricetick,
        "min_volume": c.min_volume,
        "max_volume": c.max_volume,
    }


def list_contracts():
    """返回当前账号可交易的期货合约列表。(contracts, error)"""
    s, err = _ready_session()
    if not s:
        return None, err

    from vnpy.trader.constant import Product
    items = [_contract_dict(c) for c in s.engine.get_all_contracts() if c.product == Product.FUTURES]
    # 先按品种前缀（字母部分）、再按合约代码排序，同一品种的不同月份排在一起
    items.sort(key=lambda c: (c["exchange"], "".join(ch for ch in c["symbol"] if ch.isalpha()), c["symbol"]))
    return items, ""


def _subscribe(s, contract):
    """订阅行情（同一合约只订阅一次）。会话已在关闭时直接跳过，避免调用已释放的 C++ 接口。"""
    if s.closed or contract.vt_symbol in s.subscribed:
        return
    from vnpy.trader.object import SubscribeRequest
    s.engine.subscribe(SubscribeRequest(symbol=contract.symbol, exchange=contract.exchange), GATEWAY_NAME)
    s.subscribed.add(contract.vt_symbol)


def get_quote(vt_symbol):
    """订阅并返回合约的最新行情。(quote, error)

    刚订阅时行情还没推送，quote 里的价格字段为 None，前端下一次轮询即可拿到。"""
    s, err = _ready_session()
    if not s:
        return None, err
    contract = s.engine.get_contract(vt_symbol)
    if not contract:
        return None, f"合约不存在：{vt_symbol}"

    _subscribe(s, contract)

    tick = s.engine.get_tick(vt_symbol)
    quote = {
        "vt_symbol": vt_symbol,
        "name": contract.name,
        "pricetick": contract.pricetick,
        "last_price": None, "bid_price": None, "ask_price": None,
        "limit_up": None, "limit_down": None, "pre_close": None, "time": None,
    }
    if tick:
        def pos(v):  # CTP 无效价格会被置 0，当作“没有”；同时把浮点误差（如 7187.400000000001）规整到最小变动价位
            return _round_to_tick(v, contract.pricetick) if v else None
        quote.update({
            "last_price": pos(tick.last_price),
            "bid_price": pos(tick.bid_price_1),
            "ask_price": pos(tick.ask_price_1),
            "limit_up": pos(tick.limit_up),
            "limit_down": pos(tick.limit_down),
            "pre_close": pos(tick.pre_close),
            "time": tick.datetime.strftime("%H:%M:%S") if tick.datetime else None,
        })
    return quote, ""


def _round_to_tick(price, tick):
    """把价格规整到最小变动价位的整数倍，并去掉浮点误差。

    CTP 推送的涨跌停价是按“昨结算价 × 比例”算出来的，常带 7187.400000000001 这样的尾巴；
    按最小变动价位四舍五入后，再按价位的小数位数取整，显示和后续比较都干净。"""
    if not tick or tick <= 0:
        return price
    n = round(price / tick)
    # 价位小数位数：0.2 -> 1，0.02 -> 2，1 -> 0，0.5 -> 1
    s = f"{tick:.10f}".rstrip("0").rstrip(".")
    decimals = len(s.split(".")[1]) if "." in s else 0
    return round(n * tick, decimals)


def _is_tick_multiple(price, tick):
    if not tick:
        return True
    n = round(price / tick)
    return abs(price - n * tick) < _EPS * max(1.0, abs(price))


def _wait_order_ack(s, vt_orderids, since):
    """等柜台对委托的首次应答；返回 (状态列表, 拒单原因)。"""
    from vnpy.trader.constant import Status
    deadline = time.time() + ORDER_ACK_WAIT
    while time.time() < deadline:
        orders = [s.engine.get_order(i) for i in vt_orderids]
        # 只要还有委托停在“提交中”就继续等；全部离开该状态即视为已应答
        if all(o and o.status != Status.SUBMITTING for o in orders):
            break
        time.sleep(0.1)

    orders = [s.engine.get_order(i) for i in vt_orderids]
    reason = ""
    msg, ts = s.last_error
    if ts >= since:
        reason = msg
    return orders, reason


def _check_order_params(s, contract, price, volume):
    """校验限价、手数。通过返回 (price, volume, "")；不通过返回 (None, None, 原因)。

    所有下单入口（普通限价单、反手的平仓 / 开仓）都必须走这里，不信任前端。"""
    import math
    try:
        price = float(price)
        raw_volume = float(volume)
    except (TypeError, ValueError):
        return None, None, "价格或手数格式不正确"
    # NaN / inf 会让后面的比较全部失效，必须先挡掉
    if not math.isfinite(price) or not math.isfinite(raw_volume):
        return None, None, "价格或手数格式不正确"
    # 手数必须本身就是整数：1.5 不能被悄悄截断成 1 手去下单
    if raw_volume != int(raw_volume):
        return None, None, "手数必须是整数"
    volume = int(raw_volume)

    if volume < max(1, int(contract.min_volume or 1)):
        return None, None, "手数必须是正整数"
    if contract.max_volume and volume > contract.max_volume:
        return None, None, f"单笔最大 {int(contract.max_volume)} 手"
    if price <= 0:
        return None, None, "限价必须大于 0"
    if not _is_tick_multiple(price, contract.pricetick):
        return None, None, f"价格必须是最小变动价位 {contract.pricetick:g} 的整数倍"

    # 涨跌停校验：拿得到就校验，拿不到（行情还没推送）不拦，交给柜台判断
    _subscribe(s, contract)
    tick = s.engine.get_tick(contract.vt_symbol)
    if tick:
        if tick.limit_up and price > tick.limit_up + _EPS:
            return None, None, f"价格高于涨停价 {tick.limit_up:g}"
        if tick.limit_down and price < tick.limit_down - _EPS:
            return None, None, f"价格低于跌停价 {tick.limit_down:g}"
    return price, volume, ""


ACTIONS = ("open_long", "open_short", "close_long", "close_short")


MAX_GUARD_TICKS = 100000


def _parse_guard_ticks(value, label):
    """止损 / 止盈跳数：空 / 0 表示不设；否则必须是正整数。返回 (跳数, 错误)。"""
    if value in (None, "", 0, "0"):
        return 0, ""
    try:
        f = float(value)
    except (TypeError, ValueError):
        return 0, f"{label}跳数格式不正确"
    if f != int(f) or f < 0 or f > MAX_GUARD_TICKS:
        return 0, f"{label}跳数必须是 1 ~ {MAX_GUARD_TICKS} 的整数"
    return int(f), ""


def send_limit_order(vt_symbol, action, price, volume, stop_loss_ticks=None, take_profit_ticks=None):
    """限价下单。action: open_long 买多开仓 / open_short 卖空开仓 / close_long 平多 / close_short 平空。

    stop_loss_ticks / take_profit_ticks：仅开仓单有效，开仓成交后按成交均价自动止损 / 止盈（见 order_guard）。
    返回 {"success", "message", "orders": [...]}。所有参数都在服务端重新校验，不信任前端。"""
    s, err = _ready_session()
    if not s:
        return _fail(err)

    contract = s.engine.get_contract(vt_symbol)
    if not contract:
        return _fail(f"合约不存在：{vt_symbol}")
    if action not in ACTIONS:
        return _fail("不支持的操作类型")

    stop_ticks, err = _parse_guard_ticks(stop_loss_ticks, "止损")
    if err:
        return _fail(err)
    profit_ticks, err = _parse_guard_ticks(take_profit_ticks, "止盈")
    if err:
        return _fail(err)
    guard = action.startswith("open") and (stop_ticks > 0 or profit_ticks > 0)

    price, volume, err = _check_order_params(s, contract, price, volume)
    if err:
        return _fail(err)
    res = _place(s, contract, action, price, volume)

    if guard and res.get("success") and res.get("vt_orderids"):
        from backend.core import order_guard
        order_guard.register(vt_symbol, contract.symbol, action, res["vt_orderids"],
                             contract.pricetick, stop_ticks, profit_ticks)
        res["message"] += f"；已设置自动止损 {stop_ticks or '-'} 跳 / 止盈 {profit_ticks or '-'} 跳"
        res["guard"] = True
    return res


def _place(s, contract, action, price, volume):
    """把已校验过的限价单发给柜台（平仓会按持仓拆成平今 / 平昨）。

    返回 {"success", "message", "orders", "vt_orderids"}；vt_orderids 是实际发出的委托号，反手要用。"""
    from vnpy.trader.constant import Direction, Offset, OrderType, Status
    from vnpy.trader.object import OrderRequest

    is_open = action.startswith("open")
    # 买多 / 平空 → 买入；卖空 / 平多 → 卖出
    direction = Direction.LONG if action in ("open_long", "close_short") else Direction.SHORT
    req = OrderRequest(
        symbol=contract.symbol, exchange=contract.exchange, direction=direction,
        type=OrderType.LIMIT, volume=volume, price=price,
        offset=Offset.OPEN if is_open else Offset.CLOSE,
        reference="futures-quantitative",
    )

    # ---- 平仓：上期所 / 能源中心要拆成平今 + 平昨，并按已冻结仓位计算可平量 ----
    converter = s.engine.get_converter(GATEWAY_NAME)
    if is_open:
        reqs = [req]
    else:
        if not converter:
            return _fail("没有可平的持仓")
        reqs = converter.convert_order_request(req, lock=False, net=False)
        if not reqs:
            side = "多单" if action == "close_long" else "空单"
            return _fail(f"可平{side}不足（可能已有挂单占用了仓位），请检查持仓和委托")

    since = time.time()
    vt_orderids = []
    for r in reqs:
        vt_orderid = s.engine.send_order(r, GATEWAY_NAME)
        if not vt_orderid:
            # 网关没发出去：已经发出的部分不撤，如实告诉用户
            break
        vt_orderids.append(vt_orderid)
        if converter:
            converter.update_order_request(r, vt_orderid)

    if not vt_orderids:
        return _fail(_last_error_since(s, since) or "委托发送失败")

    orders, reason = _wait_order_ack(s, vt_orderids, since)
    result = [_order_dict(o) for o in orders if o]
    partial = len(vt_orderids) < len(reqs)

    rejected = [o for o in orders if o and o.status == Status.REJECTED]
    if rejected and len(rejected) == len(orders):
        return {"success": False, "message": reason or "委托被柜台拒绝", "orders": result,
                "vt_orderids": vt_orderids, "partial": partial}

    msg = "委托已提交"
    if len(vt_orderids) > 1:
        msg = f"委托已提交（已自动拆分为 {len(vt_orderids)} 笔：平今 / 平昨）"
    if partial:
        msg += "；部分委托未能发出，请核对委托列表"
    return {"success": True, "message": msg, "orders": result,
            "vt_orderids": vt_orderids, "partial": partial}


def _last_error_since(s, since):
    msg, ts = s.last_error
    return msg if ts >= since else ""


_STATUS_TEXT = {
    "提交中": "提交中", "未成交": "未成交", "部分成交": "部分成交",
    "全部成交": "全部成交", "已撤销": "已撤销", "拒单": "已拒绝",
}


def _status_text(order):
    return _STATUS_TEXT.get(order.status.value, order.status.value)


def _order_dict(o):
    return {
        "vt_orderid": o.vt_orderid,
        "vt_symbol": o.vt_symbol,
        "symbol": o.symbol,
        "direction": o.direction.value if o.direction else "",
        "offset": o.offset.value if o.offset else "",
        "price": o.price,
        "volume": o.volume,
        "traded": o.traded,
        "status": _status_text(o),
        "active": o.is_active(),
        "time": o.datetime.strftime("%H:%M:%S") if o.datetime else "",
    }


# ----------------------------------------------------------------------------
# 反手：先平掉现有持仓，平仓【全部成交】后才反向开同样手数
#
# 为什么不一次把平仓和开仓都发出去：限价平仓可能迟迟不成交，而反向开仓若先成交，
# 账户就会同时持有多空双向仓位（多占一份保证金，也违背“反手”的意图）。
# 所以反手是一个有状态的任务：平仓成交才开仓；平仓被撤 / 被拒 / 只成交一部分就被撤，任务取消，不开仓。
# ----------------------------------------------------------------------------

REVERSE_WAITING = "waiting"      # 平仓已发出，等待全部成交
REVERSE_OPENED = "opened"        # 平仓已全部成交，反向开仓已发出
REVERSE_CANCELLED = "cancelled"  # 任务取消（平仓被撤 / 被拒 / 用户取消），没有开反向仓
REVERSE_FAILED = "failed"        # 平仓已成交，但反向开仓发送失败（需要用户手动处理）

_REVERSE_FINAL = (REVERSE_OPENED, REVERSE_CANCELLED, REVERSE_FAILED)


def _reverse_dict(t):
    return {k: t[k] for k in ("task_id", "vt_symbol", "symbol", "name", "from_side", "to_side", "volume",
                              "close_price", "open_price", "state", "message", "created", "open_orderids")}


def _advance_reverse_tasks(s, only_orderid=None):
    """检查等待中的反手任务：平仓全部成交 -> 触发开仓；有一笔被撤 / 被拒 -> 取消任务。

    事件线程（委托状态推送）和 HTTP 线程（刚发出平仓后补判一次，防止事件比任务登记还早到）都会调用，
    所以全程加锁，并且【先改状态、后开仓】，保证同一个任务绝不会触发两次开仓。
    only_orderid 不为空时只处理包含该委托的任务。"""
    from vnpy.trader.constant import Status
    todo = []

    with s.reverse_lock:
        for t in s.reverse_tasks.values():
            if t["state"] != REVERSE_WAITING or not t["close_orderids"]:
                continue
            if only_orderid and only_orderid not in t["close_orderids"]:
                continue

            orders = [s.engine.get_order(i) for i in t["close_orderids"]]
            if any(o is None for o in orders):
                continue
            closed = sum(o.traded for o in orders)

            if any(o.status in (Status.CANCELLED, Status.REJECTED) for o in orders):
                # 平仓有一笔没做成：不开反向仓，并把已平的手数如实告诉用户
                t["state"] = REVERSE_CANCELLED
                t["message"] = (f"平仓委托被撤销或拒绝，已取消反手，未开反向仓。"
                                f"已平 {closed:g} / {t['volume']} 手，请核对持仓。")
            elif all(o.status == Status.ALLTRADED for o in orders):
                t["state"] = REVERSE_OPENED
                t["message"] = "平仓已全部成交，正在发出反向开仓…"
                todo.append(t)

    for t in todo:
        # 不能在事件线程里下单：_place 会等柜台应答，而应答也要靠这个事件线程分发，会互相卡死
        threading.Thread(target=_run_reverse_open, args=(s, t), daemon=True).start()


def _on_order_event(s, event):
    """委托状态推送（运行在 vnpy 事件线程，不能阻塞）。"""
    _advance_reverse_tasks(s, only_orderid=event.data.vt_orderid)


def _run_reverse_open(s, t):
    contract = s.engine.get_contract(t["vt_symbol"])
    action = "open_long" if t["to_side"] == "多" else "open_short"
    if not contract:
        res = _fail("合约不存在")
    else:
        # 开仓价同样要过校验（行情可能在等平仓期间已经变化，比如价格已超出涨跌停）
        price, volume, err = _check_order_params(s, contract, t["open_price"], t["volume"])
        res = _fail(err) if err else _place(s, contract, action, price, volume)

    with s.reverse_lock:
        if res["success"]:
            t["open_orderids"] = res.get("vt_orderids", [])
            t["message"] = "平仓已成交，反向开仓委托已提交"
        else:
            t["state"] = REVERSE_FAILED
            t["message"] = f"平仓已全部成交，但反向开仓失败：{res['message']}。请手动开仓。"


def start_reverse(vt_symbol, from_side, close_price, open_price, volume):
    """反手：from_side 是现有持仓方向（'多' 或 '空'）。

    先按 close_price 平掉 volume 手；平仓全部成交后，按 open_price 反向开 volume 手。"""
    s, err = _ready_session()
    if not s:
        return _fail(err)

    contract = s.engine.get_contract(vt_symbol)
    if not contract:
        return _fail(f"合约不存在：{vt_symbol}")
    if from_side not in ("多", "空"):
        return _fail("反手方向不正确")

    # 两个价格、手数都先校验：不能平仓成功了才发现开仓价非法
    close_price, volume, err = _check_order_params(s, contract, close_price, volume)
    if err:
        return _fail(f"平仓价：{err}" if "价" in err else err)
    open_price, _, err = _check_order_params(s, contract, open_price, volume)
    if err:
        return _fail(f"开仓价：{err}" if "价" in err else err)

    # 同一合约、同一方向已有反手任务在等待时不允许重复发起（否则会重复平仓 / 重复开仓）
    with s.reverse_lock:
        for t in s.reverse_tasks.values():
            if t["state"] == REVERSE_WAITING and t["vt_symbol"] == vt_symbol and t["from_side"] == from_side:
                return _fail("该合约已有一笔反手在等待平仓成交，请先等待成交或取消")

    close_action = "close_long" if from_side == "多" else "close_short"
    to_side = "空" if from_side == "多" else "多"

    # 先登记任务、再发平仓：平仓若瞬间成交，事件可能比 _place 的返回还早到，
    # 那时任务必须已经存在，否则会漏掉触发
    task = {
        "task_id": f"R{int(time.time() * 1000)}",
        "vt_symbol": vt_symbol, "symbol": contract.symbol, "name": contract.name,
        "from_side": from_side, "to_side": to_side, "volume": volume,
        "close_price": close_price, "open_price": open_price,
        "state": REVERSE_WAITING, "message": "平仓已发出，等待全部成交后自动反向开仓",
        "created": time.strftime("%H:%M:%S"),
        "close_orderids": [], "open_orderids": [],
    }
    with s.reverse_lock:
        s.reverse_tasks[task["task_id"]] = task

    res = _place(s, contract, close_action, close_price, volume)
    if not res.get("vt_orderids"):
        with s.reverse_lock:
            s.reverse_tasks.pop(task["task_id"], None)
        return _fail(res["message"])

    with s.reverse_lock:
        task["close_orderids"] = res["vt_orderids"]
        if res.get("partial"):
            # 平仓只发出去一部分：数量对不上，任务无法保证“全部平掉才开仓”，直接取消更安全
            task["state"] = REVERSE_CANCELLED
            task["message"] = "平仓委托未能全部发出，已取消反手，未开反向仓。请核对委托和持仓。"
    if task["state"] == REVERSE_CANCELLED:
        return {"success": False, "message": task["message"], "task": _reverse_dict(task)}

    # 平仓可能在 close_orderids 登记之前就已成交 / 被拒（事件早到，当时没匹配上），这里补判一次
    _advance_reverse_tasks(s)

    if not res["success"]:
        # 平仓被柜台拒绝：上面的补判通常已经把任务置为取消并写了通用文案，这里改成带柜台真实原因的提示
        with s.reverse_lock:
            task["state"] = REVERSE_CANCELLED
            task["message"] = f"平仓被柜台拒绝，已取消反手，未开反向仓：{res['message']}"
        return {"success": False, "message": task["message"], "task": _reverse_dict(task)}

    return {"success": True, "message": "反手已发起：先平仓，全部成交后自动反向开仓",
            "task": _reverse_dict(task), "orders": res.get("orders", [])}


def cancel_reverse(task_id):
    """取消等待中的反手任务，并撤掉还没成交的平仓委托。已成交的平仓不会回滚。"""
    s, err = _ready_session()
    if not s:
        return _fail(err)
    with s.reverse_lock:
        t = s.reverse_tasks.get(task_id)
        if not t:
            return _fail("反手任务不存在")
        if t["state"] != REVERSE_WAITING:
            return _fail("该反手任务已结束，无法取消")
        # 先改状态：之后即使平仓恰好全部成交，也不会再触发开仓
        t["state"] = REVERSE_CANCELLED
        t["message"] = "已手动取消反手，未开反向仓"
        close_orderids = list(t["close_orderids"])

    for vt_orderid in close_orderids:
        o = s.engine.get_order(vt_orderid)
        if o and o.is_active():
            s.engine.cancel_order(o.create_cancel_request(), GATEWAY_NAME)
    return {"success": True, "message": "已取消反手，并已撤销未成交的平仓委托（已成交的部分不会回滚）"}


def list_reverse_tasks():
    s = _session
    if not s:
        return []
    with s.reverse_lock:
        tasks = sorted(s.reverse_tasks.values(), key=lambda t: t["task_id"], reverse=True)
        return [_reverse_dict(t) for t in tasks]


def list_positions():
    """当前会话的持仓列表。(positions, error)

    浮动盈亏 = (最新价 - 开仓均价) × 手数 × 合约乘数，空单取反；拿不到最新价时回落到 CTP 的持仓盈亏（按昨结算价算）。"""
    s = _session
    if not s or not is_connected():
        return None, "未连接期货账户或连接已断开"

    from vnpy.trader.constant import Direction
    items = []
    for p in s.engine.get_all_positions():
        if not p.volume:
            continue
        contract = s.engine.get_contract(p.vt_symbol)
        tick = s.engine.get_tick(p.vt_symbol)
        last = tick.last_price if tick and tick.last_price else None
        size = contract.size if contract else 0

        pnl, pnl_source = p.pnl, "ctp"
        if last and size and p.price:
            sign = 1 if p.direction == Direction.LONG else -1
            pnl, pnl_source = (last - p.price) * p.volume * size * sign, "live"

        yd = min(p.yd_volume or 0, p.volume)
        items.append({
            "vt_symbol": p.vt_symbol,
            "symbol": p.symbol,
            "name": contract.name if contract else p.symbol,
            "exchange": p.exchange.value,
            "direction": p.direction.value,        # 多 / 空
            "volume": p.volume,
            "yd_volume": yd,
            "td_volume": p.volume - yd,
            "frozen": p.frozen,
            "available": max(p.volume - p.frozen, 0),
            "price": p.price,                      # 开仓均价
            "last_price": last,
            "pnl": pnl,
            "pnl_source": pnl_source,              # live=按最新价实时算；ctp=柜台的持仓盈亏
        })
        # 持仓合约要有行情才能算实时盈亏
        if contract:
            _subscribe(s, contract)
    items.sort(key=lambda x: (x["symbol"], x["direction"]))
    return items, ""


def _trade_dict(t):
    return {
        "vt_tradeid": t.vt_tradeid,
        "vt_orderid": t.vt_orderid,
        "vt_symbol": t.vt_symbol,
        "symbol": t.symbol,
        "direction": t.direction.value if t.direction else "",
        "offset": t.offset.value if t.offset else "",
        "price": t.price,
        "volume": t.volume,
        "time": t.datetime.strftime("%H:%M:%S") if t.datetime else "",
    }


def _close_pnls(s, trades):
    """按时间顺序重放成交，先进先出配对开平仓，返回 {vt_tradeid: 平仓盈亏}（只含平仓成交）。

    CTP 的成交回报不带平仓盈亏，这里用当日成交自行估算：
    平多 = (平仓价 - 开仓价) × 手数 × 合约乘数；平空 = (开仓价 - 平仓价) × 手数 × 合约乘数。
    当日成交里没有对应开仓的部分（平的是昨仓）没有开仓价可用，用持仓均价无从还原，
    这部分取不到盈亏，该笔返回 None，由前端显示 --。"""
    from vnpy.trader.constant import Direction, Offset
    result = {}
    books = {}   # (vt_symbol, 持仓方向) -> [[开仓价, 剩余手数], ...]
    for t in sorted(trades, key=lambda x: (x.datetime.timestamp() if x.datetime else 0)):
        if t.offset == Offset.OPEN:
            books.setdefault((t.vt_symbol, t.direction), []).append([t.price, t.volume])
            continue
        if t.offset == Offset.NONE:
            continue
        # 买入平空 -> 被平的是空头持仓；卖出平多 -> 被平的是多头持仓
        held = Direction.SHORT if t.direction == Direction.LONG else Direction.LONG
        contract = s.engine.get_contract(t.vt_symbol)
        size = contract.size if contract else 0
        queue = books.get((t.vt_symbol, held), [])
        left, pnl, matched = t.volume, 0.0, 0.0
        while left > 0 and queue:
            open_price, open_vol = queue[0]
            take = min(left, open_vol)
            diff = (t.price - open_price) if held == Direction.LONG else (open_price - t.price)
            pnl += diff * take * size
            matched += take
            left -= take
            if take >= open_vol:
                queue.pop(0)
            else:
                queue[0][1] = open_vol - take
        # 没配满（含昨仓）或拿不到合约乘数：算不出完整盈亏
        result[t.vt_tradeid] = round(pnl, 2) if (size and not left) else None
    return result


def list_trades():
    """当前会话的成交明细，最新的在前。(trades, error)

    每笔成交带 close_pnl：平仓成交为估算的平仓盈亏，开仓成交 / 算不出来的为 None。
    每笔成交带 fee：CTP 成交回报不含手续费（要按柜台费率另行查询估算，暂未接入），目前恒为 None。"""
    s = _session
    if not s or not is_connected():
        return None, "未连接期货账户或连接已断开"
    trades = s.engine.get_all_trades()
    pnls = _close_pnls(s, trades)
    trades.sort(key=lambda t: (t.datetime.timestamp() if t.datetime else 0), reverse=True)
    items = []
    for t in trades:
        d = _trade_dict(t)
        d["close_pnl"] = pnls.get(t.vt_tradeid)
        d["fee"] = None
        items.append(d)
    return items, ""


def list_orders():
    """当前会话的委托列表，最新的在前。(orders, error)"""
    s = _session
    if not s or not is_connected():
        return None, "未连接期货账户或连接已断开"
    orders = s.engine.get_all_orders()
    # 没有时间戳的委托（刚发出、柜台还没回报）是最新的，排最前；其余按委托时间倒序
    orders.sort(key=lambda o: (o.datetime.timestamp() if o.datetime else float("inf")), reverse=True)
    return [_order_dict(o) for o in orders], ""


def cancel_order(vt_orderid):
    """撤销一笔委托。"""
    from vnpy.trader.constant import Status
    s, err = _ready_session()
    if not s:
        return _fail(err)

    order = s.engine.get_order(vt_orderid)
    if not order:
        return _fail("委托不存在")
    if not order.is_active():
        return _fail(f"该委托状态为「{_status_text(order)}」，无法撤销")

    since = time.time()
    s.engine.cancel_order(order.create_cancel_request(), GATEWAY_NAME)

    deadline = time.time() + ORDER_ACK_WAIT
    while time.time() < deadline:
        cur = s.engine.get_order(vt_orderid)
        if cur and not cur.is_active():
            return {"success": True, "message": "撤单成功"}
        if _last_error_since(s, since):
            return _fail(_last_error_since(s, since))
        time.sleep(0.1)
    return {"success": True, "message": "撤单请求已发送，请稍后在委托列表确认"}


# ----------------------------------------------------------------------------
# 跟单专用的主会话查询（只读辅助，下单仍走 send_limit_order / _place）
# ----------------------------------------------------------------------------

def my_balance():
    """主账号权益；拿不到返回 None。"""
    s = _session
    if not s or s.closed or not is_connected():
        return None
    accounts = s.engine.get_all_accounts()
    return accounts[0].balance if accounts else None


def my_contract(vt_symbol):
    """主会话中的合约信息（含 size / pricetick / min_volume / max_volume）；没有返回 None。"""
    s = _session
    if not s or not s.contracts_ready:
        return None
    return s.engine.get_contract(vt_symbol)


def my_position_volume(vt_symbol, side):
    """主账号某合约某方向（'多' / '空'）的持仓手数。"""
    s = _session
    if not s or not is_connected():
        return 0
    from vnpy.trader.constant import Direction
    want = Direction.LONG if side == "多" else Direction.SHORT
    return sum(p.volume for p in s.engine.get_all_positions()
               if p.vt_symbol == vt_symbol and p.direction == want)


def my_available_close(vt_symbol, side):
    """主账号某合约某方向可平手数（扣除已被挂单冻结的）。"""
    s = _session
    if not s or not is_connected():
        return 0
    from vnpy.trader.constant import Direction
    want = Direction.LONG if side == "多" else Direction.SHORT
    return sum(max(p.volume - p.frozen, 0) for p in s.engine.get_all_positions()
               if p.vt_symbol == vt_symbol and p.direction == want)


def my_order(vt_orderid):
    """主会话委托的当前快照 dict；不存在返回 None。"""
    s = _session
    if not s:
        return None
    o = s.engine.get_order(vt_orderid)
    return _order_dict(o) if o else None


def my_cancel(vt_orderid):
    """撤销主会话的一笔委托（不阻塞等待应答）。返回是否发出了撤单请求。"""
    s = _session
    if not s:
        return False
    o = s.engine.get_order(vt_orderid)
    if not o or not o.is_active():
        return False
    s.engine.cancel_order(o.create_cancel_request(), GATEWAY_NAME)
    return True


def my_close_pnl(vt_orderids):
    """主会话里这些委托（平仓单）的估算平仓盈亏。算不出来（昨仓无开仓价 / 没成交 / 没会话）返回 None。

    算法与成交明细一致（_close_pnls：当日成交先进先出配对）。多笔成交只要有一笔算不出来，整体就算不出来，
    宁可显示 -，也不给一个缺了一部分的盈亏数。"""
    s = _session
    if not s or s.closed:
        return None
    ids = set(vt_orderids)
    trades = s.engine.get_all_trades()
    mine = [t for t in trades if t.vt_orderid in ids and t.volume]
    if not mine:
        return None
    pnls = _close_pnls(s, trades)
    vals = [pnls.get(t.vt_tradeid) for t in mine]
    if any(v is None for v in vals):
        return None
    return round(sum(vals), 2)


def my_fill_avg(vt_orderids):
    """主会话里这些委托的真实成交均价。返回 (均价, 成交手数)；没有成交返回 (None, 0)。"""
    s = _session
    if not s:
        return None, 0
    ids = set(vt_orderids)
    vol = 0
    amount = 0.0
    for t in s.engine.get_all_trades():
        if t.vt_orderid in ids and t.volume:
            vol += t.volume
            amount += t.price * t.volume
    if vol <= 0:
        return None, 0
    return amount / vol, vol


def last_price(vt_symbol):
    """主会话中合约的最新价（供止损止盈任务盯盘）。返回 (price, error)；拿不到返回 (None, 原因)。"""
    quote, err = get_quote(vt_symbol)
    if quote is None:
        return None, err
    price = quote.get("last_price")
    if not price:
        return None, "行情尚未到达"
    return price, ""


def follow_price(vt_symbol, action, mode):
    """跟单价格。mode: counter 对手价 / last 最新价 / market 涨跌停模拟市价。

    返回 (price, error)。价格已规整到最小变动价位。拿不到行情时返回 (None, 原因)，
    调用方据此放弃本次跟单——绝不能拿一个猜的价格去下真实委托。"""
    quote, err = get_quote(vt_symbol)
    if quote is None:
        return None, err
    is_buy = action in ("open_long", "close_short")
    if mode == "counter":
        price = quote["ask_price"] if is_buy else quote["bid_price"]
    elif mode == "last":
        price = quote["last_price"]
    elif mode == "market":
        price = quote["limit_up"] if is_buy else quote["limit_down"]
    else:
        return None, f"不支持的价格模式：{mode}"
    if not price:
        return None, "行情尚未到达，无法确定下单价格"
    return price, ""


atexit.register(logout)
atexit.register(monitor_logout)
