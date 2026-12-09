"""内置两套 vnpy_ctp（prod 生产版 6.7.13 P1 / eval 评测版 6.7.10 CP）的选择、加载与完整性。不连接任何前置。"""
import os
import sys

import pytest

from backend.core import ctp_service as cs

_TAG = "cp%d%d-win_amd64.pyd" % sys.version_info[:2]
PYD = f"vnctptd.{_TAG}"
MODES = ("prod", "eval")


def _pkg(mode):
    return os.path.join(cs._VENDOR_DIR, mode, "vnpy_ctp")


def _has_vendor(mode):
    return all(os.path.exists(os.path.join(_pkg(mode), "api", f)) for f in (
        PYD, f"vnctpmd.{_TAG}", "thosttraderapi_se.dll", "thostmduserapi_se.dll"))


@pytest.fixture(autouse=True)
def _clean_mode(monkeypatch, tmp_path):
    """每个用例都不读真实的环境变量 / 数据目录配置，也不被前一个用例遗留的模式影响。"""
    monkeypatch.delenv(cs.CTP_MODE_ENV, raising=False)
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))
    monkeypatch.setattr(cs, "_ctp_mode", "")


def test_vendor_dir_is_next_to_backend():
    assert os.path.basename(cs._VENDOR_DIR) == "vendor"
    assert os.path.isdir(os.path.dirname(cs._VENDOR_DIR))


@pytest.mark.parametrize("mode", MODES)
@pytest.mark.skipif(not all(_has_vendor(m) for m in MODES),
                    reason="vendor 版 vnpy_ctp 未就绪（需在 Windows + 当前 Python 版本下编译）")
def test_vendor_files_complete(mode):
    """pyd / dll / Python 层都在。"""
    for rel in ("__init__.py", "api/__init__.py", "api/ctp_constant.py", "gateway/__init__.py", "gateway/ctp_gateway.py",
                f"api/{PYD}", f"api/vnctpmd.{_TAG}",
                "api/thosttraderapi_se.dll", "api/thostmduserapi_se.dll"):
        assert os.path.exists(os.path.join(_pkg(mode), *rel.split("/"))), f"{mode}/{rel}"


@pytest.mark.skipif(not _has_vendor("eval"), reason="eval 版 vnpy_ctp 未就绪")
def test_eval_dll_is_cp_build():
    """评测版 DLL 必须是官方评测版（CP）：版本串带 _CP_，且含评测采集库标识 sfit_tst。"""
    with open(os.path.join(_pkg("eval"), "api", "thosttraderapi_se.dll"), "rb") as f:
        data = f.read()
    assert b"v6.7.10_CP_" in data
    assert b"sfit_tst_" in data


@pytest.mark.skipif(not _has_vendor("prod"), reason="prod 版 vnpy_ctp 未就绪")
def test_prod_dll_is_not_eval_build():
    """生产版 DLL 不能是评测版：否则 SimNow / 生产前置会握手失败（decode err）。"""
    with open(os.path.join(_pkg("prod"), "api", "thosttraderapi_se.dll"), "rb") as f:
        data = f.read()
    assert b"v6.7.13_P1_" in data
    assert b"sfit_tst_" not in data
    assert b"v6.7.10_CP_" not in data


@pytest.mark.skipif(not _has_vendor("eval"), reason="eval 版 vnpy_ctp 未就绪")
def test_vendor_wmic_shim_present():
    """评测版 6.7.10 CP 采集库只会调 wmic：垫片可执行文件和源码必须随 vendor 一起入库。"""
    d = os.path.join(cs._VENDOR_DIR, "wmic_shim")
    assert os.path.isfile(os.path.join(d, "wmic.exe"))
    assert os.path.isfile(os.path.join(d, "wmic.c"))


# ---- 模式选择 ----

def test_default_mode_is_prod():
    assert cs.configured_api_mode() == cs.CTP_MODE_PROD


def test_mode_from_env(monkeypatch):
    monkeypatch.setenv(cs.CTP_MODE_ENV, "EVAL")
    assert cs.configured_api_mode() == cs.CTP_MODE_EVAL


def test_mode_from_file(tmp_path):
    path = cs._mode_file_path()
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        f.write("eval\n")
    assert cs.configured_api_mode() == cs.CTP_MODE_EVAL


def test_env_overrides_file(monkeypatch):
    path = cs._mode_file_path()
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        f.write("eval")
    monkeypatch.setenv(cs.CTP_MODE_ENV, "prod")
    assert cs.configured_api_mode() == cs.CTP_MODE_PROD


def test_unknown_mode_falls_back_to_prod(monkeypatch):
    monkeypatch.setenv(cs.CTP_MODE_ENV, "abc")
    assert cs.configured_api_mode() == cs.CTP_MODE_PROD


