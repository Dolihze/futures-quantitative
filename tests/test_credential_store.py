"""「记住账号」SQLite 存储与接口测试：python -m pytest tests/test_credential_store.py -q

覆盖：按 (期货公司, 账号) 区分多条记录、同账号重复保存只更新并移到最前、单个删除不影响其它账号、
取消勾选只删当前账号、各用途 slot 互相独立、旧版 JSON 文件自动导入（密文原样搬、改名备份、不覆盖库里已有的）、
库里只有密文没有明文、表结构版本号、损坏的旧文件 / 数据库错误不外抛、/api/credentials 返回 accounts。
全部用临时目录（LOCALAPPDATA）隔离，并用假的加解密替换 DPAPI，不会碰真实凭据。
"""
import base64
import json
import os
import sqlite3
import sys

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
from backend import app as backend  # noqa: E402
from backend.core import credential_store as cs  # noqa: E402
from backend.core import ctp_service  # noqa: E402


def _fake_protect(plain):
    return b"enc:" + plain


def _fake_unprotect(cipher):
    return cipher[4:] if cipher.startswith(b"enc:") else None


def _legacy_enc(password):
    """旧文件里存的密码字段：base64(密文)。"""
    return base64.b64encode(_fake_protect(password.encode("utf-8"))).decode("ascii")


@pytest.fixture(autouse=True)
def _isolated_store(monkeypatch, tmp_path):
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))
    # 假加解密：可逆、不依赖 Windows DPAPI
    monkeypatch.setattr(cs, "_protect", _fake_protect)
    monkeypatch.setattr(cs, "_unprotect", _fake_unprotect)
    yield
    if cs._conn is not None:        # 释放连接，Windows 下才能清理临时目录
        cs._conn.close()
        cs._conn = None
        cs._conn_path = None


def _write_legacy(name, payload):
    path = os.path.join(os.path.dirname(cs.db_path()), name)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        json.dump(payload, f)
    return path


# ---------------------------------------------------------------------------
# 存储层
# ---------------------------------------------------------------------------
def test_multiple_accounts_are_kept_per_broker_latest_first():
    cs.save("simnow", "111", "p111")
    cs.save("simnow", "222", "p222")
    cs.save("ctp_eval", "333", "p333")
    accounts = cs.load_all()
    assert [(a["broker"], a["username"], a["password"]) for a in accounts] == [
        ("ctp_eval", "333", "p333"), ("simnow", "222", "p222"), ("simnow", "111", "p111")]
    assert cs.load()["username"] == "333"          # load() = 最近一次


def test_saving_same_account_updates_password_and_moves_to_front():
    cs.save("simnow", "111", "old")
    cs.save("simnow", "222", "p222")
    cs.save("simnow", "111", "new")
    accounts = cs.load_all()
    assert [(a["username"], a["password"]) for a in accounts] == [("111", "new"), ("222", "p222")]


def test_same_username_under_different_brokers_are_independent():
    cs.save("simnow", "111", "a")
    cs.save("ctp_eval", "111", "b")
    cs.remove("simnow", "111")
    assert [(a["broker"], a["password"]) for a in cs.load_all()] == [("ctp_eval", "b")]


def test_remove_only_deletes_that_account_and_reports_result():
    cs.save("simnow", "111", "a")
    cs.save("simnow", "222", "b")
    assert cs.remove("simnow", "111") is True
    assert [a["username"] for a in cs.load_all()] == ["222"]
    assert cs.remove("simnow", "999") is False      # 不存在
    assert cs.remove("simnow", "222") is True
    assert cs.load_all() == []


def test_clear_removes_everything_in_slot_and_is_safe_when_empty():
    cs.clear()
    cs.save("simnow", "111", "a")
    cs.save("citic", "mon", "m", slot="monitor")
    cs.clear()
    assert cs.load_all() == [] and cs.load() is None
    assert [a["username"] for a in cs.load_all(slot="monitor")] == ["mon"]   # 别的用途不受影响


def test_slots_are_independent():
    cs.save("simnow", "111", "a")
    cs.save("citic", "mon", "m", slot="monitor")
    assert [a["username"] for a in cs.load_all()] == ["111"]
    assert [a["username"] for a in cs.load_all(slot="monitor")] == ["mon"]


def test_password_is_stored_encrypted_never_plaintext():
    cs.save("simnow", "111", "SuperSecret123")
    with sqlite3.connect(cs.db_path()) as conn:
        (enc,) = conn.execute("SELECT password_enc FROM credentials").fetchone()
    assert enc and "SuperSecret123" not in enc
    assert base64.b64decode(enc) == b"enc:SuperSecret123"      # 存的是（假）DPAPI 密文的 base64


