"""运行日志持久化（SQLite）测试：python -m pytest tests/test_log_store.py -q"""
import io
import os
import sys
import time
from collections import deque

import pytest
from openpyxl import load_workbook

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
from backend.app import app  # noqa: E402
from backend.core import copy_trading as ct  # noqa: E402
from backend.core import log_store  # noqa: E402


@pytest.fixture(autouse=True)
def _isolate_db(tmp_path, monkeypatch):
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))


def test_log_is_written_to_db():
    e = ct.CopyEngine()
    e.log("跟单已启动")
    e.log("下单失败", "error")
    rows = log_store.recent(10)
    assert [(r["level"], r["msg"]) for r in rows] == [("error", "下单失败"), ("info", "跟单已启动")]


def test_logs_survive_restart(as_account):
    as_account()
    e1 = ct.CopyEngine()
    e1.log("第一条")
    e1.log("第二条", "warn")

    e2 = ct.CopyEngine()          # 模拟重启客户端：新引擎、内存是空的
    assert e2.logs == deque()     # 直接看内存（get_logs 会按当前账号自动载入）
    e2.load_saved_logs()
    logs = e2.get_logs()
    assert [(l["level"], l["msg"]) for l in logs] == [("warn", "第二条"), ("info", "第一条")]   # 最新在前
    assert all(l["time"] and l["ts"] for l in logs)


def test_load_saved_logs_limited_to_max_logs(monkeypatch, as_account):
    as_account()
    monkeypatch.setattr(ct, "MAX_LOGS", 3)
    e = ct.CopyEngine()
    for i in range(5):
        e.log(f"log{i}")
    e2 = ct.CopyEngine()
    e2.load_saved_logs()
    assert [l["msg"] for l in e2.get_logs()] == ["log4", "log3", "log2"]
    assert len(log_store.all_logs()) == 5       # 数据库里仍是完整的


def test_purge_old_logs_on_startup(as_account):
    as_account()
    day = 86400
    log_store.add(time.time() - 31 * day, "info", "31天前", "simnow", "u1")
    log_store.add(time.time() - 29 * day, "info", "29天前", "simnow", "u1")
    log_store.add(time.time(), "info", "刚刚", "simnow", "u1")
    e = ct.CopyEngine()
    e.load_saved_logs()
    assert [l["msg"] for l in e.get_logs()] == ["刚刚", "29天前"]
    assert [r["msg"] for r in log_store.all_logs()] == ["29天前", "刚刚"]


def test_db_failure_does_not_break_logging(monkeypatch):
    def boom():
        raise OSError("disk full")
    monkeypatch.setattr(log_store, "_connect", boom)
    e = ct.CopyEngine()
    e.log("数据库坏了也不能影响跟单")           # 不抛异常
    assert e.get_logs()[0]["msg"] == "数据库坏了也不能影响跟单"
    assert log_store.recent(10) == []
    assert log_store.purge_old() == 0


def test_export_includes_full_history_with_date(as_account):
    # 导出的是数据库里的全部历史（超过界面显示的 MAX_LOGS），时间带日期，正序
    as_account()
    e = ct.CopyEngine()
    for i in range(ct.MAX_LOGS + 20):
        e.log(f"msg{i}")
    app.config["TESTING"] = True
    r = app.test_client().get("/api/monitor/logs/export")
    ws = load_workbook(io.BytesIO(r.data)).active
    rows = [[c.value for c in row] for row in ws.iter_rows()]
    assert rows[0] == ["时间", "级别", "内容"]
    assert len(rows) == 1 + ct.MAX_LOGS + 20
    assert rows[1][2] == "msg0" and rows[-1][2] == f"msg{ct.MAX_LOGS + 19}"
    assert len(rows[1][0]) == len("2026-01-01 00:00:00")


# ---- 按交易账号区分：换号登录后，运行日志 / 跟单记录必须跟着换 ----

