"""vendor 版 vnpy_ctp（CTP API 6.7.10 CP，官方评测版）的加载与完整性。不连接任何前置。"""
import os
import sys

import pytest

from backend.core import ctp_service as cs

VENDOR_PKG = os.path.join(cs._VENDOR_DIR, "vnpy_ctp")
_TAG = "cp%d%d-win_amd64.pyd" % sys.version_info[:2]
PYD = f"vnctptd.{_TAG}"


def _has_vendor():
    return all(os.path.exists(os.path.join(VENDOR_PKG, "api", f)) for f in (
        PYD, f"vnctpmd.{_TAG}", "thosttraderapi_se.dll", "thostmduserapi_se.dll"))


def test_vendor_dir_is_next_to_backend():
    assert os.path.basename(cs._VENDOR_DIR) == "vendor"
    assert os.path.isdir(os.path.dirname(cs._VENDOR_DIR))


@pytest.mark.skipif(not _has_vendor(), reason="vendor 版 vnpy_ctp 未就绪（需在 Windows + 当前 Python 版本下编译）")
def test_vendor_files_complete():
    """pyd / dll / Python 层都在。"""
    for rel in ("__init__.py", "api/__init__.py", "api/ctp_constant.py", "gateway/__init__.py", "gateway/ctp_gateway.py",
                f"api/{PYD}", f"api/vnctpmd.{_TAG}",
                "api/thosttraderapi_se.dll", "api/thostmduserapi_se.dll"):
        assert os.path.exists(os.path.join(VENDOR_PKG, *rel.split("/"))), rel


@pytest.mark.skipif(not _has_vendor() or "vnpy_ctp" in sys.modules,
                    reason="vendor 未就绪，或 vnpy_ctp 已被本进程加载（pyd 加载后无法替换）")
def test_prefer_vendor_puts_it_first(monkeypatch):
    monkeypatch.setattr(sys, "path", [p for p in sys.path if os.path.normcase(p) != os.path.normcase(cs._VENDOR_DIR)])
    monkeypatch.setattr(sys, "frozen", False, raising=False)
    cs._prefer_vendor_ctp()
    assert os.path.normcase(sys.path[0]) == os.path.normcase(cs._VENDOR_DIR)


def test_prefer_vendor_raises_when_missing(monkeypatch, tmp_path):
    """vendor 目录不完整时直接报错，不回退到 pip 安装的 vnpy_ctp，也不改 sys.path。"""
    monkeypatch.setattr(sys, "path", list(sys.path))
    monkeypatch.setattr(sys, "frozen", False, raising=False)
    monkeypatch.setattr(cs, "_VENDOR_DIR", str(tmp_path))
    monkeypatch.delitem(sys.modules, "vnpy_ctp", raising=False)
    before = list(sys.path)
    with pytest.raises(ImportError, match="6.7.10 CP"):
        cs._prefer_vendor_ctp()
    assert sys.path == before


def test_prefer_vendor_skipped_when_frozen(monkeypatch, tmp_path):
    """打包后由 PyInstaller 收集 vendor 版，运行时不检查目录、不动 sys.path。"""
    monkeypatch.setattr(sys, "path", list(sys.path))
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setattr(cs, "_VENDOR_DIR", str(tmp_path))      # 目录是空的也不应报错
    monkeypatch.delitem(sys.modules, "vnpy_ctp", raising=False)
    before = list(sys.path)
    cs._prefer_vendor_ctp()
    assert sys.path == before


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
