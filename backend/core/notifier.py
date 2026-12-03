"""异常提醒：跟单过程中掉线 / 异常 / 退出时发短信，并向外部心跳服务定时上报（进程死亡兜底）。

两层机制（缺一不可）：
  1. 本机主动短信：监控 / 交易账号掉线、跟单被自动暂停、处理信号出异常、跟单被停止、后端正常退出时，
     由本进程直接调云短信接口发出。本机断网时发不出去，会在联网后补发（见 _flush_pending）。
  2. 外部心跳（dead man's switch）：跟单运行期间每隔一段时间向一个外部 URL（如 Healthchecks.io 的 ping 地址）
     GET 一次。进程崩溃 / 桌面壳被强杀 / 断网 / 关机时本进程什么都做不了，
     靠外部服务「超时没收到心跳」来通知你（它自己的通知渠道里可以配短信 / 微信 / 邮件）。
     用户主动停止跟单时本模块停止上报；外部服务随后会因「没收到心跳」告警，这是预期内的（见 stop_heartbeat 说明）。

短信通道：阿里云 Dysmsapi（ACS3-HMAC-SHA256）/ 腾讯云 SMS（TC3-HMAC-SHA256）。
签名都用标准库实现，不引入云厂商 SDK（体积大，PyInstaller 打包也容易缺文件）。

安全：
  * AccessKey Secret 用 Windows DPAPI 加密后存进 credentials.db（槽位 sms），和登录密码同等保护，
    不进 settings.db，所以不会被「数据备份」导出，也不会通过任何接口回传明文。
  * 非敏感配置（通道、签名、模板、手机号、心跳 URL 等）存 settings.db。
  * 发短信失败只记日志，绝不能影响跟单本身。
  * 限流：同一类事件冷却期内不重复发，防止断线重连抖动一晚上发几十条。
"""
import base64
import hashlib
import hmac
import json
import threading
import time
import uuid
from datetime import datetime, timezone
from urllib import error as urlerror
from urllib import parse, request

from backend.core import credential_store, settings_store

KEY_NOTIFY_CONFIG = "notify.config"          # settings.db：非敏感配置（不开放给通用设置接口）
CRED_SLOT = "sms"                            # credentials.db 槽位：存 AccessKey Secret（DPAPI 加密）
CRED_BROKER = "sms"                          # credentials 表需要 broker / username 做主键，这里固定
CRED_USER = "secret"

PROVIDER_ALIYUN = "aliyun"
PROVIDER_TENCENT = "tencent"
PROVIDERS = (PROVIDER_ALIYUN, PROVIDER_TENCENT)

HTTP_TIMEOUT = 10.0                          # 秒。短信接口超时建议 >= 1s，这里留足
COOLDOWN_SECONDS = 600                       # 同一类事件的最短重复间隔（10 分钟）
HEARTBEAT_MIN_INTERVAL = 30                  # 心跳间隔下限 / 上限 / 默认（秒）
HEARTBEAT_MAX_INTERVAL = 3600
HEARTBEAT_DEFAULT_INTERVAL = 60
PENDING_MAX = 20                             # 断网期间最多缓存多少条待补发
PENDING_MAX_AGE = 6 * 3600                   # 待补发的短信超过 6 小时就不再发（过期的提醒没有意义）

# 事件类型：决定冷却分组。同一事件 key 在冷却期内只发一次
EV_MONITOR_DOWN = "monitor_down"
EV_TRADE_DOWN = "trade_down"
EV_PAUSED = "paused"
EV_ERROR = "error"
EV_STOPPED = "stopped"
EV_EXIT = "exit"
EV_TEST = "test"

DEFAULTS = {
    "enabled": False,                        # 总开关
    "provider": PROVIDER_ALIYUN,
    "phones": [],                            # 接收号码，11 位国内手机号
    "access_key_id": "",                     # 阿里云 AccessKey ID / 腾讯云 SecretId（不算机密，但一起配置）
    # 阿里云
    "aliyun_sign_name": "",
    "aliyun_template_code": "",
    # 腾讯云
    "tencent_sdk_app_id": "",
    "tencent_sign_name": "",
    "tencent_template_id": "",
    "tencent_region": "ap-guangzhou",
    # 短信模板变量：模板里只需要【一个】变量，内容放事件摘要（国内模板变量有长度 / 内容限制，必须简短、不含 URL）
    # 外部心跳
    "heartbeat_url": "",
    "heartbeat_interval": HEARTBEAT_DEFAULT_INTERVAL,
}

