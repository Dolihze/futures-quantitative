"""统一设置存储（backend/core/settings_store.py）。"""
import sqlite3

from backend.core import settings_store as ss


def test_set_and_get_roundtrip_for_different_json_types():
    assert ss.set("a", ["rb2610", "hc2610"]) is True
    assert ss.set("b", {"confirm": {"order": False}, "n": 1.5, "中文": "值"}) is True
    assert ss.get("a") == ["rb2610", "hc2610"]
    assert ss.get("b") == {"confirm": {"order": False}, "n": 1.5, "中文": "值"}


def test_missing_key_returns_default():
    assert ss.get("nope") is None
    assert ss.get("nope", []) == []
    assert ss.has("nope") is False


def test_has_distinguishes_never_set_from_set_to_empty():
    ss.set("w", [])
    assert ss.has("w") is True and ss.get("w", ["x"]) == []        # 空列表是用户的真实选择，不能被默认值盖掉
    ss.set("flag", False)
    assert ss.has("flag") is True and ss.get("flag", True) is False


def test_set_overwrites_and_delete_removes():
    ss.set("k", 1)
    ss.set("k", 2)
    assert ss.get("k") == 2
    assert ss.delete("k") is True
    assert ss.get("k") is None and ss.has("k") is False
    assert ss.delete("never") is True                              # 不存在也安全


def test_unserializable_and_oversized_values_are_rejected():
    assert ss.set("bad", {1, 2}) is False                          # set 不能转 JSON
    assert ss.set("nan-key", object()) is False
    assert ss.set("big", "x" * (ss.MAX_VALUE_BYTES + 1)) is False
    assert ss.has("bad") is False and ss.has("big") is False


def test_corrupt_value_is_treated_as_missing_not_raised():
    ss.set("k", [1])
    with ss._lock:
        conn = ss._connect()
        conn.execute("UPDATE settings SET value = 'not json' WHERE key = 'k'")
        conn.commit()
    assert ss.get("k", "fallback") == "fallback"


def test_survives_reconnect():
    ss.set("k", {"a": 1})
    with ss._lock:
        ss._conn.close()
        ss._conn = None
        ss._conn_path = None
    assert ss.get("k") == {"a": 1}


def test_database_errors_do_not_propagate(monkeypatch):
    def boom():
        raise sqlite3.OperationalError("disk I/O error")

    monkeypatch.setattr(ss, "_connect", boom)
    assert ss.get("k", "d") == "d"
    assert ss.has("k") is False
    assert ss.set("k", 1) is False
    assert ss.delete("k") is False
