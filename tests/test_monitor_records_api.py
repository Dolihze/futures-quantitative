"""跟单历史记录接口：python -m pytest tests/test_monitor_records_api.py -q"""
import os
import sys

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
from backend.app import app  # noqa: E402
from backend.core import copy_trading, record_store  # noqa: E402


@pytest.fixture
def client(as_account):
    as_account()        # 历史记录只返回当前交易账号的：add() 写的是 (simnow, u1)
    app.config["TESTING"] = True
    return app.test_client()


@pytest.fixture(autouse=True)
def _clean_engine_records():
    copy_trading.engine.records.clear()
    yield
    copy_trading.engine.records.clear()


def add(day, **kw):
    rec = {"symbol": "rb2610", "status": "已成交", "message": "ok", "volume": 1, "traded": 1}
    rec.update(kw)
    return record_store.add(1000.0, day, "simnow", "u1", rec)


def test_history_returns_paged_records_newest_first(client):
    for i in range(5):
        add("2026-12-01", message=f"m{i}")
    r = client.get("/api/monitor/records/history?page=1&pageSize=2").get_json()
    assert r["success"] is True and r["data"]["total"] == 5
    assert [x["message"] for x in r["data"]["records"]] == ["m4", "m3"]
    r2 = client.get("/api/monitor/records/history?page=3&pageSize=2").get_json()
    assert [x["message"] for x in r2["data"]["records"]] == ["m0"]


def test_history_filters(client):
    add("2026-11-30", status="已成交")
    add("2026-12-01", status="已撤单", message="超时")
    add("2026-12-02", status="已成交", symbol="hc2610")
    get = lambda q: client.get("/api/monitor/records/history?" + q).get_json()["data"]["total"]   # noqa: E731
    assert get("start=2026-12-01") == 2
    assert get("end=2026-12-01") == 2
    assert get("start=2026-12-01&end=2026-12-01") == 1
    assert get("status=已撤单") == 1
    assert get("keyword=hc") == 1
    assert get("keyword=%E8%B6%85%E6%97%B6") == 1          # 「超时」


def test_history_bad_paging_params_fall_back_to_defaults(client):
    add("2026-12-01")
    r = client.get("/api/monitor/records/history?page=abc&pageSize=xyz").get_json()
    assert r["success"] is True and r["data"]["total"] == 1
    r = client.get("/api/monitor/records/history?page=-5&pageSize=0").get_json()   # 越界值被收敛，不报错
    assert r["success"] is True and len(r["data"]["records"]) == 1


def test_purge_deletes_older_days_and_syncs_memory(client):
    add("2026-11-01")
    add("2026-12-01")
    copy_trading.engine.records.extend([{"id": 1, "day": "2026-11-01"}, {"id": 2, "day": "2026-12-01"}])
    r = client.post("/api/monitor/records/purge", json={"before": "2026-12-01"}).get_json()
    assert r == {"success": True, "data": {"deleted": 1}}
    assert [x["day"] for x in record_store.recent(10)] == ["2026-12-01"]
    assert [x["day"] for x in copy_trading.engine.get_records()] == ["2026-12-01"]


@pytest.mark.parametrize("body", [None, {}, {"before": ""}, {"before": "yesterday"}, {"before": "2026/12/01"}])
def test_purge_rejects_invalid_date_and_deletes_nothing(client, body):
    add("2026-11-01")
    resp = client.post("/api/monitor/records/purge", json=body)
    assert resp.status_code == 400 and resp.get_json()["success"] is False
    assert record_store.count() == 1


def test_history_and_purge_only_touch_current_account(client, as_account):
    add("2026-11-01")                                                    # (simnow, u1)
    record_store.add(1000.0, "2026-11-01", "simnow", "u2", {"symbol": "hc2610", "status": "已成交", "message": "别人的"})
    assert client.get("/api/monitor/records/history").get_json()["data"]["total"] == 1

    as_account("simnow", "u2")                                           # 换号登录
    got = client.get("/api/monitor/records/history").get_json()["data"]
    assert [r["message"] for r in got["records"]] == ["别人的"]

    r = client.post("/api/monitor/records/purge", json={"before": "2026-12-01"}).get_json()
    assert r["data"]["deleted"] == 1                                     # 只删 u2 自己的
    assert record_store.count() == 1 and record_store.recent(5)[0]["username"] == "u1"


def test_history_is_empty_when_not_logged_in(client, monkeypatch):
    from backend.core import ctp_service
    add("2026-12-01")
    monkeypatch.setattr(ctp_service, "current_user", lambda: None)
    assert client.get("/api/monitor/records/history").get_json()["data"] == {"total": 0, "records": []}
    r = client.post("/api/monitor/records/purge", json={"before": "2026-12-31"}).get_json()
    assert r["data"]["deleted"] == 0 and record_store.count() == 1