_lock = threading.RLock()
_last_sent = {}                              # 事件 key -> 上次发出时间戳（冷却用）
_pending = []                                # 断网时缓存的 (ts, event, text)，联网后补发
_hb_thread = None
_hb_stop = None


# ----------------------------------------------------------------------------
# 配置：非敏感项 -> settings.db；Secret -> credentials.db（DPAPI）
# ----------------------------------------------------------------------------

def _clean_phones(value):
    if isinstance(value, str):
        value = value.replace("，", ",").replace(";", ",").replace(" ", ",").split(",")
    out = []
    for p in value or []:
        p = str(p).strip()
        if p.startswith("+86"):
            p = p[3:]
        if p and p not in out:
            out.append(p)
    return out


def validate_config(raw):
    """校验并规整配置（不含 Secret）。返回 (config, error)。不信任前端。"""
    if not isinstance(raw, dict):
        return None, "配置格式不正确"
    cfg = dict(DEFAULTS)
    cfg["phones"] = []
    try:
        cfg["enabled"] = bool(raw.get("enabled", False))
        provider = str(raw.get("provider", DEFAULTS["provider"]))
        if provider not in PROVIDERS:
            raise ValueError("短信通道必须是 aliyun 或 tencent")
        cfg["provider"] = provider
        phones = _clean_phones(raw.get("phones", []))
        for p in phones:
            if not (p.isdigit() and len(p) == 11 and p.startswith("1")):
                raise ValueError(f"手机号格式不正确：{p}（仅支持 11 位国内手机号）")
        if len(phones) > 5:
            raise ValueError("接收手机号最多 5 个")
        cfg["phones"] = phones
        for key in ("access_key_id", "aliyun_sign_name", "aliyun_template_code", "tencent_sdk_app_id",
                    "tencent_sign_name", "tencent_template_id", "tencent_region"):
            v = str(raw.get(key, DEFAULTS[key]) or "").strip()
            if len(v) > 200:
                raise ValueError(f"{key} 过长")
            cfg[key] = v
        hb = str(raw.get("heartbeat_url", "") or "").strip()
        if hb:
            u = parse.urlparse(hb)
            if u.scheme not in ("http", "https") or not u.netloc:
                raise ValueError("心跳地址必须是 http(s) 链接")
            if len(hb) > 500:
                raise ValueError("心跳地址过长")
        cfg["heartbeat_url"] = hb
        try:
            iv = int(raw.get("heartbeat_interval", HEARTBEAT_DEFAULT_INTERVAL))
        except (TypeError, ValueError):
            raise ValueError("心跳间隔必须是整数（秒）")
        if not HEARTBEAT_MIN_INTERVAL <= iv <= HEARTBEAT_MAX_INTERVAL:
            raise ValueError(f"心跳间隔需在 {HEARTBEAT_MIN_INTERVAL} ~ {HEARTBEAT_MAX_INTERVAL} 秒之间")
        cfg["heartbeat_interval"] = iv
    except ValueError as e:
        return None, str(e)
    return cfg, ""


def load_config():
    """读取已保存的配置（已校验、补齐默认值）。没有 / 损坏返回默认配置。"""
    raw = settings_store.get(KEY_NOTIFY_CONFIG)
    cfg, err = validate_config(raw) if isinstance(raw, dict) else (None, "")
    if cfg is None:
        cfg = dict(DEFAULTS)
        cfg["phones"] = []
    return cfg


