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
