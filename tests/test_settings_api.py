"""用户设置接口：python -m pytest tests/test_settings_api.py -q"""
import copy
import os
import sys

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
from backend.app import app  # noqa: E402
from backend.core import settings_store  # noqa: E402

WATCH = "/api/settings/depth.watchlist"
TRADING = "/api/settings/trading.settings"
FAV = "/api/settings/backtest.favorites"

GOOD_TRADING = {
    "confirm": {"order": True, "cancel": False, "reverse": True},
    "guard": {"enabled": True, "stopLossTicks": 20, "takeProfitTicks": 0},
    "version": 2,
}


@pytest.fixture
def client():
    app.config["TESTING"] = True
    return app.test_client()


def put(client, url, value):
    return client.put(url, json={"value": value})


# ---------------------------------------------------------------------------
# 读
# ---------------------------------------------------------------------------
def test_get_never_saved_reports_not_exists(client):
    for url in (WATCH, TRADING):
        assert client.get(url).get_json() == {"success": True, "exists": False, "value": None}


def test_unknown_key_is_rejected_for_read_and_write(client):
    assert client.get("/api/settings/copy.config").status_code == 404      # 内部键不开放
    assert client.get("/api/settings/whatever").status_code == 404
    assert client.put("/api/settings/whatever", json={"value": 1}).status_code == 404
    assert settings_store.has("whatever") is False


# ---------------------------------------------------------------------------
# 自选合约
# ---------------------------------------------------------------------------
def test_watchlist_roundtrip_keeps_order(client):
    r = put(client, WATCH, ["RB2610.SHFE", "HC2610", "FU2611"])
    assert r.status_code == 200 and r.get_json()["value"] == ["RB2610.SHFE", "HC2610", "FU2611"]
    assert client.get(WATCH).get_json() == {"success": True, "exists": True,
                                            "value": ["RB2610.SHFE", "HC2610", "FU2611"]}


def test_watchlist_symbols_are_uppercased(client):
    """行情库里合约代码统一全大写：自选存下来也要是大写，大小写不同的同一合约只留一个（保留先后顺序）。"""
    r = put(client, WATCH, ["rb2610", "Hc2610", "RB2610", "fu2611"])
    assert r.get_json()["value"] == ["RB2610", "HC2610", "FU2611"]
    assert client.get(WATCH).get_json()["value"] == ["RB2610", "HC2610", "FU2611"]


def test_watchlist_is_deduplicated_and_trimmed(client):
    r = put(client, WATCH, [" RB2610 ", "HC2610", "RB2610"])
    assert r.get_json()["value"] == ["RB2610", "HC2610"]


def test_empty_watchlist_is_a_real_saved_value(client):
    """用户把自选清空了：要记成「设置过、是空的」，否则下次会被误判成没设置过而重新迁移旧数据。"""
    assert put(client, WATCH, []).status_code == 200
    assert client.get(WATCH).get_json() == {"success": True, "exists": True, "value": []}


@pytest.mark.parametrize("bad", ["rb2610", {"a": 1}, None, 5, [1, 2], ["ok", None], [""], ["  "], ["x" * 65]])
def test_watchlist_rejects_bad_shapes(client, bad):
    put(client, WATCH, ["KEEP"])
    r = put(client, WATCH, bad)
    assert r.status_code == 400 and r.get_json()["success"] is False
    assert client.get(WATCH).get_json()["value"] == ["KEEP"]               # 旧值没被破坏


def test_watchlist_rejects_too_many(client):
    r = put(client, WATCH, [f"c{i}" for i in range(2001)])
    assert r.status_code == 400


# ---------------------------------------------------------------------------
# 策略回测收藏
# ---------------------------------------------------------------------------
def test_backtest_favorites_roundtrip_keeps_order_and_dedups(client):
    assert client.get(FAV).get_json() == {"success": True, "exists": False, "value": None}
    r = put(client, FAV, ["b", " a ", "b", "c"])
    assert r.status_code == 200 and r.get_json()["value"] == ["b", "a", "c"]   # 去重、去空白、保留收藏先后
    assert client.get(FAV).get_json()["value"] == ["b", "a", "c"]


