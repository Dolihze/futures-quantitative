"""wmic 兼容垫片：让只会调 wmic 的 CTP 采集库在没有 wmic.exe 的 Windows 上也能采到序列号。

背景：CTP 交易 API 6.7.10 CP 内置的穿透式采集库（sfit_*_1.0_20220124_1468）登录时用 CreateProcess
执行三条命令，采集 CPU / 主板 BIOS / 硬盘序列号并上报：
    wmic CPU get ProcessorID
    wmic bios get serialnumber
    wmic diskdrive get serialnumber
Windows 11 24H2 起 wmic.exe 默认不再安装（微软 2026 年 8 月起彻底移除），三条命令执行不了，序列号采集为空。

做法：backend/vendor/wmic_shim/wmic.exe（源码 wmic.c）只实现上面三条命令，数据来自 WMI
（PowerShell Get-CimInstance，和原生 wmic 同一数据源），输出格式与原生 wmic 一致。
本模块在登录前把它所在目录追加到【本进程】PATH 末尾：
    * 只影响本进程及其子进程，不改系统 PATH、不碰注册表、不需要管理员权限；
    * 追加在末尾，系统自带 wmic 存在时仍然优先用系统的；系统有 wmic 时根本不注入。

采集库按名字 "wmic" 通过 CreateProcess 启动，Windows 会在 PATH 里查找，所以只需要 PATH 能找到 wmic.exe。
"""
import os
import shutil
import sys

_SHIM_NAME = "wmic.exe"


def shim_dir():
    """垫片所在目录。打包后在 _internal/wmic_shim（由 spec 收集），开发时在 backend/vendor/wmic_shim。"""
    here = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))     # backend/
    candidates = [os.path.join(here, "vendor", "wmic_shim")]
    base = getattr(sys, "_MEIPASS", "")
    if base:
        candidates.insert(0, os.path.join(base, "wmic_shim"))
    for d in candidates:
        if os.path.isfile(os.path.join(d, _SHIM_NAME)):
            return d
    return ""


def system_has_wmic():
    """系统（含已有 PATH）里是否已经有可用的 wmic.exe。"""
    return bool(shutil.which("wmic"))


def ensure_wmic():
    """必要时把垫片目录追加到本进程 PATH。返回 (状态, 说明)，状态：
        "system"  系统自带 wmic，无需垫片
        "shim"    已注入垫片
        "missing" 系统没有 wmic，垫片文件也找不到（序列号会采集为空）
        "skip"    非 Windows，不处理
    重复调用是安全的（已注入过不会重复追加）。"""
    if os.name != "nt":
        return "skip", "非 Windows，不需要 wmic 垫片"
    if system_has_wmic():
        d = shim_dir()
        # 垫片目录已经在 PATH 里（之前注入过）时 which 也能找到，这里区分一下，方便日志说清楚
        if d and _norm(d) in [_norm(p) for p in os.environ.get("PATH", "").split(os.pathsep) if p]:
            return "shim", f"wmic 垫片已生效：{os.path.join(d, _SHIM_NAME)}"
        return "system", "系统自带 wmic，无需垫片"
    d = shim_dir()
    if not d:
        return "missing", "系统没有 wmic，且找不到内置的 wmic 垫片（backend/vendor/wmic_shim/wmic.exe）"
    os.environ["PATH"] = os.environ.get("PATH", "") + os.pathsep + d      # 追加在末尾：系统 wmic 优先
    return "shim", f"系统没有 wmic，已启用内置 wmic 垫片：{os.path.join(d, _SHIM_NAME)}"


def _norm(p):
    return os.path.normcase(os.path.normpath(p.strip().rstrip("\\/")))