def save_config(raw, secret=None):
    """保存配置。secret：None = 不改；"" = 清除；其它 = 新的 AccessKey Secret。返回 (ok, error)。"""
    cfg, err = validate_config(raw)
    if err:
        return False, err
    if secret is not None:
        if secret == "":
            credential_store.remove(CRED_BROKER, CRED_USER, slot=CRED_SLOT)
        elif not credential_store.save(CRED_BROKER, CRED_USER, secret, slot=CRED_SLOT):
            return False, "密钥保存失败（需要 Windows 系统才能加密保存）"
    if not settings_store.set(KEY_NOTIFY_CONFIG, cfg):
        return False, "保存提醒配置失败，请检查数据目录的磁盘空间和权限"
    return True, ""


def _load_secret():
    rec = credential_store.load(slot=CRED_SLOT)
    return rec["password"] if rec and rec.get("password") else ""


def public_config():
    """给前端展示的配置：不含 Secret 明文，只告诉前端「是否已设置」。"""
    cfg = load_config()
    cfg["secret_set"] = bool(_load_secret())
    return cfg


def sms_ready(cfg=None):
    """短信是否已配置完整（开关、手机号、密钥、通道必填项都齐）。返回 (ready, 缺什么)。"""
    cfg = cfg or load_config()
    if not cfg["enabled"]:
        return False, "提醒未开启"
    if not cfg["phones"]:
        return False, "未填写接收手机号"
    if not cfg["access_key_id"] or not _load_secret():
        return False, "未填写 AccessKey"
    if cfg["provider"] == PROVIDER_ALIYUN:
        if not cfg["aliyun_sign_name"] or not cfg["aliyun_template_code"]:
            return False, "未填写阿里云短信签名 / 模板 Code"
    else:
        if not (cfg["tencent_sdk_app_id"] and cfg["tencent_sign_name"] and cfg["tencent_template_id"]):
            return False, "未填写腾讯云 SdkAppId / 签名 / 模板 ID"
    return True, ""


# ----------------------------------------------------------------------------
# 云短信：签名 + 发送
# ----------------------------------------------------------------------------

def _sha256_hex(data):
    return hashlib.sha256(data).hexdigest()


def _hmac_sha256(key, msg):
    return hmac.new(key, msg.encode("utf-8"), hashlib.sha256).digest()


def _pct(s):
    """RFC3986 编码（阿里云规则：空格 %20、* -> %2A、~ 不编码）。"""
    return parse.quote(str(s), safe="-_.~")


def aliyun_build_request(cfg, secret, phones, text, now=None, nonce=None):
    """构造阿里云 SendSms（RPC，V3 签名 ACS3-HMAC-SHA256）请求。返回 (url, headers, body_bytes)。

    纯函数：时间和随机数可注入，方便用官方文档的固定示例核对签名。"""
    host = "dysmsapi.aliyuncs.com"
    now = now or datetime.now(timezone.utc)
    params = {
        "PhoneNumbers": ",".join(phones),
        "SignName": cfg["aliyun_sign_name"],
        "TemplateCode": cfg["aliyun_template_code"],
        "TemplateParam": json.dumps({"msg": text}, ensure_ascii=False, separators=(",", ":")),
    }
    query = "&".join(f"{_pct(k)}={_pct(v)}" for k, v in sorted(params.items()))
    body = b""
    headers = {
        "host": host,
        "x-acs-action": "SendSms",
        "x-acs-version": "2017-05-25",
        "x-acs-date": now.strftime("%Y-%m-%dT%H:%M:%SZ"),
        "x-acs-signature-nonce": nonce or uuid.uuid4().hex,
        "x-acs-content-sha256": _sha256_hex(body),
    }
    signed = sorted(headers)
    canonical_headers = "".join(f"{k}:{headers[k].strip()}\n" for k in signed)
    signed_headers = ";".join(signed)
    canonical_request = "\n".join(["POST", "/", query, canonical_headers, signed_headers, headers["x-acs-content-sha256"]])
    string_to_sign = "ACS3-HMAC-SHA256\n" + _sha256_hex(canonical_request.encode("utf-8"))
    signature = hmac.new(secret.encode("utf-8"), string_to_sign.encode("utf-8"), hashlib.sha256).hexdigest()
    headers["Authorization"] = (f"ACS3-HMAC-SHA256 Credential={cfg['access_key_id']},"
                                f"SignedHeaders={signed_headers},Signature={signature}")
    return f"https://{host}/?{query}", headers, body


