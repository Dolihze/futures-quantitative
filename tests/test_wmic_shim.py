"""wmic 垫片模块：只改本进程 PATH，系统有 wmic 时不动，垫片缺失时给出明确状态。不执行真实 wmic。"""
import os

import pytest

from backend.core import wmic_shim


@pytest.fixture(autouse=True)
def _windows_env(monkeypatch):
    monkeypatch.setattr(wmic_shim.os, "name", "nt")
    monkeypatch.setenv("PATH", r"C:\Windows\System32")


def test_system_wmic_present_does_not_touch_path(monkeypatch):
    monkeypatch.setattr(wmic_shim.shutil, "which", lambda name: r"C:\Windows\System32\wbem\WMIC.exe")
    monkeypatch.setattr(wmic_shim, "shim_dir", lambda: r"C:\app\wmic_shim")
    before = os.environ["PATH"]
    state, _ = wmic_shim.ensure_wmic()
    assert state == "system"
    assert os.environ["PATH"] == before


def test_missing_wmic_appends_shim_at_end(monkeypatch, tmp_path):
    """系统没有 wmic：垫片目录追加到 PATH【末尾】（以后系统装了 wmic 仍然优先用系统的）。"""
    d = tmp_path / "wmic_shim"
    d.mkdir()
    (d / "wmic.exe").write_bytes(b"MZ")
    monkeypatch.setattr(wmic_shim.shutil, "which", lambda name: None)
    monkeypatch.setattr(wmic_shim, "shim_dir", lambda: str(d))
    state, detail = wmic_shim.ensure_wmic()
    assert state == "shim" and str(d) in detail
    parts = os.environ["PATH"].split(os.pathsep)
    assert parts[0] == r"C:\Windows\System32" and parts[-1] == str(d)


def test_ensure_is_idempotent(monkeypatch, tmp_path):
    d = tmp_path / "wmic_shim"
    d.mkdir()
    (d / "wmic.exe").write_bytes(b"MZ")
    state_on_path = {"v": False}

    def fake_which(name):
        return str(d / "wmic.exe") if str(d) in os.environ["PATH"] else None
    monkeypatch.setattr(wmic_shim.shutil, "which", fake_which)
    monkeypatch.setattr(wmic_shim, "shim_dir", lambda: str(d))
    wmic_shim.ensure_wmic()
    path_after_first = os.environ["PATH"]
    state, _ = wmic_shim.ensure_wmic()
    assert state == "shim"
    assert os.environ["PATH"] == path_after_first          # 没有重复追加


def test_shim_file_missing_reports_missing(monkeypatch):
    monkeypatch.setattr(wmic_shim.shutil, "which", lambda name: None)
    monkeypatch.setattr(wmic_shim, "shim_dir", lambda: "")
    before = os.environ["PATH"]
    state, detail = wmic_shim.ensure_wmic()
    assert state == "missing" and "垫片" in detail
    assert os.environ["PATH"] == before


def test_non_windows_skips(monkeypatch):
    monkeypatch.setattr(wmic_shim.os, "name", "posix")
    assert wmic_shim.ensure_wmic()[0] == "skip"


def test_shim_dir_finds_repo_vendor_copy():
    """开发模式下能在 backend/vendor/wmic_shim 找到随仓库提交的垫片。"""
    d = wmic_shim.shim_dir()
    assert d and os.path.isfile(os.path.join(d, "wmic.exe"))