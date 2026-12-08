"""vendor 版 vnpy_ctp（CTP API 6.7.10 CP，官方评测版）的加载优先级与完整性。不连接任何前置。"""
import os
import sys

import pytest

from backend.core import ctp_service as cs

VENDOR_PKG = os.path.join(cs._VENDOR_DIR, "vnpy_ctp")
PYD = "vnctptd.cp%d%d-win_amd64.pyd" % sys.version_info[:2]


def _has_vendor():
    return all(os.path.exists(os.path.join(VENDOR_PKG, "api", f)) for f in (PYD, "thosttraderapi_se.dll"))


def test_vendor_dir_is_next_to_backend():
    assert os.path.basename(cs._VENDOR_DIR) == "vendor"
    assert os.path.isdir(os.path.dirname(cs._VENDOR_DIR))


@pytest.mark.skipif(not _has_vendor(), reason="vendor 版 vnpy_ctp 未就绪（需在 Windows + 当前 Python 版本下编译）")
def test_vendor_files_complete():
    """pyd / dll / Python 层都在。"""
    for rel in ("__init__.py", "api/__init__.py", "api/ctp_constant.py", "gateway/__init__.py", "gateway/ctp_gateway.py",
                f"api/{PYD}", "api/vnctpmd.cp%d%d-win_amd64.pyd" % sys.version_info[:2],
                "api/thosttraderapi_se.dll", "api/thostmduserapi_se.dll"):
        assert os.path.exists(os.path.join(VENDOR_PKG, *rel.split("/"))), rel


@pytest.mark.skipif(not _has_vendor() or "vnpy_ctp" in sys.modules,
                    reason="vendor 未就绪，或 vnpy_ctp 已被本进程加载（pyd 加载后无法替换）")
def test_prefer_vendor_puts_it_first(monkeypatch):
    monkeypatch.setattr(sys, "path", list(sys.path))
    monkeypatch.setattr(sys, "frozen", False, raising=False)
    monkeypatch.setattr(cs, "_ctp_source", "")
    assert cs._prefer_vendor_ctp() == "vendor"
    assert os.path.normcase(sys.path[0]) == os.path.normcase(cs._VENDOR_DIR)


def test_prefer_vendor_falls_back_when_missing(monkeypatch, tmp_path):
    """vendor 目录不完整时回退到系统安装版，不改 sys.path。"""
    monkeypatch.setattr(sys, "path", list(sys.path))
    monkeypatch.setattr(sys, "frozen", False, raising=False)
    monkeypatch.setattr(cs, "_ctp_source", "")
    monkeypatch.setattr(cs, "_VENDOR_DIR", str(tmp_path))
    monkeypatch.delitem(sys.modules, "vnpy_ctp", raising=False)
    before = list(sys.path)
    assert cs._prefer_vendor_ctp() == "site-packages"
    assert sys.path == before


@pytest.mark.parametrize("version, module_dir, expected", [
    # 开发模式：从 backend/vendor 加载
    ("v6.7.10_CP_20250415 16:09:49.9994", os.path.join(cs._VENDOR_DIR, "vnpy_ctp"), "vendor"),
    # 打包后：vendor 版被收进 _internal/vnpy_ctp，目录不在 vendor 下，靠内置评测版的版本串认
    # （防止误判成系统旧版：之前就出过「打包后误判为 site-packages」的 bug）
    ("v6.7.10_CP_20250415 16:09:49.9994", r"C:\app\backend-dist\_internal\vnpy_ctp", "vendor"),
    # 更新的 API（6.7.13 P1 起）也按 vendor 级处理
    ("v6.7.13_P1_20261103 15:28:05.13731", r"C:\app\backend-dist\_internal\vnpy_ctp", "vendor"),
    ("v6.7.14_20270101 10:00:00.1", r"C:\app\backend-dist\_internal\vnpy_ctp", "vendor"),
    # 系统安装的旧版：目录不在 vendor 下，也不是内置评测版
    ("v6.7.11_20250617 16:22:00.10369", r"C:\Python\Lib\site-packages\vnpy_ctp", "site-packages"),
    ("v6.7.0_20230209 10:00:00.1", r"C:\Python\Lib\site-packages\vnpy_ctp", "site-packages"),
    # 版本串读不出来时不能乱判成新版
    ("", r"C:\Python\Lib\site-packages\vnpy_ctp", "site-packages"),
    ("garbage", r"C:\Python\Lib\site-packages\vnpy_ctp", "site-packages"),
])
def test_detect_build_by_loaded_module(monkeypatch, version, module_dir, expected):
    monkeypatch.setattr(cs, "_ctp_source", "")
    assert cs._detect_ctp_build(version, module_dir) == expected
    assert cs._ctp_source == expected


