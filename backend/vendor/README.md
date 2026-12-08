# backend/vendor

本目录放随项目入库的第三方组件，运行时由 `backend/core/ctp_service.py` 优先加载，打包时由 `packaging/python-backend.spec` 收集。
**项目不依赖 pip 安装的 `vnpy_ctp`**，只使用这里的一份。

## vnpy_ctp（CTP API 6.7.10 CP 评测版）

| 文件 | 来源 |
|---|---|
| `api/thosttraderapi_se.dll`、`api/thostmduserapi_se.dll` | 官方「看穿式监管评测版」包（`v6.7.10_CP_20250415_traderapi.zip`，64 位 Windows） |
| `api/vnctptd.cp314-win_amd64.pyd`、`api/vnctpmd.cp314-win_amd64.pyd` | 自己编译，脚本 `scripts/build_ctp_pyd.py` |
| `api/ctp_constant.py` | 用官方头文件重新生成，同上脚本 |
| `gateway/`、`__init__.py`、`api/__init__.py` | vnpy_ctp 6.7.11.4 的 Python 层，原样保留 |

加载 API 版本串应为 `v6.7.10_CP_20250415 16:09:49.9994`；`tests/test_ctp_vendor.py` 会校验 DLL 里带 `_CP_` 和 `sfit_tst_`。

### 为什么要自己编译

官方 vnpy_ctp 没有评测版对应的发布，评测版的结构体 / 接口和 vnpy_ctp 6.7.11.x 的绑定对不上
（6.7.10 CP 没有 `UserSession` 查询、没有 `LastLoginTime / ReserveInfo / ApplySrc` 字段，
`CreateFtdcTraderApi / CreateFtdcMdApi` 也没有 `bIsProductionMode` 参数），不能直接换 DLL。

### 重新编译（换 API 版本、换 Python 版本时）

前提：Windows、Visual Studio Build Tools（C++ 工具集）、`pip install pybind11`。

```
python scripts/build_ctp_pyd.py --api-dir "<官方包里的 64 位 Windows 目录>"
```

例：`...\v6.7.10_CP_20250415_winApi\traderapi\20250415_traderapi64_se_windows`。
脚本会下载 vnpy_ctp 6.7.11.4 源码包、换入官方头文件、打补丁、编译、重新生成常量、装配到本目录并核对 API 版本串。
补丁每一处都要求恰好命中一次，源码结构变了会直接报错。加 `--no-install` 只试编译，不改本目录。

- `.pyd` 文件名带 `cp314`（Python 3.14），升级 Python 次版本后必须重编，否则会因缺文件报错。
- 编译产物每次哈希都会变（时间戳），内容等价，没必要为了重编而提交二进制。

### 评测版和生产版不能混用

评测版 API 的采集库用评测密钥（`sfit_tst_*`），只能连评测前置；连生产前置会报 `Decrypt handshake data failed`。
上线生产时要换成生产版 API：

1. 向期货公司确认生产要求的 API 版本。
2. 从官方生产包取头文件 / DLL / lib，运行 `scripts/build_ctp_pyd.py`。脚本里的补丁是针对 6.7.10 CP 的，
   生产版结构体不同时需要同步调整 `patch_sources()`，并把 `EXPECT_VERSION_PREFIX` 改成新版本前缀。
3. 同步修改 `tests/test_ctp_vendor.py::test_vendor_dll_is_cp_build`（它断言必须是评测版）。
4. 如果生产版采集库不再依赖 wmic，可以删掉下面的 wmic 垫片。

## wmic_shim

6.7.10 CP 的采集库登录时用 `CreateProcess` 执行 `wmic CPU/bios/diskdrive get ...` 取序列号，
而 Windows 11 24H2 起系统不再带 `wmic.exe`。`wmic_shim/wmic.exe`（源码 `wmic.c`）只实现这三条命令，
数据来自 WMI，输出与原生 wmic 一致。登录前由 `backend/core/wmic_shim.py` 追加到本进程 PATH 末尾，系统有 wmic 时不启用。
