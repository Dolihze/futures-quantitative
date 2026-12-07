#!/usr/bin/env python3
"""wmic.exe 兼容层（shim，俗称“垫片”）：用来替代 Windows 新版本里被移除的 wmic.exe。

背景：CTP 交易 API（thosttraderapi_se.dll）登录时用 CreateProcess 执行下面三条命令，
采集 CPU / 主板 BIOS / 硬盘序列号，作为穿透式监管的终端信息上报：
    wmic CPU get ProcessorID
    wmic bios get serialnumber
    wmic diskdrive get serialnumber
Windows 11 24H2 起 wmic.exe 默认不再安装，微软 2026 年 8 月起彻底移除，三条命令执行不了，序列号采集为空。

做法：本程序打包成同名的 wmic.exe，只实现上面三条命令。数据来自 WMI 服务（和原生 wmic 同一数据源，
这里用 PowerShell 的 CIM 查询取值），输出格式与原生 wmic 一致：表头行 + 值行，每行补两个空格，
换行用 \\r\\r\\n，结果之后再有一个空行。其他任何命令都返回退出码 1，不做别的事。

安装 / 卸载：python scripts/install_wmic_shim.py [--uninstall]
"""
import subprocess
import sys

# 命令行里的 (类别, 属性) 全部小写比较 -> (WMI 类名, 属性名)；属性名同时用作输出表头
_QUERIES = {
    ("cpu", "processorid"): ("Win32_Processor", "ProcessorId"),
    ("bios", "serialnumber"): ("Win32_BIOS", "SerialNumber"),
    ("diskdrive", "serialnumber"): ("Win32_DiskDrive", "SerialNumber"),
}


def _query(cls, prop):
    """用 PowerShell 取 WMI 值，返回字符串列表（去掉首尾空白，跳过空值）。"""
    ps = f"(Get-CimInstance {cls}).{prop} | ForEach-Object {{ $_ }}"
    proc = subprocess.run(
        ["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", ps],
        capture_output=True, timeout=30, creationflags=0x08000000,   # CREATE_NO_WINDOW：不闪黑框
    )
    out = proc.stdout.decode("utf-8", errors="ignore")
    return [ln.strip() for ln in out.splitlines() if ln.strip()]


def _write(text):
    sys.stdout.buffer.write(text.encode("utf-8"))
    sys.stdout.buffer.flush()


def main(argv):
    args = [a.lower() for a in argv[1:]]
    if len(args) != 3 or args[1] != "get" or (args[0], args[2]) not in _QUERIES:
        sys.stderr.write("wmic 兼容层仅支持：CPU get ProcessorID / bios get serialnumber / "
                         "diskdrive get serialnumber\n")
        return 1
    cls, prop = _QUERIES[(args[0], args[2])]
    values = _query(cls, prop)
    width = max([len(prop)] + [len(v) for v in values])
    lines = [prop.ljust(width) + "  "] + [v.ljust(width) + "  " for v in values]
    _write("\r\r\n".join(lines) + "\r\r\n\r\r\n")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