def test_no_dpapi_saves_account_without_password(monkeypatch):
    monkeypatch.setattr(cs, "_protect", lambda plain: None)    # 模拟非 Windows / 加密失败
    assert cs.save("simnow", "111", "pwd") is False            # 密码没存
    assert cs.load_all() == [{"broker": "simnow", "username": "111", "password": ""}]


def test_undecryptable_password_yields_empty_but_account_is_kept():
    cs.save("simnow", "111", "pwd")
    with sqlite3.connect(cs.db_path()) as conn:
        conn.execute("UPDATE credentials SET password_enc = 'bm90LWRwYXBp'")   # 别的机器 / 用户加密的
    assert cs.load_all() == [{"broker": "simnow", "username": "111", "password": ""}]


def test_schema_version_is_recorded():
    cs.save("simnow", "111", "a")
    with sqlite3.connect(cs.db_path()) as conn:
        assert conn.execute("PRAGMA user_version").fetchone()[0] == 1


def test_database_errors_do_not_propagate(monkeypatch):
    def boom():
        raise sqlite3.OperationalError("disk I/O error")
    monkeypatch.setattr(cs, "_connect", boom)
    assert cs.save("simnow", "111", "a") is False
    assert cs.load_all() == [] and cs.load() is None
    assert cs.remove("simnow", "111") is False
    cs.clear()                                                  # 不抛即可


# ---------------------------------------------------------------------------
# 旧版 JSON 文件导入
# ---------------------------------------------------------------------------
def test_legacy_single_record_file_is_imported_and_renamed():
    path = _write_legacy("credentials.dat",
                         {"broker": "simnow", "username": "281082", "password": _legacy_enc("pwd")})
    assert cs.load_all() == [{"broker": "simnow", "username": "281082", "password": "pwd"}]
    assert not os.path.exists(path) and os.path.exists(path + ".migrated")   # 改名留作备份
    cs.save("simnow", "999", "x")                  # 之后保存新账号，旧账号不丢
    assert [a["username"] for a in cs.load_all()] == ["999", "281082"]


def test_legacy_accounts_file_is_imported_keeping_order():
    _write_legacy("credentials.dat", {"accounts": [
        {"broker": "simnow", "username": "new", "password": _legacy_enc("n")},
        {"broker": "simnow", "username": "old", "password": _legacy_enc("o")}]})
    assert [(a["username"], a["password"]) for a in cs.load_all()] == [("new", "n"), ("old", "o")]


def test_legacy_monitor_file_goes_to_monitor_slot():
    _write_legacy("credentials.dat", {"broker": "simnow", "username": "main", "password": _legacy_enc("m")})
    _write_legacy("credentials.monitor.dat", {"broker": "citic", "username": "mon", "password": _legacy_enc("p")})
    assert [a["username"] for a in cs.load_all()] == ["main"]
    assert cs.load_all(slot="monitor") == [{"broker": "citic", "username": "mon", "password": "p"}]


def test_legacy_import_keeps_existing_database_rows():
    cs.save("simnow", "111", "from-db")             # 先建库
    _write_legacy("credentials.dat", {"broker": "simnow", "username": "111", "password": _legacy_enc("from-file")})
    # 库已打开后又出现旧文件：换个路径触发重连，模拟下次启动
    cs._conn.close()
    cs._conn = None
    assert cs.load_all() == [{"broker": "simnow", "username": "111", "password": "from-db"}]   # 以库为准


def test_corrupt_legacy_file_is_skipped():
    path = os.path.join(os.path.dirname(cs.db_path()), "credentials.dat")
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        f.write("{not json")
    assert cs.load_all() == []
    cs.save("simnow", "111", "a")                   # 库仍可正常使用
    assert cs.load()["username"] == "111"


# ---------------------------------------------------------------------------
# 接口
# ---------------------------------------------------------------------------
@pytest.fixture
def client(monkeypatch):
    monkeypatch.setattr(ctp_service, "login",
                        lambda broker, user, pwd: {"success": True, "data": {}})
    return backend.app.test_client()


def _login(client, broker, user, pwd, remember=True):
    return client.post("/api/login", json={"broker": broker, "username": user,
                                           "password": pwd, "remember": remember}).get_json()


