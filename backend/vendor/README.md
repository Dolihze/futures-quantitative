# backend/vendor

本目录放随项目入库的第三方组件，运行时由 `backend/core/ctp_service.py` 加载，打包时由 `packaging/python-backend.spec` 收集。
**项目不依赖 pip 安装的 `vnpy_ctp`**，只使用这里的两套。

## 两套 vnpy_ctp：生产版 / 评测版

| 目录 | CTP API | 用途 |
|---|---|---|
| `prod/vnpy_ctp` | 6.7.13 P1 生产版 | **默认**。SimNow、期货公司生产 / 仿真前置 |
| `eval/vnpy_ctp` | 6.7.10 CP 看穿式监管评测版 | 只能连评测前置（穿透测试） |

### 为什么要两套

采集库的认证密钥编译在 DLL 里：评测版用评测密钥（`sfit_tst_*`），只能连评测前置；用它连生产类前置（含 SimNow）
会握手解密失败：

```
[CTP] 行情接口报错，代码：4040，信息：CTP:API Front shake hand err: decode err
[CTP] 交易服务器连接断开，原因4097        （反复出现）
```

界面表现为「端口可连接，但 CTP 前置无响应」。反过来，生产版也连不了评测前置。

### 为什么不能同时用、怎么切换

两套的包名（`vnpy_ctp`）、DLL 名（`thosttraderapi_se.dll`）、pyd 名都相同，而 pyd / DLL 一旦加载进进程就换不掉，
所以**一个后端进程只能用其中一套**。选择发生在后端第一次导入 `vnpy_ctp` 时（第一次登录），之后改配置要**完全退出软件再启动**才生效。

选择顺序（`ctp_service.configured_api_mode()`）：

1. 环境变量 `CTP_API_MODE`（`prod` / `eval`）
2. 文件 `%LOCALAPPDATA%\futures-quantitative\ctp_api_mode.txt`，内容写 `prod` 或 `eval`
3. 默认 `prod`

期货公司配置（`data/ctp_brokers.json`）里 `environment` 为 `"测试"` 的（目前只有 `ctp_eval`）需要评测版，其余用生产版。
所选环境和已加载的 API 不匹配时，登录会立即返回提示（告诉你该设成什么、要重启），不会再等 20 秒后报「前置无响应」。

典型用法：日常用 SimNow 调试保持默认即可；做穿透测试前把 `CTP_API_MODE` 设成 `eval` 重启，测完删掉再重启。

### 目录内容

两套结构相同：

| 文件 | 来源 |
|---|---|
| `api/thosttraderapi_se.dll`、`api/thostmduserapi_se.dll` | 官方包，64 位 Windows |
| `api/vnctptd.cp314-win_amd64.pyd`、`api/vnctpmd.cp314-win_amd64.pyd` | 按对应版本头文件自己编译的绑定 |
| `api/ctp_constant.py` | 用对应版本头文件重新生成 |
| `gateway/`、`__init__.py`、`api/__init__.py` | vnpy_ctp 6.7.11.4 的 Python 层，原样保留（两套完全一致） |

加载 API 版本串：生产版 `v6.7.13_P1_20261103 ...`，评测版 `v6.7.10_CP_20250415 16:09:49.9994`；
`tests/test_ctp_vendor.py` 会校验评测版 DLL 带 `_CP_` 和 `sfit_tst_`，生产版不带。

打包后两套分别在 `_internal/ctp_prod`、`_internal/ctp_eval`，运行时把对应目录插到 `sys.path` 最前。

### 评测版为什么要自己编译

官方 vnpy_ctp 没有评测版对应的发布，评测版的结构体 / 接口和 vnpy_ctp 6.7.11.x 的绑定对不上
（6.7.10 CP 没有 `UserSession` 查询、没有 `LastLoginTime / ReserveInfo / ApplySrc` 字段，
`CreateFtdcTraderApi / CreateFtdcMdApi` 也没有 `bIsProductionMode` 参数），不能直接换 DLL。

### 重新编译评测版（换评测版本、换 Python 版本时）

前提：Windows、Visual Studio Build Tools（C++ 工具集）、`pip install pybind11`。

```
python scripts/build_ctp_pyd.py --api-dir "<官方包里的 64 位 Windows 目录>"
```

例：`...\v6.7.10_CP_20250415_winApi\traderapi\20250415_traderapi64_se_windows`。
脚本会下载 vnpy_ctp 6.7.11.4 源码包、换入官方头文件、打补丁、编译、重新生成常量、装配到 `eval/vnpy_ctp` 并核对 API 版本串。
补丁每一处都要求恰好命中一次，源码结构变了会直接报错。加 `--no-install` 可只试编译，不改本目录。

- `.pyd` 文件名带 `cp314`（Python 3.14），升级 Python 次版本后必须重编（生产版同理），否则会因缺文件报错。
- 编译产物每次哈希都会变（时间戳），内容等价，没必要为了重编而提交二进制。

### 生产版升级

生产版 pyd 是用 6.7.13 P1 头文件编译的（编译方式同上，但无需去掉接口的补丁）。换新版生产 API 时：
从官方生产包取头文件 / DLL / lib，参照 `build_ctp_pyd.py` 的流程重新编译，放进 `prod/vnpy_ctp/api`，
并同步更新 `tests/test_ctp_vendor.py::test_prod_dll_is_not_eval_build` 里的版本前缀。

## wmic_shim

**只有评测版需要。** 6.7.10 CP 的采集库登录时用 `CreateProcess` 执行 `wmic CPU/bios/diskdrive get ...` 取序列号，
而 Windows 11 24H2 起系统不再带 `wmic.exe`。`wmic_shim/wmic.exe`（源码 `wmic.c`）只实现这三条命令，
数据来自 WMI，输出与原生 wmic 一致。评测模式登录前由 `backend/core/wmic_shim.py` 追加到本进程 PATH 末尾，系统有 wmic 时不启用。
生产版 6.7.13 P1 的采集库改用 COM(WMI)，不依赖 wmic，生产模式下不检测、不注入。