def test_collect_warning_follows_detected_build(monkeypatch):
    """回归：打包运行时 _prefer_vendor_ctp 不改来源，旧逻辑会把它当旧版继续检测 wmic 并误报。
    现在按实际加载的 API 版本判断，6.7.13 不再检测 wmic。"""
    import subprocess
    monkeypatch.setattr(cs.os, "name", "nt")

    def boom(*a, **k):
        raise AssertionError("6.7.13 及以上不应再检测 wmic")
    monkeypatch.setattr(subprocess, "run", boom)
    cs._detect_ctp_build("v6.7.13_P1_20261103 15:28:05.13731", r"C:\app\backend-dist\_internal\vnpy_ctp")
    assert cs._collect_warning() == ""


def test_prefer_vendor_skipped_when_frozen(monkeypatch):
    """打包后由 PyInstaller 收集 vendor 版，运行时不动 sys.path。"""
    monkeypatch.setattr(sys, "path", list(sys.path))
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setattr(cs, "_ctp_source", "")
    monkeypatch.delitem(sys.modules, "vnpy_ctp", raising=False)
    before = list(sys.path)
    assert cs._prefer_vendor_ctp() == "site-packages"
    assert sys.path == before


def test_bundled_cp_build_depends_on_wmic(monkeypatch):
    """内置的 6.7.10 CP 采集库只会调 wmic，所以即使来源是 vendor，也必须走 wmic 垫片 / 检测流程。"""
    monkeypatch.setattr(cs, "_ctp_source", "")
    cs._detect_ctp_build("v6.7.10_CP_20250415 16:09:49.9994", r"C:\app\backend-dist\_internal\vnpy_ctp")
    assert cs._ctp_source == "vendor"
    assert cs._collect_needs_wmic() is True
    cs._detect_ctp_build("v6.7.13_P1_20261103 15:28:05.13731", r"C:\app\backend-dist\_internal\vnpy_ctp")
    assert cs._collect_needs_wmic() is False
    cs._detect_ctp_build("", r"C:\Python\Lib\site-packages\vnpy_ctp")
    assert cs._collect_needs_wmic() is True      # 版本读不出来时按依赖 wmic 处理


@pytest.mark.skipif(not _has_vendor(), reason="vendor 版 vnpy_ctp 未就绪")
def test_vendor_dll_is_cp_build():
    """内置 DLL 必须是官方评测版（CP）：版本串带 _CP_，且含评测采集库标识 sfit_tst。"""
    with open(os.path.join(VENDOR_PKG, "api", "thosttraderapi_se.dll"), "rb") as f:
        data = f.read()
    assert b"v6.7.10_CP_" in data
    assert b"sfit_tst_" in data


@pytest.mark.skipif(not _has_vendor(), reason="vendor 版 vnpy_ctp 未就绪")
def test_vendor_wmic_shim_present():
    """6.7.10 CP 采集库只会调 wmic：垫片可执行文件和源码必须随 vendor 一起入库。"""
    d = os.path.join(cs._VENDOR_DIR, "wmic_shim")
    assert os.path.isfile(os.path.join(d, "wmic.exe"))
    assert os.path.isfile(os.path.join(d, "wmic.c"))