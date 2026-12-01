"""应用日志：stdout / stderr 同步落盘、密码脱敏、过期清理、zip 导出、导出接口。"""
import io
import os
import sys
import time
import zipfile

import pytest

from backend.core import app_log


@pytest.fixture
def logdir(tmp_path, monkeypatch):
    """把日志目录指到临时目录，并还原模块状态（不污染真实的 %LOCALAPPDATA%）。"""
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))
    monkeypatch.setattr(app_log, "_log_dir", None)
    monkeypatch.setattr(app_log, "_installed", False)
    old_out, old_err = sys.stdout, sys.stderr
    yield tmp_path / "futures-quantitative" / "logs"
    sys.stdout, sys.stderr = old_out, old_err


def _read_all(folder):
    return "".join(open(os.path.join(folder, n), encoding="utf-8").read() for n in sorted(os.listdir(folder)))


def test_print_is_written_with_timestamp_and_still_reaches_console(logdir):
    sink = io.StringIO()
    sys.stdout = sink
    app_log.install()
    print("[CTP] 开始登录 broker=simnow")
    assert "[CTP] 开始登录 broker=simnow" in sink.getvalue()        # 控制台输出不受影响
    text = _read_all(logdir)
    assert "[CTP] 开始登录 broker=simnow" in text
    assert text.splitlines()[-1].startswith("[20")                    # 行首有时间戳


def test_stderr_is_tagged_and_traceback_captured(logdir):
    sys.stdout, sys.stderr = io.StringIO(), io.StringIO()
    app_log.install()
    try:
        1 / 0
    except ZeroDivisionError:
        import traceback
        traceback.print_exc()
    text = _read_all(logdir)
    assert "ERR Traceback" in text and "ZeroDivisionError" in text


def test_password_is_masked(logdir):
    sys.stdout = io.StringIO()
    app_log.install()
    print("login password=abc123 ok")
    print('{"user": "u1", "password": "p@ss"}')
    print("密码：secret88")
    text = _read_all(logdir)
    assert "abc123" not in text and "p@ss" not in text and "secret88" not in text
    assert "password=***" in text and "u1" in text


def test_install_is_idempotent(logdir):
    sys.stdout = io.StringIO()
    app_log.install()
    wrapped = sys.stdout
    app_log.install()
    assert sys.stdout is wrapped
    print("once")
    assert _read_all(logdir).count("once") == 1                       # 没有被重复包装导致写两遍


def test_write_failure_does_not_break_print(logdir, monkeypatch):
    sink = io.StringIO()
    sys.stdout = sink
    app_log.install()
    monkeypatch.setattr(app_log, "_today_file", lambda now=None: os.path.join(str(logdir), "no_such_dir", "x.log"))
    print("still works")                                              # 写日志失败只能静默
    assert "still works" in sink.getvalue()


def test_purge_old_removes_only_expired_log_files(logdir):
    sys.stdout = io.StringIO()
    app_log.install()
    old = logdir / "app_20200101.log"
    old.write_text("x", encoding="utf-8")
    ts = time.time() - (app_log.RETENTION_DAYS + 1) * 86400
    os.utime(old, (ts, ts))
    keep = logdir / "app_20991231.log"
    keep.write_text("y", encoding="utf-8")
    other = logdir / "notes.txt"
    other.write_text("z", encoding="utf-8")
    assert app_log._purge_old() == 1
    assert not old.exists() and keep.exists() and other.exists()      # 只清过期的 app_*.log


def test_export_zip_contains_logs_and_crash_log(logdir):
    sys.stdout = io.StringIO()
    app_log.install()
    print("hello")
    (logdir.parent / app_log.CRASH_LOG_NAME).write_text("crash!", encoding="utf-8")
    data = app_log.export_zip()
    names = zipfile.ZipFile(io.BytesIO(data)).namelist()
    assert any(n.startswith("app_") for n in names) and app_log.CRASH_LOG_NAME in names


def test_export_zip_returns_none_without_files(logdir):
    assert app_log.export_zip() is None


def test_export_route(logdir):
    from backend.app import app
    client = app.test_client()
    assert client.get("/api/logs/export").status_code == 404          # 还没有日志

    sys.stdout = io.StringIO()
    app_log.install()
    print("route test line")
    resp = client.get("/api/logs/export")
    assert resp.status_code == 200 and resp.mimetype == "application/zip"
    assert "filename*=UTF-8''" in resp.headers["Content-Disposition"]
    zf = zipfile.ZipFile(io.BytesIO(resp.data))
    assert "route test line" in zf.read(zf.namelist()[0]).decode("utf-8")
