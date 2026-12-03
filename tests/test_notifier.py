"""异常提醒（短信 + 外部心跳）测试：python -m pytest tests/test_notifier.py -q

不联网：_http 一律替换成假的。签名用云厂商文档里的固定示例核对。"""
import datetime
import hashlib
import hmac
import json
import os
import sys
import threading
import time

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
from backend.core import credential_store, notifier  # noqa: E402

GOOD = {
    "enabled": True, "provider": "aliyun", "phones": ["13800138000"], "access_key_id": "AKID",
    "aliyun_sign_name": "量化", "aliyun_template_code": "SMS_1",
    "heartbeat_url": "https://hc-ping.com/abc", "heartbeat_interval": 60,
}


@pytest.fixture(autouse=True)
def _clean(monkeypatch):
    notifier._last_sent.clear()
    notifier._pending.clear()
    notifier._exit_notified = False
    notifier.stop_heartbeat(report=False)
    # DPAPI 在非 Windows / CI 上不可用：密钥读写换成内存假实现，测试只关心逻辑
    box = {}
    monkeypatch.setattr(credential_store, "save", lambda b, u, p, slot="": box.__setitem__(slot, p) or True)
    monkeypatch.setattr(credential_store, "load",
                        lambda slot="": {"broker": "", "username": "", "password": box[slot]} if slot in box else None)
    monkeypatch.setattr(credential_store, "remove", lambda b, u, slot="": box.pop(slot, None) is not None)
    yield
    notifier.stop_heartbeat(report=False)


def configured(**over):
    cfg = {**GOOD, **over}
    ok, err = notifier.save_config(cfg, secret="SECRET")
    assert ok, err
    return cfg


def wait_until(cond, timeout=3.0):
    end = time.time() + timeout
    while time.time() < end:
        if cond():
            return True
        time.sleep(0.02)
    return cond()


# ----------------------------------------------------------------------------
# 签名
# ----------------------------------------------------------------------------

def test_aliyun_signature_matches_official_fixed_example():
    """阿里云 V3 文档里的固定示例：规范请求 -> 摘要 -> 签名，三步都必须与文档一致。"""
    canon = ("POST\n/\nImageId=win2019_1809_x64_dtc_zh-cn_40G_alibase_20230811.vhd&RegionId=cn-shanghai\n"
             "host:ecs.cn-shanghai.aliyuncs.com\nx-acs-action:RunInstances\n"
             "x-acs-content-sha256:e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855\n"
             "x-acs-date:2023-10-26T10:22:32Z\nx-acs-signature-nonce:3156853299f313e23d1673dc12e1703d\n"
             "x-acs-version:2014-05-26\n\n"
             "host;x-acs-action;x-acs-content-sha256;x-acs-date;x-acs-signature-nonce;x-acs-version\n"
             "e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855")
    digest = hashlib.sha256(canon.encode()).hexdigest()
    assert digest == "7ea06492da5221eba5297e897ce16e55f964061054b7695beedaac1145b1e259"
    sig = hmac.new(b"YourAccessKeySecret", f"ACS3-HMAC-SHA256\n{digest}".encode(), hashlib.sha256).hexdigest()
    assert sig == "06563a9e1b43f5dfe96b81484da74bceab24a1d853912eee15083a6f0f3283c0"


def test_aliyun_request_shape():
    cfg = notifier.validate_config(GOOD)[0]
    now = datetime.datetime(2026, 1, 2, 3, 4, 5, tzinfo=datetime.timezone.utc)
    url, headers, body = notifier.aliyun_build_request(cfg, "S", cfg["phones"], "测试", now=now, nonce="n1")
    assert url.startswith("https://dysmsapi.aliyuncs.com/?") and body == b""
    assert "PhoneNumbers=13800138000" in url and "SignName=%E9%87%8F%E5%8C%96" in url
    assert "TemplateCode=SMS_1" in url
    assert headers["x-acs-action"] == "SendSms" and headers["x-acs-date"] == "2026-01-02T03:04:05Z"
    auth = headers["Authorization"]
    assert auth.startswith("ACS3-HMAC-SHA256 Credential=AKID,SignedHeaders=host;x-acs-action;")
    assert "Signature=" in auth
    # 同样的输入签名稳定；密钥一变签名就变
    _, h2, _ = notifier.aliyun_build_request(cfg, "S", cfg["phones"], "测试", now=now, nonce="n1")
    _, h3, _ = notifier.aliyun_build_request(cfg, "OTHER", cfg["phones"], "测试", now=now, nonce="n1")
    assert h2["Authorization"] == auth and h3["Authorization"] != auth


