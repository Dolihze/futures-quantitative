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


# ---------- 倒序：最新的在最上面 ----------

def test_reverse_chronological_newest_first():
    text = ("[2026-12-07 10:00:00.001] 第一条\n"
            "[2026-12-07 10:00:00.002] 第二条\n"
            "[2026-12-07 10:00:00.003] 第三条\n")
    assert app_log.reverse_chronological(text).splitlines() == [
        "[2026-12-07 10:00:00.003] 第三条",
        "[2026-12-07 10:00:00.002] 第二条",
        "[2026-12-07 10:00:00.001] 第一条",
    ]


def test_reverse_keeps_multiline_record_in_original_order():
    """没有时间戳的续行属于上一条记录，倒序时整条一起移动，内部顺序不变（否则堆栈会被读反）。"""
    text = ("[2026-12-07 10:00:00.001] ERR Traceback (most recent call last):\n"
            '  File "a.py", line 1, in <module>\n'
            "ZeroDivisionError: division by zero\n"
            "[2026-12-07 10:00:00.002] 后一条\n")
    assert app_log.reverse_chronological(text).splitlines() == [
        "[2026-12-07 10:00:00.002] 后一条",
        "[2026-12-07 10:00:00.001] ERR Traceback (most recent call last):",
        '  File "a.py", line 1, in <module>',
        "ZeroDivisionError: division by zero",
    ]


def test_reverse_handles_empty_and_single():
    assert app_log.reverse_chronological("") == ""
    assert app_log.reverse_chronological("[2026-12-07 10:00:00.001] only\n") == "[2026-12-07 10:00:00.001] only\n"


def test_export_zip_is_newest_first_across_and_within_files(logdir):
    sys.stdout = io.StringIO()
    app_log.install()
    (logdir / "app_20261201.log").write_text("[2026-12-01 09:00:00.000] 旧文件-早\n[2026-12-01 09:00:01.000] 旧文件-晚\n", encoding="utf-8")
    (logdir / "app_20261203.log").write_text("[2026-12-03 09:00:00.000] 新文件-早\n[2026-12-03 09:00:01.000] 新文件-晚\n", encoding="utf-8")
    (logdir.parent / app_log.CRASH_LOG_NAME).write_text("Fatal Python error\n  line A\n  line B\n", encoding="utf-8")
    zf = zipfile.ZipFile(io.BytesIO(app_log.export_zip()))
    names = zf.namelist()
    # 文件顺序：日期新的在前，崩溃日志放最后
    assert names.index("app_20261203.log") < names.index("app_20261201.log") < names.index(app_log.CRASH_LOG_NAME)
    # 文件内：新的在上
    new_lines = zf.read("app_20261203.log").decode("utf-8").splitlines()
    assert new_lines == ["[2026-12-03 09:00:01.000] 新文件-晚", "[2026-12-03 09:00:00.000] 新文件-早"]
    # 崩溃日志原样，不倒序
    assert zf.read(app_log.CRASH_LOG_NAME).decode("utf-8").splitlines() == ["Fatal Python error", "  line A", "  line B"]


def test_disk_file_stays_append_order(logdir):
    """磁盘上仍是追加写（时间正序）：倒序只发生在导出，写入路径不受影响。"""
    sys.stdout = io.StringIO()
    app_log.install()
    print("先")
    print("后")
    lines = [ln for ln in _read_all(logdir).splitlines() if "先" in ln or "后" in ln]
    assert "先" in lines[0] and "后" in lines[1]


# ---------- 清空 ----------

def test_clear_all_removes_old_and_truncates_today_and_crash(logdir):
    sys.stdout = io.StringIO()
    app_log.install()
    print("today line")
    old = logdir / "app_20200101.log"
    old.write_text("old", encoding="utf-8")
    crash = logdir.parent / app_log.CRASH_LOG_NAME
    crash.write_text("crash!", encoding="utf-8")
    other = logdir / "notes.txt"
    other.write_text("keep me", encoding="utf-8")

    removed, failed = app_log.clear_all()
    assert failed == []
    assert removed == 3                                   # 旧文件 + 当天文件 + 崩溃日志
    assert not old.exists()
    today = logdir / os.path.basename(app_log._today_file())
    assert today.exists() and today.read_text(encoding="utf-8") == ""    # 当天文件被截断而不是删除
    assert crash.exists() and crash.read_text(encoding="utf-8") == ""
    assert other.read_text(encoding="utf-8") == "keep me"                # 只动日志文件


def test_logging_continues_after_clear(logdir):
    """清空后继续写：新日志从头开始记录，且仍带时间戳。"""
    sys.stdout = io.StringIO()
    app_log.install()
    print("before clear")
    app_log.clear_all()
    print("after clear")
    text = _read_all(logdir)
    assert "before clear" not in text and "after clear" in text
    assert text.splitlines()[0].startswith("[20")


def test_clear_all_with_nothing_to_clear(logdir):
    assert app_log.clear_all() == (0, [])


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


# ---------- 按日期导出 ----------

