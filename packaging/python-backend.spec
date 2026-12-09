# -*- mode: python ; coding: utf-8 -*-
# 后端打包定义（onedir）。入口：npm run backend:build
#
# 为什么用 onedir 而不是 onefile：
#   onefile 每次启动都要把全部依赖解压到临时目录（pandas/vnpy 体积大，要十几秒到几十秒）；
#   onedir 在安装时就已展开，启动只是加载，几秒内可用。
#
# 输出：src-tauri/backend-dist/python-backend[.exe] 及其 _internal/，由 tauri.conf.json 的 resources 打进安装包。
from pathlib import Path

import sys

from PyInstaller.utils.hooks import collect_all, collect_submodules

# SPECPATH 是本 spec 所在目录（packaging/），项目根在上一级
ROOT = Path(SPECPATH).resolve().parent

# 内置两套 vnpy_ctp（同名包 / 同名 DLL，一个进程只能加载一套，运行时由 backend/core/ctp_service.py 按配置选）：
#   backend/vendor/prod/vnpy_ctp  CTP API 6.7.13 P1 生产版（默认；SimNow、期货公司生产 / 仿真前置）
#   backend/vendor/eval/vnpy_ctp  CTP API 6.7.10 CP 看穿式监管评测版（只能连评测前置）
# 不能用 collect_all('vnpy_ctp')：同名包只能收一份。两套都当作普通数据目录原样拷到 _internal/ctp_prod、_internal/ctp_eval，
# 运行时把对应目录插到 sys.path 最前再导入；PyInstaller 分析不到这种动态导入，所以把 gateway 依赖的模块列进 hiddenimports。
# 任何一套缺少当前 Python 版本对应的 pyd / dll 时直接让打包失败，避免打出一个无法登录的安装包。
# 另外收集 wmic 兼容垫片（backend/vendor/wmic_shim/wmic.exe）：评测版 6.7.10 CP 的采集库只会调 wmic，
# 系统没有 wmic 时登录前由 backend/core/wmic_shim.py 把它加进本进程 PATH（生产版不需要）。
VENDOR = ROOT / 'backend' / 'vendor'
_tag = f'cp{sys.version_info.major}{sys.version_info.minor}-win_amd64.pyd'
_required = [f'vnctptd.{_tag}', f'vnctpmd.{_tag}', 'thosttraderapi_se.dll', 'thostmduserapi_se.dll']
ctp_datas = []
for _mode in ('prod', 'eval'):
    _pkg_dir = VENDOR / _mode / 'vnpy_ctp'
    _missing = [f for f in _required if not (_pkg_dir / 'api' / f).exists()]
    if _missing:
        raise SystemExit(f'[spec] {_mode} 版 vnpy_ctp 不完整（{_pkg_dir / "api"}），缺少：{", ".join(_missing)}。'
                         f'该组件仅提供 Windows x64 + 对应 Python 版本的编译产物')
    for _f in _pkg_dir.rglob('*'):
        if _f.is_file() and '__pycache__' not in _f.parts:
            ctp_datas.append((str(_f), str(Path(f'ctp_{_mode}') / 'vnpy_ctp' / _f.parent.relative_to(_pkg_dir))))
    print(f'[spec] 收集 {_mode} 版 vnpy_ctp：{_pkg_dir}')

datas = [(str(ROOT / 'data'), 'data')] + ctp_datas
# wmic 兼容垫片：打进 _internal/wmic_shim/，运行时由 backend/core/wmic_shim.py 查找
_SHIM = ROOT / 'backend' / 'vendor' / 'wmic_shim' / 'wmic.exe'
if _SHIM.exists():
    datas += [(str(_SHIM), 'wmic_shim')]
    print(f'[spec] 收集 wmic 垫片：{_SHIM}')
else:
    print('[spec] 未找到 wmic 垫片，打包后无 wmic 的机器上序列号会采集为空')
binaries = []
hiddenimports = ['vnpy.trader.engine', 'vnpy.trader.setting', 'vnpy.trader.event']
hiddenimports += collect_submodules('talib')
# vnpy_ctp 的网关（运行时从 _internal/ctp_<mode> 导入）依赖的第三方模块：PyInstaller 看不到动态导入，显式声明
hiddenimports += ['vnpy.event', 'vnpy.trader.constant', 'vnpy.trader.gateway', 'vnpy.trader.object',
                  'vnpy.trader.utility', 'zoneinfo']
# 交易日历（backend/services/calendar_service.py）：akshare 的 tool_trade_date_hist_sina 用 py_mini_racer 执行 JS 解码，
# 需要它的 mini_racer.dll / icudtl.dat。akshare 的 __init__ 会导入全部子模块，所以用 collect_all 带全依赖；
# 它在 calendar_service 里是延迟导入的，只有真联网拉日历时才会加载，不拖慢后端启动。
for _pkg in ('akshare', 'py_mini_racer'):
    _ret = collect_all(_pkg)
    datas += _ret[0]
    binaries += _ret[1]
    hiddenimports += _ret[2]

a = Analysis(
    [str(ROOT / 'backend' / 'app.py')],
    pathex=[str(ROOT)],
    binaries=binaries,
    datas=datas,
    hiddenimports=hiddenimports,
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=['torch', 'tensorflow', 'matplotlib'],
    noarchive=False,
    optimize=0,
)
pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,   # onedir：二进制与数据交给下面的 COLLECT
    name='python-backend',
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,               # UPX 压缩会拖慢加载，还常触发杀软误报
    console=True,
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
)

coll = COLLECT(
    exe,
    a.binaries,
    a.datas,
    strip=False,
    upx=False,
    name='python-backend',
)