def test_logs_are_separated_by_trading_account(as_account):
    e = ct.CopyEngine()
    as_account("simnow", "u1")
    e.log("u1 的日志")
    assert [l["msg"] for l in e.get_logs()] == ["u1 的日志"]

    as_account("simnow", "u2")                        # 换号登录：界面立刻看不到 u1 的日志
    assert e.get_logs() == []
    e.log("u2 的日志")
    assert [l["msg"] for l in e.get_logs()] == ["u2 的日志"]

    as_account("simnow", "u1")                        # 换回来：u1 的日志还在，且没有 u2 的
    assert [l["msg"] for l in e.get_logs()] == ["u1 的日志"]


def test_same_username_under_different_broker_is_a_different_account(as_account):
    e = ct.CopyEngine()
    as_account("simnow", "888")
    e.log("simnow 的日志")
    as_account("other", "888")
    assert e.get_logs() == []


def test_logs_and_records_are_empty_when_not_logged_in(as_account):
    e = ct.CopyEngine()
    as_account()
    e.log("有账号时的日志")
    from backend.core import ctp_service
    ctp_service.current_user = lambda: None           # 退出登录（as_account 的 monkeypatch 会在测试后还原）
    assert e.get_logs() == [] and e.get_records() == []


def test_legacy_logs_without_account_are_not_shown_to_any_account(as_account):
    log_store.add(time.time(), "info", "旧版本留下的日志")      # 没有账号信息 -> 归到空账号
    as_account("simnow", "u1")
    e = ct.CopyEngine()
    e.load_saved_logs()
    assert e.get_logs() == []
    assert [r["msg"] for r in log_store.all_logs()] == ["旧版本留下的日志"]       # 但没丢，导出全部时仍在


def test_export_only_contains_current_account_logs(as_account):
    e = ct.CopyEngine()
    as_account("simnow", "u1")
    e.log("u1 的日志")
    as_account("simnow", "u2")
    e.log("u2 的日志")
    app.config["TESTING"] = True
    r = app.test_client().get("/api/monitor/logs/export")
    rows = [[c.value for c in row] for row in load_workbook(io.BytesIO(r.data)).active.iter_rows()]
    assert [row[2] for row in rows[1:]] == ["u2 的日志"]


# ---- 按日期导出 ----

def _ts(day, hms="12:00:00"):
    return time.mktime(time.strptime(f"{day} {hms}", "%Y-%m-%d %H:%M:%S"))


def _export_rows(query=""):
    app.config["TESTING"] = True
    r = app.test_client().get("/api/monitor/logs/export" + query)
    return [[c.value for c in row] for row in load_workbook(io.BytesIO(r.data)).active.iter_rows()][1:]


def test_dates_with_logs_and_filtered_all_logs(as_account):
    as_account("simnow", "u1")
    log_store.add(_ts("2026-12-01"), "info", "d1", "simnow", "u1")
    log_store.add(_ts("2026-12-01", "23:59:59"), "info", "d1-late", "simnow", "u1")
    log_store.add(_ts("2026-12-02"), "info", "d2", "simnow", "u1")
    log_store.add(_ts("2026-12-03"), "info", "d3", "simnow", "u1")
    log_store.add(_ts("2026-12-02"), "info", "别人的", "simnow", "u2")
    assert log_store.dates_with_logs("simnow", "u1") == [
        {"date": "2026-12-03", "count": 1}, {"date": "2026-12-02", "count": 1}, {"date": "2026-12-01", "count": 2}]
    got = log_store.all_logs("simnow", "u1", ["2026-12-01", "2026-12-03"])
    assert [r["msg"] for r in got] == ["d1", "d1-late", "d3"]         # 含当天 23:59:59，不含 12-02 和别的账号
    assert log_store.all_logs("simnow", "u1", []) == []                # 空选择不是「全部」
    assert log_store.all_logs("simnow", "u1", ["bad"]) == []


