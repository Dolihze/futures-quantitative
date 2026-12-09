"""穿透式监管终端信息采集环境检测（wmic 三条命令 + 垫片）。不连真实 CTP。"""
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
    # 模块级状态每个用例都重置，避免被别的用例污染
    monkeypatch.setattr(cs, "_wmic_shim_state", "")
    # 只有评测版 API（6.7.10 CP）的采集库依赖 wmic，这里的用例都按评测版运行；生产版跳过见文件末尾
    monkeypatch.setattr(cs, "_ctp_mode", cs.CTP_MODE_EVAL)
    # 默认视为系统自带 wmic：垫片逻辑不动 PATH（垫片用例单独 mock）
    from backend.core import wmic_shim
    monkeypatch.setattr(wmic_shim, "ensure_wmic", lambda: ("system", "系统自带 wmic，无需垫片"))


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


def test_shim_enabled_then_all_commands_ok(monkeypatch):
    """系统没有 wmic、垫片已启用：三条命令都能取到值，不应警告。"""
    from backend.core import wmic_shim
    monkeypatch.setattr(wmic_shim, "ensure_wmic", lambda: ("shim", "已启用内置 wmic 垫片"))
    monkeypatch.setattr(subprocess, "run", _fake_run(GOOD))
    assert cs._collect_warning() == ""
    assert cs._wmic_shim_state == "shim"


def test_shim_missing_gives_reinstall_hint(monkeypatch):
    """系统没有 wmic，垫片文件也丢了：警告里要告诉用户重装，而不是只让他装 DISM。"""
    from backend.core import wmic_shim
    monkeypatch.setattr(wmic_shim, "ensure_wmic", lambda: ("missing", "找不到垫片"))
    missing = FileNotFoundError("wmic")
    monkeypatch.setattr(subprocess, "run", _fake_run({"CPU": missing, "bios": missing, "diskdrive": missing}))
    warning = cs._collect_warning()
    assert "垫片" in warning and "重新安装" in warning


def test_shim_error_never_blocks_login(monkeypatch):
    from backend.core import wmic_shim

    def boom():
        raise RuntimeError("意外")
    monkeypatch.setattr(wmic_shim, "ensure_wmic", boom)
    monkeypatch.setattr(subprocess, "run", _fake_run(GOOD))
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


def test_prod_mode_skips_wmic_check(monkeypatch):
    """生产版 API（6.7.13 P1）用 COM/WMI 采集，不依赖 wmic：不检测、不注入垫片、不警告。"""
    from backend.core import wmic_shim
    monkeypatch.setattr(cs, "_ctp_mode", cs.CTP_MODE_PROD)

    def boom(*a, **k):
        raise AssertionError("生产版不应检测 / 注入 wmic")
    monkeypatch.setattr(subprocess, "run", boom)
    monkeypatch.setattr(wmic_shim, "ensure_wmic", boom)
    assert cs._collect_warning() == ""
    assert cs._prepare_wmic() == ""