def test_backtest_favorites_can_be_emptied(client):
    put(client, FAV, ["a"])
    assert put(client, FAV, []).status_code == 200
    assert client.get(FAV).get_json() == {"success": True, "exists": True, "value": []}


def test_backtest_favorites_limit_is_ten(client):
    assert put(client, FAV, [f"s{i}" for i in range(10)]).status_code == 200
    r = put(client, FAV, [f"s{i}" for i in range(11)])
    assert r.status_code == 400
    assert client.get(FAV).get_json()["value"] == [f"s{i}" for i in range(10)]   # 旧值没被破坏


@pytest.mark.parametrize("bad", ["a", {"a": 1}, None, [1], ["ok", None], [""], ["x" * 65]])
def test_backtest_favorites_rejects_bad_shapes(client, bad):
    put(client, FAV, ["KEEP"])
    r = put(client, FAV, bad)
    assert r.status_code == 400 and r.get_json()["success"] is False
    assert client.get(FAV).get_json()["value"] == ["KEEP"]


# ---------------------------------------------------------------------------
# 交易设置
# ---------------------------------------------------------------------------
def test_trading_settings_roundtrip(client):
    r = put(client, TRADING, GOOD_TRADING)
    assert r.status_code == 200
    assert client.get(TRADING).get_json()["value"] == GOOD_TRADING


def test_trading_settings_drops_unknown_fields(client):
    v = copy.deepcopy(GOOD_TRADING)
    v["evil"] = "x"
    v["guard"]["extra"] = 1
    assert put(client, TRADING, v).get_json()["value"] == GOOD_TRADING


def _mutate(path, value):
    v = copy.deepcopy(GOOD_TRADING)
    node = v
    for p in path[:-1]:
        node = node[p]
    if value is KeyError:
        del node[path[-1]]
    else:
        node[path[-1]] = value
    return v


@pytest.mark.parametrize("bad", [
    _mutate(["confirm", "order"], "yes"),            # 风控开关必须是真正的布尔值
    _mutate(["confirm", "order"], 1),
    _mutate(["confirm", "cancel"], KeyError),
    _mutate(["guard", "enabled"], "true"),
    _mutate(["guard", "stopLossTicks"], -1),
    _mutate(["guard", "stopLossTicks"], 100001),
    _mutate(["guard", "stopLossTicks"], 1.5),
    _mutate(["guard", "takeProfitTicks"], "20"),
    _mutate(["guard", "takeProfitTicks"], True),     # bool 不能当 1 跳
    _mutate(["guard", "takeProfitTicks"], KeyError),
    _mutate(["version"], 0),
    _mutate(["version"], "2"),
    _mutate(["confirm"], []),
    _mutate(["guard"], "x"),
    [], "x", None,
])
def test_trading_settings_rejects_bad_shapes_and_keeps_old_value(client, bad):
    put(client, TRADING, GOOD_TRADING)
    r = put(client, TRADING, bad)
    assert r.status_code == 400 and r.get_json()["success"] is False
    assert client.get(TRADING).get_json()["value"] == GOOD_TRADING


def test_trading_settings_boundary_values_accepted(client):
    v = _mutate(["guard", "stopLossTicks"], 100000)
    assert put(client, TRADING, v).status_code == 200
    assert put(client, TRADING, _mutate(["guard", "stopLossTicks"], 0)).status_code == 200


# ---------------------------------------------------------------------------
# 请求体
# ---------------------------------------------------------------------------
@pytest.mark.parametrize("body", [None, {}, {"val": []}, []])
def test_missing_value_is_rejected(client, body):
    r = client.put(WATCH, json=body)
    assert r.status_code == 400


def test_write_failure_returns_500_not_success(client, monkeypatch):
    monkeypatch.setattr(settings_store, "set", lambda k, v: False)
    r = put(client, WATCH, ["rb2610"])
    assert r.status_code == 500 and r.get_json()["success"] is False