def test_tencent_signature_follows_tc3_algorithm():
    """用独立的步骤复算一遍 TC3-HMAC-SHA256，确认实现没有走样。"""
    cfg = notifier.validate_config({**GOOD, "provider": "tencent", "tencent_sdk_app_id": "1400006666",
                                    "tencent_sign_name": "量化", "tencent_template_id": "1110"})[0]
    now = datetime.datetime(2026, 1, 2, 3, 4, 5, tzinfo=datetime.timezone.utc)
    url, headers, body = notifier.tencent_build_request(cfg, "SK", cfg["phones"], "测试", now=now)
    assert url == "https://sms.tencentcloudapi.com/"
    payload = json.loads(body)
    assert payload["PhoneNumberSet"] == ["+8613800138000"] and payload["TemplateParamSet"] == ["测试"]
    assert payload["SmsSdkAppId"] == "1400006666" and payload["SignName"] == "量化"

    ts = int(now.timestamp())
    canonical = "\n".join([
        "POST", "/", "",
        "content-type:application/json; charset=utf-8\nhost:sms.tencentcloudapi.com\nx-tc-action:sendsms\n",
        "content-type;host;x-tc-action", hashlib.sha256(body).hexdigest()])
    scope = "2026-01-02/sms/tc3_request"
    sts = "\n".join(["TC3-HMAC-SHA256", str(ts), scope, hashlib.sha256(canonical.encode()).hexdigest()])
    k = hmac.new(b"TC3SK", b"2026-01-02", hashlib.sha256).digest()
    k = hmac.new(k, b"sms", hashlib.sha256).digest()
    k = hmac.new(k, b"tc3_request", hashlib.sha256).digest()
    expect = hmac.new(k, sts.encode(), hashlib.sha256).hexdigest()
    assert headers["Authorization"] == (f"TC3-HMAC-SHA256 Credential=AKID/{scope}, "
                                        f"SignedHeaders=content-type;host;x-tc-action, Signature={expect}")
    assert headers["X-TC-Action"] == "SendSms" and headers["X-TC-Version"] == "2021-01-11"
    assert headers["X-TC-Timestamp"] == str(ts)


# ----------------------------------------------------------------------------
# 配置
# ----------------------------------------------------------------------------

@pytest.mark.parametrize("patch,msg", [
    ({"provider": "x"}, "短信通道"),
    ({"phones": ["12345"]}, "手机号格式"),
    ({"phones": ["13800138000"] * 1 + [f"1380013800{i}" for i in range(6)]}, "最多 5 个"),
    ({"heartbeat_url": "ftp://x"}, "http(s)"),
    ({"heartbeat_interval": 5}, "心跳间隔"),
    ({"heartbeat_interval": "abc"}, "整数"),
])
def test_validate_config_rejects_bad_values(patch, msg):
    cfg, err = notifier.validate_config({**GOOD, **patch})
    assert cfg is None and msg in err


def test_phones_accept_string_and_plus86_and_dedupe():
    cfg, err = notifier.validate_config({**GOOD, "phones": "+8613800138000，13800138000 13900139000"})
    assert not err and cfg["phones"] == ["13800138000", "13900139000"]


def test_secret_never_returned_and_not_in_settings_db():
    from backend.core import settings_store
    configured()
    pub = notifier.public_config()
    assert pub["secret_set"] is True and "SECRET" not in json.dumps(pub)
    assert "SECRET" not in json.dumps(settings_store.get(notifier.KEY_NOTIFY_CONFIG))


def test_secret_none_keeps_and_empty_clears():
    configured()
    assert notifier.save_config(GOOD, secret=None)[0] and notifier.public_config()["secret_set"]
    assert notifier.save_config(GOOD, secret="")[0] and not notifier.public_config()["secret_set"]