def test_loaded_mode_wins_over_config(monkeypatch):
    """vnpy_ctp 一旦加载就换不掉：get_api_mode 返回实际加载的那套，而不是后来改的配置。"""
    monkeypatch.setattr(cs, "_ctp_mode", cs.CTP_MODE_PROD)
    monkeypatch.setenv(cs.CTP_MODE_ENV, "eval")
    assert cs.get_api_mode() == cs.CTP_MODE_PROD


def test_required_mode_for_broker_config():
    assert cs.required_mode_for({"environment": "测试"}) == cs.CTP_MODE_EVAL
    assert cs.required_mode_for({"environment": "实盘"}) == cs.CTP_MODE_PROD
    assert cs.required_mode_for({}) == cs.CTP_MODE_PROD


def test_mismatch_message(monkeypatch):
    monkeypatch.setattr(cs, "_ctp_mode", cs.CTP_MODE_EVAL)
    msg = cs._mode_mismatch_message({"environment": "实盘"})      # 评测版去连 SimNow
    assert cs.CTP_MODE_ENV in msg and "prod" in msg and "重新启动" in msg
    assert cs._mode_mismatch_message({"environment": "测试"}) == ""

    monkeypatch.setattr(cs, "_ctp_mode", cs.CTP_MODE_PROD)
    assert "eval" in cs._mode_mismatch_message({"environment": "测试"})  # 生产版去连评测系统
    assert cs._mode_mismatch_message({"environment": "实盘"}) == ""


def test_connect_refuses_when_mode_mismatches(monkeypatch):
    """所选环境和已加载的 API 不匹配：不启动 CTP，直接返回明确提示（而不是等 20 秒后报「前置无响应」）。"""
    monkeypatch.setattr(cs, "_ctp_mode", cs.CTP_MODE_EVAL)
    monkeypatch.setattr(cs, "_broker_configs", {"simnow": {
        "broker_id": "9999", "td_address": "tcp://1.2.3.4:1", "md_address": "tcp://1.2.3.4:2",
        "environment": "实盘"}})

    def boom():
        raise AssertionError("不应加载 vnpy")
    monkeypatch.setattr(cs, "_import_vnpy", boom)
    session, err = cs._connect("simnow", "u", "p")
    assert session is None
    assert cs.CTP_MODE_ENV in err


# ---- 加载路径 ----

@pytest.mark.parametrize("mode", MODES)
def test_prefer_vendor_puts_selected_mode_first(monkeypatch, mode):
    if not _has_vendor(mode) or "vnpy_ctp" in sys.modules:
        pytest.skip("vendor 未就绪，或 vnpy_ctp 已被本进程加载（pyd 加载后无法替换）")
    monkeypatch.setattr(sys, "path", list(sys.path))
    monkeypatch.setattr(sys, "frozen", False, raising=False)
    monkeypatch.setenv(cs.CTP_MODE_ENV, mode)
    cs._prefer_vendor_ctp()
    assert os.path.normcase(sys.path[0]) == os.path.normcase(os.path.join(cs._VENDOR_DIR, mode))
    assert cs.get_api_mode() == mode


def test_prefer_vendor_raises_when_missing(monkeypatch, tmp_path):
    """vendor 目录不完整时直接报错，不回退到 pip 安装的 vnpy_ctp / 另一套 API，也不改 sys.path。"""
    monkeypatch.setattr(sys, "path", list(sys.path))
    monkeypatch.setattr(sys, "frozen", False, raising=False)
    monkeypatch.setattr(cs, "_VENDOR_DIR", str(tmp_path))
    monkeypatch.delitem(sys.modules, "vnpy_ctp", raising=False)
    before = list(sys.path)
    with pytest.raises(ImportError, match="缺少内置的 CTP API"):
        cs._prefer_vendor_ctp()
    assert sys.path == before
    assert cs._ctp_mode == ""


@pytest.mark.parametrize("mode", MODES)
def test_prefer_vendor_frozen_uses_meipass_dir(monkeypatch, tmp_path, mode):
    """打包后两套分别在 _internal/ctp_prod、_internal/ctp_eval：按配置把对应目录插到 sys.path 最前。"""
    root = tmp_path / f"ctp_{mode}"
    (root / "vnpy_ctp").mkdir(parents=True)
    monkeypatch.setattr(sys, "path", list(sys.path))
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setattr(sys, "_MEIPASS", str(tmp_path), raising=False)
    monkeypatch.delitem(sys.modules, "vnpy_ctp", raising=False)
    monkeypatch.setenv(cs.CTP_MODE_ENV, mode)
    cs._prefer_vendor_ctp()
    assert os.path.normcase(sys.path[0]) == os.path.normcase(str(root))
    assert cs.get_api_mode() == mode


def test_prefer_vendor_frozen_raises_when_dir_missing(monkeypatch, tmp_path):
    monkeypatch.setattr(sys, "path", list(sys.path))
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setattr(sys, "_MEIPASS", str(tmp_path), raising=False)
    monkeypatch.delitem(sys.modules, "vnpy_ctp", raising=False)
    with pytest.raises(ImportError, match="找不到 CTP API"):
        cs._prefer_vendor_ctp()
