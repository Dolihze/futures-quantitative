"""异常提醒配置接口：python -m pytest tests/test_monitor_notify_api.py -q"""
import json
import os
import sys

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
from backend.app import app  # noqa: E402
from backend.core import copy_trading, credential_store, notifier  # noqa: E402

CFG = {
    "enabled": True, "provider": "aliyun", "phones": ["13800138000"], "access_key_id": "AKID",
    "aliyun_sign_name": "量化", "aliyun_template_code": "SMS_1",
    "heartbeat_url": "https://hc-ping.com/abc", "heartbeat_interval": 60,
}


@pytest.fixture
def client(monkeypatch):
    app.config["TESTING"] = True
    box = {}
    monkeypatch.setattr(credential_store, "save", lambda b, u, p, slot="": box.__setitem__(slot, p) or True)
    monkeypatch.setattr(credential_store, "load",
                        lambda slot="": {"broker": "", "username": "", "password": box[slot]} if slot in box else None)
    monkeypatch.setattr(credential_store, "remove", lambda b, u, slot="": box.pop(slot, None) is not None)
    notifier._exit_notified = False
    return app.test_client()


def test_get_returns_defaults_without_secret(client):
    r = client.get("/api/monitor/notify").get_json()
    assert r["success"] and r["data"]["enabled"] is False and r["data"]["secret_set"] is False


def test_save_then_get_never_leaks_secret(client):
    r = client.post("/api/monitor/notify", json={"config": CFG, "secret": "TOPSECRET"})
    assert r.status_code == 200 and r.get_json()["data"]["secret_set"] is True
    body = client.get("/api/monitor/notify").get_data(as_text=True)
    assert "TOPSECRET" not in body and json.loads(body)["data"]["phones"] == ["13800138000"]


def test_omitting_secret_keeps_it_and_empty_clears_it(client):
    client.post("/api/monitor/notify", json={"config": CFG, "secret": "S"})
    r = client.post("/api/monitor/notify", json={"config": {**CFG, "enabled": False}}).get_json()
    assert r["data"]["secret_set"] is True and r["data"]["enabled"] is False
    r = client.post("/api/monitor/notify", json={"config": CFG, "secret": ""}).get_json()
    assert r["data"]["secret_set"] is False


@pytest.mark.parametrize("payload", [
    {"config": {**CFG, "phones": ["123"]}},
    {"config": {**CFG, "provider": "nope"}},
    {"config": {**CFG, "heartbeat_url": "javascript:alert(1)"}},
    {"config": "not a dict"},
    {"config": CFG, "secret": 123},
    {},
])
def test_invalid_payloads_rejected_with_400_and_not_saved(client, payload):
    r = client.post("/api/monitor/notify", json=payload)
    assert r.status_code == 400 and r.get_json()["success"] is False and r.get_json()["message"]
    assert client.get("/api/monitor/notify").get_json()["data"]["enabled"] is False


def test_test_endpoint_reports_provider_error(client, monkeypatch):
    client.post("/api/monitor/notify", json={"config": CFG, "secret": "S"})
    monkeypatch.setattr(notifier, "_http", lambda url, headers, body, method="POST": (
        (200, json.dumps({"Code": "isv.BUSINESS_LIMIT_CONTROL", "Message": "限流"})) if method == "POST" else (200, "OK")))
    r = client.post("/api/monitor/notify/test").get_json()
    assert r["success"] is False and "BUSINESS_LIMIT_CONTROL" in r["message"] and r["heartbeat"] is True


def test_test_endpoint_unconfigured(client):
    r = client.post("/api/monitor/notify/test").get_json()
    assert r["success"] is False and r["heartbeat"] is None


def test_shutdown_notice_sends_only_when_running_and_only_loopback(client, monkeypatch):
    client.post("/api/monitor/notify", json={"config": CFG, "secret": "S"})
    sent = []
    monkeypatch.setattr(notifier, "_http", lambda url, headers, body, method="POST": (
        sent.append(url) or (200, json.dumps({"Code": "OK"}))))

    # 非回环地址：拒绝，且不消耗「只通知一次」的名额
    r = client.post("/api/monitor/shutdown-notice", environ_overrides={"REMOTE_ADDR": "10.1.2.3"})
    assert r.status_code == 403 and sent == [] and notifier._exit_notified is False

    # 跟单没在运行：不发短信
    copy_trading.engine.running = False
    assert client.post("/api/monitor/shutdown-notice", environ_overrides={"REMOTE_ADDR": "127.0.0.1"}).status_code == 200
    assert sent == []

    # 跟单运行中：发一条；重复调用不再发
    notifier._exit_notified = False
    copy_trading.engine.running = True
    try:
        assert client.post("/api/monitor/shutdown-notice", environ_overrides={"REMOTE_ADDR": "127.0.0.1"}).status_code == 200
        assert len(sent) == 1 and "dysmsapi" in sent[0]
        client.post("/api/monitor/shutdown-notice", environ_overrides={"REMOTE_ADDR": "127.0.0.1"})
        assert len(sent) == 1
    finally:
        copy_trading.engine.running = False