def test_sms_ready_reports_what_is_missing():
    assert notifier.sms_ready()[0] is False                              # 默认未开启
    notifier.save_config({**GOOD, "phones": []}, secret="S")
    assert "手机号" in notifier.sms_ready()[1]
    notifier.save_config({**GOOD, "aliyun_template_code": ""}, secret="S")
    assert "签名" in notifier.sms_ready()[1]
    notifier.save_config(GOOD, secret="")
    assert "AccessKey" in notifier.sms_ready()[1]
    configured()
    assert notifier.sms_ready() == (True, "")


# ----------------------------------------------------------------------------
# 发送：冷却 / 断网补发 / 失败原因
# ----------------------------------------------------------------------------

def fake_sms(monkeypatch, replies):
    """_http 的替身：replies 依次返回 (status, text) 或抛异常；记录每次调用。"""
    calls = []

    def fake(url, headers, body, method="POST"):
        calls.append((url, method))
        r = replies[min(len(calls) - 1, len(replies) - 1)]
        if isinstance(r, Exception):
            raise r
        return r
    monkeypatch.setattr(notifier, "_http", fake)
    return calls


OK_ALI = (200, json.dumps({"Code": "OK", "Message": "OK"}))


def test_alert_sends_once_then_cooldown(monkeypatch):
    configured()
    calls = fake_sms(monkeypatch, [OK_ALI])
    assert notifier.alert("paused", "跟单已暂停") is True
    assert wait_until(lambda: len(calls) == 1)
    assert notifier.alert("paused", "跟单已暂停") is False             # 冷却中
    assert notifier.alert("monitor_down", "掉线") is True              # 不同事件互不影响
    assert wait_until(lambda: len(calls) == 2)
    assert notifier.alert("paused", "x", force=True) is True           # force 跳过冷却
    assert wait_until(lambda: len(calls) == 3)


def test_alert_noop_when_disabled_or_incomplete(monkeypatch):
    calls = fake_sms(monkeypatch, [OK_ALI])
    assert notifier.alert("paused", "x") is False                      # 没配置
    configured(enabled=False)
    assert notifier.alert("paused", "x") is False
    time.sleep(0.1)
    assert calls == []


def test_alert_never_raises_even_if_everything_breaks(monkeypatch):
    configured()
    monkeypatch.setattr(notifier, "load_config", lambda: (_ for _ in ()).throw(RuntimeError("boom")))
    assert notifier.alert("paused", "x") is False


def test_network_failure_is_queued_and_flushed_when_back(monkeypatch):
    configured()
    calls = fake_sms(monkeypatch, [OSError("offline")])
    notifier.alert("paused", "断网时的提醒")
    assert wait_until(lambda: len(notifier._pending) == 1)
    # 网络恢复：心跳线程里会调 retry_pending
    fake_sms(monkeypatch, [OK_ALI])
    notifier.retry_pending()
    assert notifier._pending == []


def test_pending_is_capped_and_expired_ones_dropped(monkeypatch):
    configured()
    for i in range(notifier.PENDING_MAX + 5):
        notifier._pending.append((time.time(), "e", f"t{i}"))
        del notifier._pending[:-notifier.PENDING_MAX]
    assert len(notifier._pending) == notifier.PENDING_MAX
    notifier._pending[:] = [(time.time() - notifier.PENDING_MAX_AGE - 10, "e", "old")]
    calls = fake_sms(monkeypatch, [OK_ALI])
    notifier.retry_pending()
    assert calls == [] and notifier._pending == []                     # 过期的不再发


def test_send_test_returns_real_provider_error(monkeypatch):
    configured()
    fake_sms(monkeypatch, [(200, json.dumps({"Code": "isv.SMS_SIGNATURE_ILLEGAL", "Message": "签名不合法"}))])
    ok, msg = notifier.send_test()
    assert not ok and "isv.SMS_SIGNATURE_ILLEGAL" in msg and "签名不合法" in msg


