"""回测各策略「参数设置」入库：python -m pytest tests/test_backtest_config_store.py -q

覆盖存储层（保存 / 覆盖 / 删除 / 重连后仍在 / 异常不外抛）和 /api/backtest/strategy-config 接口，
以及备份导出 / 导入已带上该库。
"""
import os
import sys

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))

from backend import app as backend  # noqa: E402
from backend.core import backtest_config_store as store  # noqa: E402
from backend.core import backtest_engine  # noqa: E402
from backend.services import backup_service as bs  # noqa: E402

client = backend.app.test_client()
SID = "lhb_short_retail"          # 目前声明了 options_schema（min_score: 1/2/3）的策略
URL = f"/api/backtest/strategy-config/{SID}"


def test_save_get_overwrite_delete():
    assert store.get(SID) is None and store.get_all() == {}
    assert store.save(SID, {"min_score": 2}) is True
    assert store.get(SID) == {"min_score": 2}
    assert store.save(SID, {"min_score": 3}) is True            # 覆盖，不新增行
    assert store.get_all() == {SID: {"min_score": 3}}
    assert store.delete(SID) is True and store.get(SID) is None
    assert store.delete("never-existed") is True                 # 不存在也安全


def test_save_rejects_bad_input():
    assert store.save("", {"a": 1}) is False
    assert store.save(SID, ["not", "a", "dict"]) is False
    assert store.save(SID, {"x": object()}) is False             # 无法序列化
    assert store.save(SID, {"x": "a" * (store.MAX_VALUE_BYTES + 1)}) is False
    assert store.get_all() == {}


def test_survives_reconnect():
    store.save(SID, {"min_score": 2})
    with store._lock:
        store._conn.close()
        store._conn = None
        store._conn_path = None
    assert store.get(SID) == {"min_score": 2}


def test_corrupted_row_is_ignored():
    store.save(SID, {"min_score": 2})
    with store._lock:
        conn = store._connect()
        conn.execute("UPDATE strategy_configs SET options = 'not json'")
        conn.commit()
    assert store.get(SID) is None and store.get_all() == {}


def test_database_errors_never_raise(monkeypatch):
    def boom():
        raise OSError("disk gone")

    monkeypatch.setattr(store, "_connect", boom)
    assert store.get(SID) is None and store.get_all() == {}
    assert store.save(SID, {"min_score": 2}) is False
    assert store.delete(SID) is False


# ----------------------------------------------------------------------------
# 接口
# ----------------------------------------------------------------------------

def test_api_default_when_never_saved():
    j = client.get(URL).get_json()
    assert j["success"] and j["saved"] is False and j["options"] == {"min_score": 1}


def test_api_put_then_get_and_delete():
    r = client.put(URL, json={"options": {"min_score": 2}})
    assert r.status_code == 200 and r.get_json()["options"] == {"min_score": 2}
    assert store.get(SID) == {"min_score": 2}
    j = client.get(URL).get_json()
    assert j["saved"] is True and j["options"] == {"min_score": 2}
    j = client.delete(URL).get_json()
    assert j["saved"] is False and j["options"] == {"min_score": 1}
    assert store.get(SID) is None


def test_api_put_validates_against_strategy_schema():
    assert client.put(URL, json={"options": {"min_score": 99}}).status_code == 400
    assert client.put(URL, json={"options": "x"}).status_code == 400
    assert client.put(URL, json={}).status_code == 400
    assert store.get(SID) is None                                # 不合法的不落库


def test_api_unknown_strategy_is_404():
    for call in (client.get, client.delete):
        assert call("/api/backtest/strategy-config/nope").status_code == 404
    assert client.put("/api/backtest/strategy-config/nope", json={"options": {}}).status_code == 404


def test_api_stale_saved_value_falls_back_to_default():
    store.save(SID, {"min_score": 99})                           # 策略改了选项后，旧值不再合法
    j = client.get(URL).get_json()
    assert j["saved"] is True and j["options"] == {"min_score": 1}


def test_run_uses_saved_options_when_query_has_none(monkeypatch):
    store.save(SID, {"min_score": 3})
    seen = {}

    def fake_run(bars, strategy, symbol, lots, options=None, **kw):
        seen["options"] = options
        raise RuntimeError("stop here")

    monkeypatch.setattr(backtest_engine, "run_backtest", fake_run)
    monkeypatch.setattr("backend.services.backtest_service.fetch_backtest_bars",
                        lambda symbol, period: [{"time": "2026-10-20 09:05:00"}])
    monkeypatch.setattr(backtest_engine, "slice_recent_days", lambda bars, days: bars)
    client.get(f"/api/backtest/run?strategy={SID}&symbol=FU2611")
    assert seen["options"] == {"min_score": 3}                   # query 没带 options：用入库的配置
    client.get(f"/api/backtest/run?strategy={SID}&symbol=FU2611&options=%7B%22min_score%22%3A2%7D")
    assert seen["options"] == {"min_score": 2}                   # query 带了：以 query 为准


def test_backup_includes_config_db():
    assert "backtest_config.db" in bs.BACKUP_DBS and "backtest_config.db" in bs._PLAN


@pytest.mark.parametrize("mode", [bs.MERGE, bs.REPLACE])
def test_backup_roundtrip(tmp_path, mode):
    store.save(SID, {"min_score": 2})
    out = str(tmp_path / "out.zip")
    bs.export_backup(out)
    store.delete(SID)
    store.save("other", {"k": 1})
    bs.import_backup(out, mode)
    assert store.get(SID) == {"min_score": 2}
    assert (store.get("other") == {"k": 1}) == (mode == bs.MERGE)
