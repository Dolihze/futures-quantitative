"""命令行脚本 scripts/backup_data.py：用 main(argv) 直接调用，全部在 tmp_path 沙盒里，不碰真实数据。"""
import os
import sys

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "scripts"))
import backup_data as cli  # noqa: E402

from backend.core import copy_trading, record_store, settings_store  # noqa: E402

_REAL_BACKEND_RUNNING = cli.backend_running      # autouse fixture 会临时替换它，真实现留一份给专门测它的用例


@pytest.fixture(autouse=True)
def _sandbox(tmp_path, monkeypatch):
    monkeypatch.setenv("DEPTH_FILES_DIR", str(tmp_path / "depth_files"))
    monkeypatch.setenv("REVIEW_FILES_DIR", str(tmp_path / "review_files"))
    (tmp_path / "depth_files" / "store").mkdir(parents=True)
    (tmp_path / "review_files").mkdir()
    monkeypatch.setattr(cli, "backend_running", lambda: None)          # 默认：软件没开
    copy_trading.engine.running = False
    copy_trading.engine.records.clear()
    yield
    copy_trading.engine.running = False
    copy_trading.engine.records.clear()


def seed(tmp_path):
    settings_store.set("depth.watchlist", ["rb2610"])
    record_store.add(1.0, "2026-12-01", "b", "u", {"symbol": "rb2610", "status": "ok", "message": "R1"})
    (tmp_path / "review_files" / "a.xlsx").write_bytes(b"EXCEL")
    (tmp_path / "depth_files" / "store" / "rb2610_20261001.npz").write_bytes(b"NPZ" * 5)


def test_export_inspect_import_roundtrip(tmp_path, capsys):
    seed(tmp_path)
    pkg = str(tmp_path / "b.zip")
    assert cli.main(["export", pkg, "--with-depth"]) == 0
    assert os.path.getsize(pkg) > 0

    assert cli.main(["inspect", pkg]) == 0
    out = capsys.readouterr().out
    assert "复盘文件：1 个" in out and "行情数据：1 份" in out and "credentials.db" in out

    settings_store.set("depth.watchlist", ["CHANGED"])
    assert cli.main(["import", pkg, "--yes"]) == 0
    assert settings_store.get("depth.watchlist") == ["rb2610"]
    assert "已备份到" in capsys.readouterr().out


def test_export_refuses_to_overwrite_without_force(tmp_path, capsys):
    pkg = tmp_path / "b.zip"
    pkg.write_bytes(b"precious")
    assert cli.main(["export", str(pkg)]) == 1
    assert pkg.read_bytes() == b"precious"
    assert cli.main(["export", str(pkg), "--force"]) == 0
    assert pkg.read_bytes() != b"precious"


def test_export_without_flag_omits_depth(tmp_path, capsys):
    seed(tmp_path)
    pkg = str(tmp_path / "b.zip")
    cli.main(["export", pkg])
    cli.main(["inspect", pkg])
    assert "行情数据：未包含" in capsys.readouterr().out


def test_import_replace_flag(tmp_path):
    seed(tmp_path)
    pkg = str(tmp_path / "b.zip")
    cli.main(["export", pkg])
    settings_store.set("local.only", 1)
    assert cli.main(["import", pkg, "--replace", "--yes"]) == 0
    assert settings_store.get("local.only") is None


def test_import_refuses_while_software_is_running(tmp_path, monkeypatch, capsys):
    seed(tmp_path)
    pkg = str(tmp_path / "b.zip")
    cli.main(["export", pkg])
    settings_store.set("depth.watchlist", ["KEEP"])
    monkeypatch.setattr(cli, "backend_running", lambda: 5000)
    assert cli.main(["import", pkg, "--yes"]) == 1                      # 即使 --yes 也不能绕过
    assert "请先关闭软件" in capsys.readouterr().out
    assert settings_store.get("depth.watchlist") == ["KEEP"]


def test_import_asks_for_confirmation_and_cancel_changes_nothing(tmp_path, monkeypatch):
    seed(tmp_path)
    pkg = str(tmp_path / "b.zip")
    cli.main(["export", pkg])
    settings_store.set("depth.watchlist", ["KEEP"])
    monkeypatch.setattr("builtins.input", lambda prompt="": "no")
    assert cli.main(["import", pkg]) == 1
    assert settings_store.get("depth.watchlist") == ["KEEP"]
    monkeypatch.setattr("builtins.input", lambda prompt="": "YES")
    assert cli.main(["import", pkg]) == 0
    assert settings_store.get("depth.watchlist") == ["rb2610"]


def test_bad_package_is_reported_not_crashed(tmp_path, capsys):
    bad = tmp_path / "bad.zip"
    bad.write_bytes(b"nope")
    for cmd in ("inspect", "import"):
        assert cli.main([cmd, str(bad)] + (["--yes"] if cmd == "import" else [])) == 1
        assert "失败" in capsys.readouterr().out
    assert cli.main(["inspect", str(tmp_path / "missing.zip")]) == 1


def test_bad_arguments_exit_with_usage_error():
    with pytest.raises(SystemExit) as e:
        cli.main([])
    assert e.value.code == 2
    with pytest.raises(SystemExit) as e:
        cli.main(["import"])
    assert e.value.code == 2


def test_backend_running_detects_a_listening_port(monkeypatch):
    import socket
    # autouse 把 backend_running 换成了「软件没开」；这里要测真实现，所以换回原函数（不用 undo()：它会连环境变量隔离一起撤掉）
    monkeypatch.setattr(cli, "backend_running", _REAL_BACKEND_RUNNING)
    srv = socket.socket()
    srv.bind(("127.0.0.1", 0))
    srv.listen(1)
    port = srv.getsockname()[1]
    monkeypatch.setenv("BACKEND_PORT", str(port))
    try:
        # 默认端口 5000 在开发机上可能真有后端在跑，所以只断言「检查清单里有我开的端口」且「能检测到有东西在监听」
        assert port in cli.backend_ports()
        assert cli.backend_running() is not None
    finally:
        srv.close()


def test_backend_running_returns_none_when_nothing_listens(monkeypatch):
    monkeypatch.setattr(cli, "backend_running", _REAL_BACKEND_RUNNING)
    monkeypatch.setattr(cli, "backend_ports", lambda: [])
    assert cli.backend_running() is None


def test_backend_ports_includes_default_and_env_port(monkeypatch):
    monkeypatch.delenv("BACKEND_PORT", raising=False)
    assert cli.backend_ports() == [5000]
    monkeypatch.setenv("BACKEND_PORT", "6123")
    assert cli.backend_ports() == [5000, 6123]
    monkeypatch.setenv("BACKEND_PORT", "5000")
    assert cli.backend_ports() == [5000]
    monkeypatch.setenv("BACKEND_PORT", "abc")
    assert cli.backend_ports() == [5000]
