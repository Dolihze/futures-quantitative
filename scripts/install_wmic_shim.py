#!/usr/bin/env python3
"""把 wmic 兼容层（scripts/wmic_shim.py）打包成 wmic.exe 并加入「用户 PATH」。

不需要管理员权限，不碰系统目录，随时可卸载。

用法：
    python scripts/install_wmic_shim.py             # 打包 + 安装
    python scripts/install_wmic_shim.py --uninstall # 从 PATH 移除并删除安装目录

安装目录：%LOCALAPPDATA%\\futures-quantitative\\wmic-shim\\wmic.exe
装好后需要【重启后端 / Tauri 应用】，让进程拿到新的 PATH。
"""
import os
import shutil
import subprocess
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SHIM_SRC = os.path.join(ROOT, "scripts", "wmic_shim.py")
BUILD_DIR = os.path.join(ROOT, "build", "wmic-shim")
INSTALL_DIR = os.path.join(os.environ.get("LOCALAPPDATA", ""), "futures-quantitative", "wmic-shim")


def _user_path():
    import winreg
    with winreg.OpenKey(winreg.HKEY_CURRENT_USER, "Environment", 0, winreg.KEY_READ) as k:
        try:
            return winreg.QueryValueEx(k, "Path")[0]
        except FileNotFoundError:
            return ""


def _set_user_path(value):
    import winreg
    with winreg.OpenKey(winreg.HKEY_CURRENT_USER, "Environment", 0, winreg.KEY_SET_VALUE) as k:
        winreg.SetValueEx(k, "Path", 0, winreg.REG_EXPAND_SZ, value)
    # 广播环境变量已变化，新开的终端 / 进程能读到
    try:
        import ctypes
        ctypes.windll.user32.SendMessageTimeoutW(0xFFFF, 0x001A, 0, "Environment", 2, 5000, None)
    except Exception:  # noqa: BLE001
        pass


def _norm(p):
    return os.path.normcase(os.path.normpath(p.strip().rstrip("\\/")))


def install():
    if os.name != "nt":
        sys.exit("仅适用于 Windows")
    system_wmic = os.path.join(os.environ.get("SystemRoot", r"C:\Windows"), "System32", "wbem", "WMIC.exe")
    if os.path.exists(system_wmic):
        print("系统自带 WMIC.exe 已存在，无需安装。")
        return
    try:
        os.makedirs(BUILD_DIR, exist_ok=True)
        subprocess.check_call([
            sys.executable, "-m", "PyInstaller", "--onefile", "--console", "--noconfirm", "--clean",
            "--name", "wmic", "--distpath", os.path.join(BUILD_DIR, "dist"),
            "--workpath", os.path.join(BUILD_DIR, "work"), "--specpath", BUILD_DIR, SHIM_SRC,
        ])
        os.makedirs(INSTALL_DIR, exist_ok=True)
        shutil.copy2(os.path.join(BUILD_DIR, "dist", "wmic.exe"), os.path.join(INSTALL_DIR, "wmic.exe"))
    finally:
        shutil.rmtree(os.path.join(ROOT, "build"), ignore_errors=True)   # 打包中间产物不留在仓库里

    parts = [p for p in _user_path().split(";") if p.strip()]
    if not any(_norm(p) == _norm(INSTALL_DIR) for p in parts):
        parts.append(INSTALL_DIR)    # 追加在末尾：以后系统自带 WMIC 装好了，优先用系统的
        _set_user_path(";".join(parts))
    print(f"已安装：{os.path.join(INSTALL_DIR, 'wmic.exe')}（已加入用户 PATH）")
    print("请重启后端 / 应用，再用 ctp_eval 重新登录。")


def uninstall():
    parts = [p for p in _user_path().split(";") if p.strip()]
    kept = [p for p in parts if _norm(p) != _norm(INSTALL_DIR)]
    if len(kept) != len(parts):
        _set_user_path(";".join(kept))
    shutil.rmtree(INSTALL_DIR, ignore_errors=True)
    print("已卸载 wmic 兼容层。")


if __name__ == "__main__":
    uninstall() if "--uninstall" in sys.argv else install()