def tencent_build_request(cfg, secret, phones, text, now=None):
    """构造腾讯云 SMS SendSms（2021-01-11，TC3-HMAC-SHA256）请求。返回 (url, headers, body_bytes)。"""
    host = "sms.tencentcloudapi.com"
    service = "sms"
    now_ts = int(now.timestamp()) if now else int(time.time())
    date = datetime.fromtimestamp(now_ts, timezone.utc).strftime("%Y-%m-%d")
    payload = json.dumps({
        "PhoneNumberSet": [f"+86{p}" for p in phones],
        "SmsSdkAppId": cfg["tencent_sdk_app_id"],
        "SignName": cfg["tencent_sign_name"],
        "TemplateId": cfg["tencent_template_id"],
        "TemplateParamSet": [text],
    }, ensure_ascii=False, separators=(",", ":")).encode("utf-8")

    content_type = "application/json; charset=utf-8"
    canonical_headers = f"content-type:{content_type}\nhost:{host}\nx-tc-action:sendsms\n"
    signed_headers = "content-type;host;x-tc-action"
    canonical_request = "\n".join(["POST", "/", "", canonical_headers, signed_headers, _sha256_hex(payload)])
    scope = f"{date}/{service}/tc3_request"
    string_to_sign = "\n".join(["TC3-HMAC-SHA256", str(now_ts), scope, _sha256_hex(canonical_request.encode("utf-8"))])
    k_date = _hmac_sha256(("TC3" + secret).encode("utf-8"), date)
    k_service = hmac.new(k_date, service.encode("utf-8"), hashlib.sha256).digest()
    k_signing = hmac.new(k_service, b"tc3_request", hashlib.sha256).digest()
    signature = hmac.new(k_signing, string_to_sign.encode("utf-8"), hashlib.sha256).hexdigest()
    headers = {
        "Authorization": (f"TC3-HMAC-SHA256 Credential={cfg['access_key_id']}/{scope}, "
                          f"SignedHeaders={signed_headers}, Signature={signature}"),
        "Content-Type": content_type,
        "Host": host,
        "X-TC-Action": "SendSms",
        "X-TC-Timestamp": str(now_ts),
        "X-TC-Version": "2021-01-11",
        "X-TC-Region": cfg["tencent_region"] or "ap-guangzhou",
    }
    return f"https://{host}/", headers, payload


def _http(url, headers, body, method="POST"):
    """发一次 HTTP 请求，返回 (status, text)。网络错误向上抛 OSError（调用方据此判断「没联网」）。"""
    req = request.Request(url, data=body if method == "POST" else None, headers=headers, method=method)
    try:
        with request.urlopen(req, timeout=HTTP_TIMEOUT) as resp:
            return resp.status, resp.read().decode("utf-8", "replace")
    except urlerror.HTTPError as e:      # 服务端返回了 4xx / 5xx：是「联网了但被拒」，不是断网
        return e.code, e.read().decode("utf-8", "replace")


class NetworkError(Exception):
    """没连上云服务（断网 / DNS / 超时）：与「连上了但被拒」区分，前者值得稍后补发。"""


def send_sms_raw(cfg, secret, text):
    """真正发一条短信（不做冷却 / 缓存）。返回 (ok, 说明)。网络不通抛 NetworkError。"""
    phones = cfg["phones"]
    try:
        if cfg["provider"] == PROVIDER_ALIYUN:
            url, headers, body = aliyun_build_request(cfg, secret, phones, text)
            status, resp = _http(url, headers, body)
            try:
                data = json.loads(resp)
            except ValueError:
                return False, f"阿里云返回无法解析（HTTP {status}）"
            if data.get("Code") == "OK":
                return True, "已发送"
            return False, f"阿里云：{data.get('Code')} {data.get('Message', '')}".strip()
        url, headers, body = tencent_build_request(cfg, secret, phones, text)
        status, resp = _http(url, headers, body)
        try:
            data = json.loads(resp)["Response"]
        except (ValueError, KeyError):
            return False, f"腾讯云返回无法解析（HTTP {status}）"
        if "Error" in data:
            return False, f"腾讯云：{data['Error'].get('Code')} {data['Error'].get('Message', '')}".strip()
        bad = [s for s in data.get("SendStatusSet", []) if str(s.get("Code", "")).lower() != "ok"]
        if bad:
            return False, f"腾讯云：{bad[0].get('Code')} {bad[0].get('Message', '')}".strip()
        return True, "已发送"
    except OSError as e:                  # URLError / socket.timeout / ConnectionError 都是 OSError 子类
        raise NetworkError(str(e)) from e