def test_credentials_endpoint_returns_all_accounts(client):
    assert client.get("/api/credentials").get_json() == {"saved": False, "accounts": []}
    _login(client, "simnow", "111", "p111")
    _login(client, "simnow", "222", "p222")
    j = client.get("/api/credentials").get_json()
    assert j["saved"] is True
    assert (j["broker"], j["username"], j["password"]) == ("simnow", "222", "p222")   # 兼容旧字段
    assert [(a["username"], a["password"]) for a in j["accounts"]] == [("222", "p222"), ("111", "p111")]


def test_login_without_remember_removes_only_that_account(client):
    _login(client, "simnow", "111", "p111")
    _login(client, "simnow", "222", "p222")
    _login(client, "simnow", "111", "p111", remember=False)
    assert [a["username"] for a in client.get("/api/credentials").get_json()["accounts"]] == ["222"]


def test_delete_endpoint_removes_one_or_all(client):
    _login(client, "simnow", "111", "p111")
    _login(client, "simnow", "222", "p222")
    assert client.delete("/api/credentials", json={"broker": "simnow", "username": "111"}).get_json()["success"]
    assert [a["username"] for a in client.get("/api/credentials").get_json()["accounts"]] == ["222"]
    assert client.delete("/api/credentials").get_json()["success"]
    assert client.get("/api/credentials").get_json()["saved"] is False

# ---------------------------------------------------------------------------
# 量化监控的被监控账号（slot='monitor'）：交互与登录页一致，多账号、可单个删除
# ---------------------------------------------------------------------------
@pytest.fixture
def mclient(monkeypatch):
    from backend.core import copy_trading
    monkeypatch.setattr(ctp_service, "monitor_login", lambda broker, user, pwd, on_trade=None: {"success": True})
    monkeypatch.setattr(copy_trading.engine, "running", False, raising=False)
    return backend.app.test_client()


def _mlogin(client, broker, user, pwd, remember=True):
    return client.post("/api/monitor/login", json={"broker": broker, "username": user,
                                                   "password": pwd, "remember": remember}).get_json()


def _musers(client):
    return [a["username"] for a in client.get("/api/monitor/credentials").get_json()["accounts"]]


def test_monitor_credentials_endpoint_returns_all_accounts(mclient):
    assert mclient.get("/api/monitor/credentials").get_json() == {"saved": False, "accounts": []}
    _mlogin(mclient, "simnow", "111", "p111")
    _mlogin(mclient, "ctp_sim", "222", "p222")
    j = mclient.get("/api/monitor/credentials").get_json()
    assert j["saved"] is True
    assert (j["broker"], j["username"], j["password"]) == ("ctp_sim", "222", "p222")   # 兼容旧字段：最近一个
    assert [(a["broker"], a["username"], a["password"]) for a in j["accounts"]] == [
        ("ctp_sim", "222", "p222"), ("simnow", "111", "p111")]


def test_monitor_login_without_remember_removes_only_that_account(mclient):
    _mlogin(mclient, "simnow", "111", "p111")
    _mlogin(mclient, "simnow", "222", "p222")
    res = _mlogin(mclient, "simnow", "111", "p111", remember=False)
    assert res["password_saved"] is False
    assert _musers(mclient) == ["222"]                        # 以前会把全部监控账号都清掉


def test_monitor_delete_endpoint_removes_one_or_all(mclient):
    _mlogin(mclient, "simnow", "111", "p111")
    _mlogin(mclient, "simnow", "222", "p222")
    assert mclient.delete("/api/monitor/credentials",
                          json={"broker": "simnow", "username": "111"}).get_json()["success"]
    assert _musers(mclient) == ["222"]
    assert mclient.delete("/api/monitor/credentials").get_json()["success"]
    assert mclient.get("/api/monitor/credentials").get_json()["saved"] is False


def test_monitor_and_login_credentials_do_not_affect_each_other(mclient, client):
    _login(client, "simnow", "main", "pm")
    _mlogin(mclient, "simnow", "mon", "pn")
    assert [a["username"] for a in client.get("/api/credentials").get_json()["accounts"]] == ["main"]
    assert _musers(mclient) == ["mon"]
    mclient.delete("/api/monitor/credentials")
    assert [a["username"] for a in client.get("/api/credentials").get_json()["accounts"]] == ["main"]


def test_failed_monitor_login_does_not_save_credentials(mclient, monkeypatch):
    monkeypatch.setattr(ctp_service, "monitor_login",
                        lambda broker, user, pwd, on_trade=None: {"success": False, "message": "密码错误"})
    assert _mlogin(mclient, "simnow", "111", "bad")["success"] is False
    assert _musers(mclient) == []