def test_export_route_filters_by_dates_and_dates_route(as_account):
    as_account("simnow", "u1")
    log_store.add(_ts("2026-12-01"), "info", "d1", "simnow", "u1")
    log_store.add(_ts("2026-12-02"), "info", "d2", "simnow", "u1")
    app.config["TESTING"] = True
    body = app.test_client().get("/api/monitor/logs/dates").get_json()
    assert [d["date"] for d in body["data"]["dates"]] == ["2026-12-02", "2026-12-01"]
    assert [r[2] for r in _export_rows("?dates=2026-12-02")] == ["d2"]
    assert _export_rows("?dates=2030-01-01") == []                     # 选了没日志的日期：空表，不退回内存日志


def test_dates_route_empty_when_not_logged_in(as_account):
    app.config["TESTING"] = True
    assert app.test_client().get("/api/monitor/logs/dates").get_json()["data"]["dates"] == []


# ---- 监控账号的日志归属：记在当前交易账号名下，文案带期货公司 ----

def test_monitor_connect_log_belongs_to_trading_account(as_account, monkeypatch):
    from backend.core import ctp_service
    as_account("simnow", "u1")
    monkeypatch.setattr(ctp_service, "monitor_login", lambda *a, **k: {"success": True})
    app.config["TESTING"] = True
    app.test_client().post("/api/monitor/login", json={"broker": "simnow", "username": "m1", "password": "x"})
    msgs = [r["msg"] for r in log_store.recent(10, "simnow", "u1")]
    assert msgs == ["监控账号 simnow/m1 已连接"]
    as_account("simnow", "u2")
    assert log_store.recent(10, "simnow", "u2") == []                   # 别的交易账号看不到


# ---- 按日期范围导出 ----

def test_all_logs_by_range_includes_both_ends(as_account):
    as_account("simnow", "u1")
    for day in ("2026-12-01", "2026-12-02", "2026-12-03", "2026-12-04"):
        log_store.add(_ts(day, "00:00:00"), "info", day + "-early", "simnow", "u1")
        log_store.add(_ts(day, "23:59:59"), "info", day + "-late", "simnow", "u1")
    got = [r["msg"] for r in log_store.all_logs("simnow", "u1", date_range=("2026-12-02", "2026-12-03"))]
    assert got == ["2026-12-02-early", "2026-12-02-late", "2026-12-03-early", "2026-12-03-late"]
    assert len(log_store.all_logs("simnow", "u1", date_range=("2026-12-03", None))) == 4   # 只给开始
    assert len(log_store.all_logs("simnow", "u1", date_range=(None, "2026-12-01"))) == 2   # 只给结束
    assert log_store.all_logs("simnow", "u1", date_range=("", "")) == []                    # 无效范围 = 空


def test_all_logs_with_many_discrete_dates_does_not_hit_sqlite_variable_limit(as_account):
    as_account("simnow", "u1")
    log_store.add(_ts("2026-12-02"), "info", "命中", "simnow", "u1")
    log_store.add(_ts("2026-12-03"), "info", "没选", "simnow", "u1")
    days = [time.strftime("%Y-%m-%d", time.localtime(_ts("2020-01-01") + i * 86400)) for i in range(1500)]   # 2020 ~ 2024，远离测试数据
    assert "2026-12-03" not in days
    days.append("2026-12-02")
    assert [r["msg"] for r in log_store.all_logs("simnow", "u1", days)] == ["命中"]


def test_monitor_export_route_by_range(as_account):
    as_account("simnow", "u1")
    log_store.add(_ts("2026-12-01"), "info", "d1", "simnow", "u1")
    log_store.add(_ts("2026-12-02"), "info", "d2", "simnow", "u1")
    log_store.add(_ts("2026-12-03"), "info", "d3", "simnow", "u1")
    assert [r[2] for r in _export_rows("?start=2026-12-02&end=2026-12-03")] == ["d2", "d3"]
    assert _export_rows("?start=2030-01-01&end=2030-01-02") == []              # 范围内没有：空表，不退回内存日志
    assert _export_rows("?start=bad") == []                                     # 无效范围：空表，不是全部