def _seed_days(logdir):
    sys.stdout = io.StringIO()
    app_log.install()
    for day in ("20261201", "20261203", "20261205"):
        (logdir / f"app_{day}.log").write_text(f"[{day[:4]}-{day[4:6]}-{day[6:]} 09:00:00.000] line-{day}\n", encoding="utf-8")


def test_list_dates_newest_first(logdir):
    _seed_days(logdir)
    (logdir / "notes.txt").write_text("x", encoding="utf-8")
    dates = [d["date"] for d in app_log.list_dates() if d["date"] <= "2026-12-05"]    # install() 会写出今天的文件，排除掉
    assert dates == ["2026-12-05", "2026-12-03", "2026-12-01"]
    assert all(d["size"] >= 0 for d in app_log.list_dates())


def test_export_zip_only_selected_dates_but_keeps_crash_log(logdir):
    _seed_days(logdir)
    (logdir.parent / app_log.CRASH_LOG_NAME).write_text("crash!", encoding="utf-8")
    zf = zipfile.ZipFile(io.BytesIO(app_log.export_zip(["2026-12-03"])))
    assert sorted(zf.namelist()) == sorted(["app_20261203.log", app_log.CRASH_LOG_NAME])


def test_export_zip_selected_dates_without_logs_returns_none(logdir):
    _seed_days(logdir)
    assert app_log.export_zip(["2020-01-01"]) is None                 # 没有这天的日志、也没有崩溃日志
    assert app_log.export_zip([]) is None                             # 空选择不会退化成「全部」


def test_parse_dates():
    assert app_log.parse_dates(None) is None
    assert app_log.parse_dates("2026-12-01, 2026-12-03,2026-12-01") == ["2026-12-01", "2026-12-03"]
    assert app_log.parse_dates("bad,2026-13-40") == []
    assert app_log.parse_dates("") == []


def test_dates_and_export_routes(logdir):
    from backend.app import app
    client = app.test_client()
    _seed_days(logdir)
    body = client.get("/api/logs/dates").get_json()
    assert body["success"]
    assert [d["date"] for d in body["data"]["dates"] if d["date"] <= "2026-12-05"] == ["2026-12-05", "2026-12-03", "2026-12-01"]
    assert body["data"]["crash"] is False
    resp = client.get("/api/logs/export?dates=2026-12-05,2026-12-01")
    names = zipfile.ZipFile(io.BytesIO(resp.data)).namelist()
    assert names == ["app_20261205.log", "app_20261201.log"]
    assert client.get("/api/logs/export?dates=2020-01-01").status_code == 404


# ---------- 按日期范围导出（日志很多天时用 start / end，而不是逐天列出） ----------

def test_parse_range():
    assert app_log.parse_range(None, None) is None
    assert app_log.parse_range("", "  ") is None
    assert app_log.parse_range("2026-12-01", "2026-12-05") == ("2026-12-01", "2026-12-05")
    assert app_log.parse_range("2026-12-01", None) == ("2026-12-01", None)       # 只给一端：另一端不设限
    assert app_log.parse_range(None, "2026-12-05") == (None, "2026-12-05")
    assert app_log.parse_range("bad", "2026-12-05") == ("", "")                   # 无效 -> 空结果，不退化成「全部」
    assert app_log.parse_range("2026-12-06", "2026-12-05") == ("", "")            # 开始晚于结束


def test_in_range():
    assert app_log.in_range("2026-12-03", None)
    assert app_log.in_range("2026-12-03", ("2026-12-03", "2026-12-03"))           # 两端都含
    assert not app_log.in_range("2026-12-04", ("2026-12-01", "2026-12-03"))
    assert app_log.in_range("2099-01-01", ("2026-12-01", None))
    assert not app_log.in_range("2026-12-03", ("", ""))


def test_export_zip_by_range_includes_both_ends_and_crash(logdir):
    _seed_days(logdir)                                                            # 1 / 3 / 5 日
    (logdir.parent / app_log.CRASH_LOG_NAME).write_text("crash!", encoding="utf-8")
    zf = zipfile.ZipFile(io.BytesIO(app_log.export_zip(date_range=("2026-12-01", "2026-12-03"))))
    assert sorted(zf.namelist()) == sorted(["app_20261203.log", "app_20261201.log", app_log.CRASH_LOG_NAME])
    zf = zipfile.ZipFile(io.BytesIO(app_log.export_zip(date_range=("2026-12-04", "2026-12-05"))))
    assert "app_20261205.log" in zf.namelist() and "app_20261203.log" not in zf.namelist()


def test_export_route_by_range(logdir):
    from backend.app import app
    client = app.test_client()
    _seed_days(logdir)
    names = zipfile.ZipFile(io.BytesIO(client.get("/api/logs/export?start=2026-12-02&end=2026-12-05").data)).namelist()
    assert names == ["app_20261205.log", "app_20261203.log"]
    assert client.get("/api/logs/export?start=2020-01-01&end=2020-01-02").status_code == 404
    assert client.get("/api/logs/export?start=bad&end=2026-12-05").status_code == 404   # 无效范围不会导出全部