# ----------------------------------------------------------------------------
# 对外：发提醒（冷却 + 断网补发）
# ----------------------------------------------------------------------------

def _format(event_text):
    """短信正文：模板只有一个变量，内容要短（国内模板变量默认有长度限制）、不含 URL。"""
    stamp = time.strftime("%m-%d %H:%M")
    return f"{event_text}({stamp})"[:60]


def alert(event, text, key=None, force=False):
    """发一条异常提醒（异步，不阻塞调用方）。

    event：事件类型（EV_*），key：冷却分组（默认同 event）。force=True 跳过冷却（测试按钮用）。
    永远不抛异常、不阻塞跟单线程。返回是否「已受理」（False = 未开启 / 冷却中 / 配置不全）。"""
    try:
        cfg = load_config()
        ready, _why = sms_ready(cfg)
        if not ready:
            return False
        k = key or event
        now = time.time()
        with _lock:
            if not force and now - _last_sent.get(k, 0) < COOLDOWN_SECONDS:
                return False
            _last_sent[k] = now
        threading.Thread(target=_deliver, args=(event, _format(text)), daemon=True, name="notify-sms").start()
        return True
    except Exception as e:  # noqa: BLE001  提醒失败不能影响跟单
        print(f"[Notify] 提醒受理失败: {type(e).__name__}: {e}")
        return False


def alert_sync(event, text, key=None, force=False, timeout=5.0):
    """同步版：进程即将退出时用（异步线程来不及发）。最多等 timeout 秒。"""
    try:
        cfg = load_config()
        if not sms_ready(cfg)[0]:
            return False
        k = key or event
        now = time.time()
        with _lock:
            if not force and now - _last_sent.get(k, 0) < COOLDOWN_SECONDS:
                return False
            _last_sent[k] = now
        t = threading.Thread(target=_deliver, args=(event, _format(text)), daemon=True, name="notify-sms-sync")
        t.start()
        t.join(timeout)
        return True
    except Exception as e:  # noqa: BLE001
        print(f"[Notify] 同步提醒失败: {type(e).__name__}: {e}")
        return False


def _deliver(event, text):
    cfg = load_config()
    secret = _load_secret()
    try:
        ok, msg = send_sms_raw(cfg, secret, text)
        print(f"[Notify] 短信 {'已发送' if ok else '发送失败'}（{event}）：{msg}")
        if ok:
            _flush_pending(cfg, secret)           # 能发出去说明网络已恢复：顺带补发之前缓存的
    except NetworkError as e:
        print(f"[Notify] 网络不通，短信暂存待补发（{event}）：{e}")
        with _lock:
            _pending.append((time.time(), event, text))
            del _pending[:-PENDING_MAX]
    except Exception as e:  # noqa: BLE001
        print(f"[Notify] 短信发送异常（{event}）：{type(e).__name__}: {e}")


def _flush_pending(cfg, secret):
    with _lock:
        items, _pending[:] = list(_pending), []
    cutoff = time.time() - PENDING_MAX_AGE
    for ts, event, text in items:
        if ts < cutoff:
            continue
        late = time.strftime("%H:%M", time.localtime(ts))
        try:
            send_sms_raw(cfg, secret, f"[补发{late}]{text}"[:60])
        except NetworkError:
            with _lock:
                _pending.append((ts, event, text))
            return
        except Exception as e:  # noqa: BLE001
            print(f"[Notify] 补发异常: {e}")