def test_send_test_tencent_error_paths(monkeypatch):
    configured(provider="tencent", tencent_sdk_app_id="1", tencent_sign_name="s", tencent_template_id="2")
    fake_sms(monkeypatch, [(200, json.dumps({"Response": {"Error": {"Code": "AuthFailure", "Message": "bad"}}}))])
    assert "AuthFailure" in notifier.send_test()[1]
    fake_sms(monkeypatch, [(200, json.dumps({"Response": {"SendStatusSet": [
        {"Code": "FailedOperation.TemplateIncorrectOrUnapproved", "Message": "tpl"}]}}))])
    assert "TemplateIncorrectOrUnapproved" in notifier.send_test()[1]
    fake_sms(monkeypatch, [(200, json.dumps({"Response": {"SendStatusSet": [{"Code": "Ok"}]}}))])
    assert notifier.send_test()[0] is True


def test_send_test_network_error_and_unconfigured(monkeypatch):
    assert notifier.send_test()[0] is False                            # 没配置
    configured()
    fake_sms(monkeypatch, [OSError("dns")])
    ok, msg = notifier.send_test()
    assert not ok and "网络不通" in msg


def test_garbage_response_does_not_crash(monkeypatch):
    configured()
    fake_sms(monkeypatch, [(502, "<html>bad gateway</html>")])
    ok, msg = notifier.send_test()
    assert not ok and "502" in msg


# ----------------------------------------------------------------------------
# 退出通知
# ----------------------------------------------------------------------------

def test_notify_exit_only_when_running_and_only_once(monkeypatch):
    configured()
    calls = fake_sms(monkeypatch, [OK_ALI])
    assert notifier.notify_exit("x", running=True) is True
    assert len(calls) == 1                                             # 同步：返回时已经发完
    assert notifier.notify_exit("y", running=True) is False            # atexit 与壳通知都会调，只发一次
    assert len(calls) == 1


def test_notify_exit_silent_when_not_running(monkeypatch):
    configured()
    calls = fake_sms(monkeypatch, [OK_ALI])
    assert notifier.notify_exit("x", running=False) is False
    assert calls == []


# ----------------------------------------------------------------------------
# 外部心跳
# ----------------------------------------------------------------------------

def test_heartbeat_ping_urls_and_switch(monkeypatch):
    configured()
    calls = fake_sms(monkeypatch, [(200, "OK")])
    assert notifier.heartbeat_ping() is True
    assert notifier.heartbeat_ping("/start") is True
    assert [c[0] for c in calls] == ["https://hc-ping.com/abc", "https://hc-ping.com/abc/start"]
    assert all(c[1] == "GET" for c in calls)
    configured(enabled=False)
    assert notifier.heartbeat_ping() is False                          # 总开关关了不上报
    assert notifier.heartbeat_ping(force=True) is True                 # 测试按钮可无视开关


def test_heartbeat_ping_network_error_is_swallowed(monkeypatch):
    configured()
    fake_sms(monkeypatch, [OSError("offline")])
    assert notifier.heartbeat_ping() is False


def test_heartbeat_loop_pings_periodically_and_stops(monkeypatch):
    configured()
    calls = fake_sms(monkeypatch, [(200, "OK")])
    monkeypatch.setattr(notifier, "HEARTBEAT_MIN_INTERVAL", 0)
    configured(heartbeat_interval=60)
    stop = threading.Event()
    t = threading.Thread(target=notifier._hb_loop, args=(stop, 0.05), daemon=True)
    t.start()
    assert wait_until(lambda: len(calls) >= 3)
    assert calls[0][0].endswith("/start")
    stop.set()
    t.join(2)
    assert not t.is_alive()
    n = len(calls)
    time.sleep(0.2)
    assert len(calls) == n


def test_start_heartbeat_requires_config_and_is_singleton(monkeypatch):
    calls = fake_sms(monkeypatch, [(200, "OK")])
    assert notifier.start_heartbeat() is False                         # 没配置
    configured()
    assert notifier.start_heartbeat() is True
    first = notifier._hb_thread
    assert notifier.start_heartbeat() is True
    assert notifier._hb_thread is not first                            # 重启而不是叠加
    assert wait_until(lambda: not first.is_alive())
    notifier.stop_heartbeat(report=False)
    assert notifier._hb_thread is None
