"""穿透式监管终端信息采集环境检测（wmic 三条命令）。不连真实 CTP。"""
import subprocess

import pytest

from backend.core import ctp_service as cs


class _Proc:
    def __init__(self, stdout=b"", returncode=0):
        self.stdout = stdout
        self.returncode = returncode


def _fake_run(outputs):
    """outputs: 按命令第二个参数（CPU / bios / diskdrive）返回 _Proc 或抛异常。"""
    def run(cmd, **kwargs):
        r = outputs[cmd[1]]
        if isinstance(r, Exception):
            raise r
        return r
    return run


GOOD = {
    "CPU": _Proc(b"ProcessorId  \r\nBFEBFBFF000906EA  \r\n"),
    "bios": _Proc(b"SerialNumber  \r\nABC123  \r\n"),
    "diskdrive": _Proc(b"SerialNumber  \r\n0025_38B1_21D0_1234.  \r\n"),
}


@pytest.fixture(autouse=True)
def _as_windows(monkeypatch):
    monkeypatch.setattr(cs.os, "name", "nt")
    # 默认按“加载的是系统安装的旧版 vnpy_ctp（采集库依赖 wmic）”测试；vendor 版的用例单独设置
    monkeypatch.setattr(cs, "_ctp_source", "site-packages")


def test_all_commands_ok(monkeypatch):
    monkeypatch.setattr(subprocess, "run", _fake_run(GOOD))
    assert cs.check_collect_env() == []
    assert cs._collect_warning() == ""


def test_wmic_missing_reports_all_three(monkeypatch):
    missing = FileNotFoundError("wmic")
    monkeypatch.setattr(subprocess, "run", _fake_run({"CPU": missing, "bios": missing, "diskdrive": missing}))
    problems = cs.check_collect_env()
    assert len(problems) == 3
    assert all("找不到 wmic 命令" in p for p in problems)
    warning = cs._collect_warning()
    assert "穿透式监管" in warning and "DISM" in warning and "WMIC~~~~" in warning


def test_vendor_build_skips_wmic_check(monkeypatch):
    """vendor 版（6.7.13 P1，COM 方式采集）不依赖 wmic：即使 wmic 缺失也不应警告，也不应去执行 wmic。"""
    monkeypatch.setattr(cs, "_ctp_source", "vendor")

    def boom(*a, **k):
        raise AssertionError("vendor 版不应再检测 wmic")
    monkeypatch.setattr(subprocess, "run", boom)
    assert cs._collect_warning() == ""


def test_empty_value_counts_as_missing(monkeypatch):
    """命令能跑但没返回值（云主机取不到硬盘序列号）也算缺失，且只报缺的那一项。"""
    outputs = dict(GOOD, diskdrive=_Proc(b"SerialNumber  \r\n\r\n"))
    monkeypatch.setattr(subprocess, "run", _fake_run(outputs))
    problems = cs.check_collect_env()
    assert len(problems) == 1 and "硬盘序列号" in problems[0] and "没有返回值" in problems[0]


def test_nonzero_exit_and_timeout(monkeypatch):
    outputs = dict(GOOD, CPU=_Proc(b"", 1), bios=subprocess.TimeoutExpired("wmic", 10))
    monkeypatch.setattr(subprocess, "run", _fake_run(outputs))
    problems = cs.check_collect_env()
    assert len(problems) == 2
    assert "退出码 1" in problems[0] and "超时" in problems[1]


def test_utf16_output(monkeypatch):
    outputs = dict(GOOD, CPU=_Proc("ProcessorId  \r\nBFEBFBFF000906EA  \r\n".encode("utf-16")))
    monkeypatch.setattr(subprocess, "run", _fake_run(outputs))
    assert cs.check_collect_env() == []


def test_non_windows_skips(monkeypatch):
    monkeypatch.setattr(cs.os, "name", "posix")

    def boom(*a, **k):
        raise AssertionError("非 Windows 不应执行 wmic")
    monkeypatch.setattr(subprocess, "run", boom)
    assert cs.check_collect_env() == []


def test_check_error_never_blocks_login(monkeypatch):
    def boom():
        raise RuntimeError("意外")
    monkeypatch.setattr(cs, "check_collect_env", boom)
    assert cs._collect_warning() == ""