def retry_pending():
    """定时调用（心跳线程里）：有待补发的短信且网络恢复时发出去。"""
    with _lock:
        if not _pending:
            return
    try:
        cfg = load_config()
        if sms_ready(cfg)[0]:
            _flush_pending(cfg, _load_secret())
    except Exception as e:  # noqa: BLE001
        print(f"[Notify] 补发检查异常: {e}")


def send_test(text="测试提醒：短信通道配置正常"):
    """「发送测试短信」按钮：同步发，返回 (ok, 说明)，跳过冷却，把真实失败原因带回界面。"""
    cfg = load_config()
    ready, why = sms_ready(cfg)
    if not ready:
        return False, why
    try:
        return send_sms_raw(cfg, _load_secret(), _format(text))
    except NetworkError as e:
        return False, f"网络不通，无法连接短信服务：{e}"


_exit_notified = False


def notify_exit(reason, running):
    """后端即将退出：跟单在运行（running=True）就同步发一条短信，且整个进程生命周期只发一次。

    atexit / 信号处理 / 桌面壳的 shutdown-notice 都会调到这里，用模块级标志去重。"""
    global _exit_notified
    with _lock:
        if _exit_notified:
            return False
        _exit_notified = True
    if not running:
        return False
    return alert_sync(EV_EXIT, f"量化后端已退出:{reason},跟单中断请核对持仓", force=True)


# ----------------------------------------------------------------------------
# 外部心跳（进程死亡兜底）
# ----------------------------------------------------------------------------

def heartbeat_ping(suffix="", force=False):
    """向心跳地址发一次 GET。suffix 用于 Healthchecks.io 风格的 /start、/fail。返回是否成功（失败只打印）。
    force=True：不看总开关（「测试」按钮用，开关没打开时也能验证地址是否可达）。"""
    cfg = load_config()
    url = cfg["heartbeat_url"]
    if not ((cfg["enabled"] or force) and url):
        return False
    if suffix:
        u = parse.urlparse(url)
        url = parse.urlunparse(u._replace(path=u.path.rstrip("/") + suffix))
    try:
        status, _ = _http(url, {"User-Agent": "futures-quantitative-heartbeat"}, None, method="GET")
        return 200 <= status < 300
    except OSError as e:
        print(f"[Notify] 心跳上报失败（网络不通）：{e}")
        return False
    except Exception as e:  # noqa: BLE001
        print(f"[Notify] 心跳上报异常: {type(e).__name__}: {e}")
        return False


def start_heartbeat():
    """跟单启动时调用：开线程按间隔上报。重复调用只保留一个线程。"""
    global _hb_thread, _hb_stop
    cfg = load_config()
    if not (cfg["enabled"] and cfg["heartbeat_url"]):
        return False
    with _lock:
        stop_heartbeat(report=False)
        _hb_stop = threading.Event()
        _hb_thread = threading.Thread(target=_hb_loop, args=(_hb_stop, cfg["heartbeat_interval"]), daemon=True,
                                      name="notify-heartbeat")
        _hb_thread.start()
    return True


def _hb_loop(stop_evt, interval):
    heartbeat_ping("/start")
    while not stop_evt.wait(interval):
        heartbeat_ping()
        retry_pending()


def stop_heartbeat(report=True):
    """跟单被用户【主动】停止时调用：停止上报。

    停止上报后外部服务会在超时后判定「失联」并告警——用户主动停止时这是误报，本程序无法替用户在服务端暂停检查。
    所以界面里要提示用户：停止跟单后可到心跳服务暂停该检查（或接受一条失联提示）。
    主动停止时额外 ping 一次（report=True），让服务端把「最后一次心跳」时间刷新到停止那一刻，
    这样失联告警至少是从停止时刻起算宽限期，而不是更早。"""
    global _hb_thread, _hb_stop
    with _lock:
        evt, _hb_stop = _hb_stop, None
        _hb_thread = None
    if evt is not None:
        evt.set()
        if report:
            threading.Thread(target=heartbeat_ping, daemon=True, name="notify-hb-final").start()
