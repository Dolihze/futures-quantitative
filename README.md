# 期货量化交易系统

基于 **Tauri 2.x + Vue 3 + Flask** 的桌面端期货量化交易系统。

- **客户端**：Tauri 2.x（Rust + 系统 WebView2）
- **前端**：Vue 3 + Vite + Element Plus + Pinia + ECharts
- **后端**：Flask，打包成 PyInstaller 可执行文件，作为 Tauri **sidecar** 子进程运行
- **行情数据**：本地历史行情库（「数据库管理」导入的 tick 数据，解析后存成列式文件；回测与交易复盘的 K 线均由它聚合而来，不访问在线行情接口）

## 架构

```
┌──────────────────────────────────────────────┐
│ Tauri 主进程（Rust）  src-tauri/src/main.rs   │
│   ├─ WebView2 窗口 ── Vue 前端 (dev: :5173)   │
│   └─ Python 后端（独立进程，onedir）          │
│        └─ Flask (127.0.0.1:<动态端口>)        │
└──────────────────────────────────────────────┘
```

- **端口**：打包版由 Rust 向系统申请空闲端口，通过环境变量 `BACKEND_PORT` 传给后端，再通过 `get_backend_url` 命令告诉前端，不会和其它软件抢 5000。开发模式（`npm run dev`）固定用 5000，Vite 把 `/api/*` 代理过去；要换端口，设置环境变量 `BACKEND_PORT` 即可（Rust、Vite、后端都读它）。
- **启动**：Rust 拉起后端后在后台线程等端口就绪，就绪后发 `backend-ready` 事件；前端等到事件才挂载页面，避免启动瞬间的 `ECONNREFUSED`，窗口本身不被阻塞。
- **onedir**：后端以目录形式打包（`src-tauri/backend-dist/`），随安装包展开，启动不再需要每次解压到临时目录（实测约 3 秒就绪；原 onefile 每次启动都要先解压几百 MB）。
- 应用进程被放进 Windows Job Object：无论正常退出、被 `tauri dev` 重编译杀掉还是崩溃，系统都会一并结束 sidecar，不会残留 `python-backend.exe`。

## 项目结构

```
futures-quantitative/
├── frontend/                 # Vue 3 前端（入口 index.html → src/main.js）
│   ├── src/{views,api,router,stores,utils,styles}
│   │   └── api/types.js      # 前后端接口契约：响应类型引用生成的 types/generated/api.d.ts，请求类型手写
│   ├── types/                # env.d.ts（手写）+ generated/（插件生成，已 gitignore）
│   ├── jsconfig.json         # checkJs + @ 别名；npm run typecheck 做类型检查
│   ├── public/favicon.ico
│   └── vite.config.js        # 端口 5173（strictPort）+ /api 代理
├── src-tauri/                # Tauri 客户端
│   ├── src/main.rs           # 选端口、启动后端、就绪事件、devtools 命令、Job Object
│   ├── tauri.conf.json       # Tauri 配置（安装包只构建 NSIS）
│   ├── capabilities/         # Tauri 2 权限
│   ├── icons/                # 应用图标（由 scripts/gen-icon.py 生成）
│   └── backend-dist/         # PyInstaller onedir 输出（构建产物，作为 resources 打进安装包）
├── backend/                  # Python 后端包（分层：routes -> services -> core）
│   ├── app.py                # 应用工厂与入口（CORS、错误处理、注册 Blueprint、监听端口）；导入它没有副作用
│   ├── config.py             # 基础目录、数据文件查找、端口（BACKEND_PORT）
│   ├── errors.py             # ApiError + wrap_errors：路由里 raise 统一错误，不再逐个路由写 try/except
│   ├── schemas.py            # 接口响应契约（pydantic），OpenAPI 和前端类型的来源
│   ├── routes/               # HTTP 层（Blueprint，文件名 *_routes.py）：account / trading / backtest / review / monitor / depth
│   ├── services/             # 文件夹管理与内存缓存（文件名 *_service.py）：review / depth / backtest
│   └── core/                 # 与 Flask 无关的领域逻辑，可单独测试（沿用业务名，不加后缀）
│       ├── review.py         #   交易复盘：Excel 解析与盈亏曲线计算
│       ├── depth_market.py   #   深度行情：tick CSV 解析、K 线 / 足迹图聚合、历史盘口
│       ├── backtest_engine.py#   量化回测：策略注册表、回测引擎与统计
│       ├── copy_trading.py   #   量化监控：监控账号成交 -> 按策略开关分发给各策略（每个策略独立配置）
│       ├── anti_grid.py      #   量化监控策略之一：反网格跟单（首单触发，自管加仓 / 止损 / 收盘平仓）
│       ├── ctp_service.py    #   CTP 实盘 / 仿真登录、资金持仓
│       └── credential_store.py#  「记住账号」凭据存储（SQLite，密码 DPAPI 加密，存 %LOCALAPPDATA%，不入 git）
│   # 同一业务域的三层文件名各带本层后缀，全项目文件名唯一，例如：
│   #   routes/review_routes.py -> services/review_service.py -> core/review.py
├── tests/                    # 各模块的单元测试与 API 测试（python tests/test_review.py）
├── docs/                     # 补充文档
│   └── README_BACKTEST.md    # 策略回测使用说明
├── data/
│   ├── brokers.json          # 期货公司列表
│   ├── ctp_brokers.json      # CTP 接入参数（SimNow + 客户经理提供的评测 / 仿真系统，入库）
│   └── examples/             # 示例：复制为 data/ctp_brokers.local.json 后填真实参数（不入库）
├── packaging/
│   └── python-backend.spec   # PyInstaller 打包定义（onedir，入库）
├── scripts/
│   ├── setup.mjs             # 首次准备：装前端依赖、装 Python 依赖、打包后端
│   ├── dev-frontend.mjs      # beforeDevCommand：清理残留 Vite 后启动前端
│   ├── build-backend.mjs     # 调 PyInstaller 打包后端 -> src-tauri/backend-dist/
│   ├── backup_data.py        # 命令行：数据整体导出 / 导入（见「数据备份与迁移」）
│   └── gen-icon.py           # 生成应用图标
├── requirements.txt          # Python 依赖
└── package.json              # npm 脚本
```

## 环境要求

| 工具 | 说明 |
|---|---|
| Rust (MSVC 工具链) | `rustc --version`，安装：`winget install Rustlang.Rustup` |
| Node.js 18+ | `node --version` |
| Python 3.x | `python --version` |
| WebView2 运行时 | Windows 11 已预装；Windows 10 需 [手动安装](https://developer.microsoft.com/microsoft-edge/webview2/) |

## 快速开始

```bash
# 1. 首次准备（只需执行一次）
npm install       # 根目录一条命令，前端（frontend/）的依赖也一并装好，不需要再 cd frontend
npm run setup     # 装 Python 依赖 + 打包后端 sidecar

# 2. 启动
npm run dev
```

> 根目录 `package.json` 用 npm workspaces 把 `frontend/` 纳入同一次安装：所有依赖装在根目录的 `node_modules/`，只有一份 `package-lock.json`（在根目录）。
> 在 `frontend/` 目录里执行 `npm run dev` / `npm run build` 等脚本仍然可用，只是不需要、也不要再单独 `npm install`。

`npm run setup` 等价于手动执行：

```bash
python -m pip install -r requirements.txt
npm run backend:build
```

`npm run dev` 会依次：启动 Vue 前端（5173）→ 编译并运行 Tauri → Tauri 拉起 Python 后端（开发模式固定 5000）→ 打开桌面窗口。
首次编译 Rust 依赖需要几分钟，之后增量编译很快。

之后每次修改 `backend/` 下的 Python 代码，需要单独重新执行 `npm run backend:build`。

## 常用命令

| 命令 | 作用 |
|---|---|
| `npm install` | 安装全部 Node 依赖（根目录 + 前端，一条命令） |
| `npm run setup` | 首次准备：安装 Python 依赖并打包 sidecar |
| `npm run dev` | 启动完整开发环境（Tauri + 前端 + sidecar） |
| `npm run build` | 构建安装包 |
| `npm run backend:build` | 用 PyInstaller（onedir）打包后端到 `src-tauri/backend-dist/` |
| `npm run typecheck --prefix frontend` | 前端 JSDoc 类型检查（vue-tsc），会先重新生成接口类型 |
| `npm run api:types` | 由 `backend/schemas.py` 生成 `openapi.json`，再生成 `frontend/types/generated/api.d.ts` |
| `npm run api:check` | 校验入库的 `openapi.json` 与后端代码一致（改了响应模型却没重新生成会失败） |
| `npm run backend:dev` | 仅运行 Flask（调试 API，端口 5000，不打开窗口） |
| `npm run frontend:dev` | 仅运行 Vite（浏览器访问 http://localhost:5173） |
| `npx tauri info` | 查看 Tauri 环境信息 |

## 开发说明

- **前端**：改动自动热更新，无需重启。
- **Python 后端**：改动 `backend/` 下的代码后需重新执行 `npm run backend:build`，再重启 `npm run dev`（sidecar 是打包后的 exe，不会读取源码）。
- **Rust**：改动 `src-tauri/` 会自动重新编译。
- **改接口响应字段**：
  1. 改后端路由 / 业务代码，同步 `backend/schemas.py` 里对应的 pydantic 模型；
  2. 运行 `python -m pytest tests/test_contract.py`，它用真实响应校验模型，没同步会失败；
  3. 运行 `npm run api:types` 重新生成 `openapi.json`（入库）和前端类型（`frontend/types/generated/`，不入库，`dev` / `build` / `typecheck` 会自动生成）；
  4. 运行 `npm run typecheck --prefix frontend`，前端还在用旧字段的地方会在这里报错。

  `schemas.py` 里没登记的接口（实盘交易、跟单等字段由 CTP 决定的接口）响应按通用 `ApiResult` 处理，不在契约保护范围内。
- **后端报错**：路由里直接 `raise bad_request("...")` / `raise not_found("...", fileMissing=True)`（见 `backend/errors.py`），响应仍是 `{"success": false, "message": ...}`。要把未预期异常统一转成 500 提示，用 `@wrap_errors(...)` 装饰路由，不要每个路由各写一遍 try/except。
- **开发者工具**：debug 模式下按 **F12**（或右键 → 检查）。`main.rs` 另外提供 `open_devtools` / `close_devtools` / `toggle_devtools` 命令。
- **登录态**：保存在 `sessionStorage`，关闭窗口即失效，每次启动都从登录页开始。登录页的「记住账号」使用 `localStorage`。
- **后端日志**：Python 输出会以 `[Backend STDOUT]` / `[Backend STDERR]` 前缀显示在 `tauri dev` 的终端里。

### API

| 接口 | 方法 | 说明 |
|---|---|---|
| `/api/brokers` | GET | 期货公司列表 |
| `/api/login` | POST | 账号登录（目前为调试模式，放行任意账号） |
| `/api/logout` | POST | 退出登录 |
| `/api/quant-login` | POST | 量化账号登录（目前为调试模式） |
| `/api/backtest/kline` | GET | 本地行情库里某合约的 K 线数据，参数 `symbol` `period` `days`；合约未导入返回 404 并提示去导入 |
| `/api/backtest/contracts` | GET | 量化回测：可回测的合约 = 本地行情库里已导入的合约 |
| `/api/backtest/strategies` | GET | 量化回测：已注册策略列表 |
| `/api/backtest/overview` | GET | 量化回测首页：所选合约上所有策略的胜率、盈亏比、总盈亏、缩略净值曲线，参数 `symbol` `days` `lots` |
| `/api/backtest/run` | GET | 量化回测详情：单个策略的 K 线、逐笔成交、净值曲线、完整统计，参数 `strategy` `symbol` `days` `lots` |
| `/api/review/upload` | POST | 交易复盘：上传交易记录（multipart，字段 `file`，≤20MB），返回 `reviewId`、品种列表、数据时间范围、解析提示 |
| `/api/review/curve` | GET | 交易复盘：按 `reviewId`、`products`（逗号分隔，空=全部）、`start`、`end`、`fee`（1=扣手续费）返回累计盈亏曲线和统计 |

| `/api/depth/upload` | POST | 深度行情 / 数据库管理：上传 tick CSV（multipart，字段 `file`，≤500MB），解析一次后存进行情库（**不保留 CSV**），返回 `depthId`、合约、tick 数、盘口档数、交易日列表；这份数据已导入过返回 409 + `exists`（同名，或这份文件的每个交易日都已被该合约已有的数据覆盖，如先导入多日 CSV 再导入其中一天），带 `overwrite=1` 覆盖 |
| `/api/depth/upload-archive` | POST | 数据库管理：按品种批量导入全量行情压缩包（multipart，字段 `file`（.zip，≤10GB）、`product`（品种代码，如 `fu`；多个品种重复传该字段，也兼容逗号分隔）、可选 `overwrite=1`）；结构 `YYYYMM/YYYYMMDD/合约.zip`（月/日层也可以是 zip），只导入该品种的合约，保存上传后立即返回 `taskId`，导入在后台线程进行（同时只允许一个，否则 409 + `busy`） |
| `/api/depth/archive-task` | GET | 批量导入进度：`?id=taskId`（不带 id 时返回最近的任务，运行中的优先，没有则 404 + `noTask`，用于页面重新进入时恢复进度），返回 `status`（running / done / error）、`done` / `total`（已处理 / 命中的合约文件数）、`current`；完成时 `result` 带新增/覆盖/跳过/失败计数和逐项结果 |
| `/api/depth/contracts` | GET / DELETE | 数据库管理 / 深度行情：行情库台账（按合约合并多份数据，含交易日、tick 数、是否有 BS，每份数据带导入时间 `importedAt` 和来源 `source`）+ 未能迁移的遗留文件 + `migration`（遗留 CSV 的后台迁移进度）；DELETE（JSON `symbol`）删除合约名下全部数据；迁移进行中 DELETE 返回 409 + `migrating` |
| `/api/depth/open-contract` | POST | 深度行情：打开一个合约（JSON `symbol`），后端把它的所有数据单元从行情库加载并按时间合并成一条时间线，返回结构同 `upload`；迁移进行中返回 409 + `migrating` |
| `/api/depth/files` | GET / DELETE | 列出 / 删除行情库里的数据单元（单元名形如 `fu2611_20261102`，删除参数 JSON `name`） |
| `/api/depth/open` | POST | 深度行情：打开行情库里的一份数据单元（JSON `name`），返回结构同上传 |
| `/api/depth/unrecognized` | DELETE | 数据库管理：删除「无法识别的文件」（未能迁移进行情库、仍留在 `depth_files` 根目录的 CSV；只能删这类文件，不会碰行情库） |
| `/api/depth/kline` | GET | 深度行情：由 tick 聚合 K 线，参数 `depthId` `period`（1/5/15/30/60/1440）`day`（交易日，可空） |
| `/api/depth/footprint` | GET | 深度行情：足迹图数据（K 线 + 每个价位的买 / 卖 / 中性成交量 + 大单列表），参数 `depthId` `period` `day` `bigOrder`（大单阈值，手，默认 100）；文件没有 BS 列返回 400 |
| `/api/depth/book` | GET | 深度行情：某时刻历史盘口，参数 `depthId` + `index`（tick 序号，推荐）或 `ts`（毫秒时间戳，取不晚于它的最后一笔；时间戳重复时只会命中最后一笔） |
| `/api/depth/ticks` | GET | 深度行情：一段连续 tick（含盘口），参数 `depthId` `start` `count`（≤1000），用于回放预取 |
| `/api/backup/estimate` | GET | 数据备份：各类数据的数量和大小（导出前展示）+ 不会导出的内容及原因 |
| `/api/backup/export` | POST | 数据备份：启动后台导出（JSON `includeDepth`，是否带行情），返回 `taskId` / `fileName`；同时只允许一个导出 / 导入任务（否则 409 + `busy`） |
| `/api/backup/task` | GET | 导出 / 导入任务进度：`?id=taskId`（不带 id 返回最近的任务，没有则 404 + `noTask`），返回 `status`（running / done / error）、`done` / `total` / `current`，完成时带 `result` |
| `/api/backup/download` | GET | 下载导出任务生成的 zip（`?id=taskId`，流式） |
| `/api/backup/inspect` | POST | 数据导入第 1 步：上传导出包并预检（multipart，字段 `file`），只校验、**不改任何数据**，返回 `uploadId` 和包内容概况；包不合法返回 400 和原因 |
| `/api/backup/import` | POST | 数据导入第 2 步：用预检过的包正式导入（JSON `uploadId`、`mode` = `merge` 合并 / `replace` 覆盖），后台执行，返回 `taskId`；一个预检只能导入一次 |
| `/api/backup/upload` | DELETE | 预检后取消：删除服务器暂存的导出包（`?id=uploadId`） |
| `/api/settings/<key>` | GET / PUT | 用户设置（自选合约 `depth.watchlist`、交易设置 `trading.settings`），存数据库；GET 返回 `exists` 区分「从未保存」和「保存成了空」 |
> 前端所有请求路径都必须以 `/api` 开头，否则不会被 Vite 代理转发。

## 交易复盘

首页第三个模块。导入期货公司结算单里的「成交明细」，绘制**累计平仓盈亏曲线**（x 轴时间，y 轴金额，红涨绿跌），可按时间范围和交易品种筛选，并显示累计盈亏、胜率、最大回撤、手续费等统计。

**支持的文件**：`.xlsx` / `.xls` / `.csv`。表头上方有标题、账户信息行也可以（会自动找表头行），文件末尾的“合计”行会被忽略。

**读取哪张工作表**：优先读名为「**成交明细**」的工作表，其余工作表（资金状况、平仓明细等）忽略；没有这张表时，依次尝试每张工作表，用第一张能识别出必需列的表。

**「成交明细」表头**（单元格里有换行也能识别）：

`合约`、`成交序号`、`成交时间`、`买/卖`、`投机（一般）/套保/套利`、`成交价`、`手数`、`成交额`、`开/平`、`手续费`、`平仓盈亏`、`实际成交日期`

其中 `投机/套保/套利`、`成交额` 不使用。必需的列是：成交时间（或「成交日期」+「成交时间」）、合约、买/卖、成交价、手数；`开/平`、`手续费`、`平仓盈亏` 建议有。其他叫法也能识别：

| 含义 | 可识别的列名 |
|---|---|
| 成交时间 | 成交时间 / 交易时间 / 时间；日期可以在另一列「实际成交日期」「成交日期」 |
| 合约 | 合约 / 合约代码 / 品种 |
| 买卖方向 | 买卖 / 买/卖 / 买卖方向 / 方向 |
| 成交价 | 成交价 / 成交价格 / 成交均价 |
| 手数 | 手数 / 成交量 / 成交手数 |
| 开平 | 开/平 / 开平 / 开平仓 / 开平标志 |
| 手续费 | 手续费 / 费用 |
| 平仓盈亏 | 平仓盈亏 / 盈亏 / 实现盈亏 |

> 文件里**只有日期、没有具体成交时间**（例如结算单里的「平仓明细」）会被拒绝并给出提示：同一天的成交分不出先后，按成交时间聚合会把不相干的成交并在一起。请导入带「成交时间」列的「成交明细」。

### 曲线怎么算

- **只统计平**：`开/平` 为「平」的成交才是曲线上的点和平仓笔数；开仓不产生盈亏，不算一笔。
- **成交时间相同的合并为一笔**：成交时间、合约、买/卖都相同的几行合并，手数、平仓盈亏、手续费相加，成交价取按手数加权的均价。同一时刻但合约不同、或买卖方向不同的不合并（合并后要显示合约、方向，混在一起没有意义）。
- **盈亏**：直接累加「平仓盈亏」列。文件里没有这一列时，按“合约 + 先进先出”自行配对开平仓，用内置的合约乘数计算（会提示“仅供参考”；没收录的品种按 10 计算并提示）。
- **手续费**：「扣除手续费」勾选时，**开仓和平仓的手续费都会扣**，不会因为“只统计平”而漏掉开仓的手续费。开仓手续费记在同一合约之后的第一笔平仓上（那一刻才实现盈亏）；后面一直没有平仓的开仓（仍持仓），其手续费计入最后一笔。所以曲线终点 = 平仓盈亏合计 − 全部手续费。统计里的「手续费合计」也包含开仓。文件里没有手续费数据时该选项不可用。
- **平仓笔数**是合并后的笔数，包含盈亏恰好为 0 的平仓；胜率只在盈利/亏损的平仓里计算。
- **交易品种**按合约去掉月份后的品种代码区分（`FU2611` → `FU`）。

### 日期约定：「实际成交日期」是交易日

结算单里的「实际成交日期」是**交易日**，不是成交真正发生的日历日期：同一个交易日的所有行（夜盘、凌晨、白天）都标同一个日期。例如交易日 10-16 的所有行都写 10-16，但其中 21:00 ~ 23:00 的夜盘实际发生在 **10-15 晚上**，其余才是 10-16 当天。

导入时按这个约定还原成真实发生的时刻：

| 文件里一行 | 交易日 | 还原后的真实时间 |
|---|---|---|
| `10-16  22:30:00` | 10-16 | **10-15** 22:30:00（晚上，往前挪一天） |
| `10-16  00:40:00` | 10-16 | 10-16 00:40:00（凌晨，夜盘延续，不变） |
| `10-16  09:20:00` | 10-16 | 10-16 09:20:00（白天，不变） |

规则：时间在 **20:00 之后**的往前挪一天，凌晨和白天不动。之后的排序、合并、画图、悬停显示的都是还原后的**真实时间**。

- **时间范围筛选按交易日**，和 Excel 日期列同一个语义：选“10-16 到 10-16”，包含 10-16 这个交易日的夜盘（真实在 10-15 晚上）、凌晨和白天，和 Excel 里按这天汇总的数字对得上。日期选择器里能选的日期也都是 Excel 日期列里存在的日期。
- **前提**：这个约定假设你的 Excel 把夜盘也标成了交易日（你描述的就是这样）。如果有的文件把夜盘标成了真实的日历日期（10-15 晚上就写 10-15），按这个约定会把夜盘多挪一天，需要告诉我。**夜盘延续到凌晨的成交，也必须标同一个交易日**（00:40 标 10-16，和它前面的 22:30 同一天），否则会被拆到两个交易日里。

### 时间轴

横轴是**固定的四个交易时段**，从左到右依次是：

| 顺序 | 时段 | 时间 |
|---|---|---|
| 1 | 夜盘（昨晚） | 21:00 ~ 23:00 |
| 2 | 早盘（上） | 09:00 ~ 10:15 |
| 3 | 早盘（下） | 10:30 ~ 11:30 |
| 4 | 午盘 | 13:30 ~ 15:00 |

- **全部数据都显示**：成交落在哪一段就画在哪一段。夜盘是**这个交易日的第一段**（它真实发生在前一天晚上），所以排在这个交易日的最前面。
- **段与段首尾相接，休息时间不画**（夜盘到 09:00、10:15 到 10:30、11:30 到 13:30 都去掉）。**段宽与真实时长成正比**（夜盘 120 分钟、早盘一 75、早盘二 60、午盘 90），所以横轴仍然是时间。
- **每个有成交的交易日都画完整的四段**，哪怕某一段没有成交（例如早盘二）。没有任何成交的交易日不画。
- **段内的位置与真实时间成正比**：09:15 的成交在早盘一起点右边 15 分钟处。
- **落在四个时段之外的成交不会丢**，归入距离最近的时段、贴在该段的边界上，悬停里显示的仍是真实成交时间：集合竞价（08:59）归早盘一，两场之间的休息（10:19）归早盘一，收盘后的撮合延迟（11:31、15:05）归所在场次，午休正中间两边一样远时归午盘。**夜盘延续到凌晨的成交（23:20、00:30 等）也归夜盘、贴在 23:00 处**，这些成交在轴上分不出先后（会叠在同一个位置，悬停时一起列出）。如果你交易的品种夜盘晚于 23:00 收盘，需要调整 `backend/core/review.py` 里 `SESSIONS` 的夜盘结束时间。
- **不画背景色块**。交易日与交易日之间用一条竖向虚线分隔；一个交易日内部四段之间的虚线，只在放大到一两个交易日、每段够宽时才出现，避免多天视图里密密麻麻像一张网格。

**X 轴标签**

- 相邻两段的交界处只写**一个**标签，把上一段的终点和下一段的起点并排写在一起：`终点（黄）| 起点（蓝）`，如 `10:15 | 10:30`、`11:30 | 13:30`、`23:00 | 09:00`。分开写成两个标签的话，两个刻度点只隔十几个像素，文字会叠在一起。
- 日期标的是**交易日**，写在 `23:00 | 09:00` 这个交界标签的上面一行（如 `10-15`）。夜盘本身不写日期——它的真实日历日期是交易日的前一天，写上去会让人以为数据错了。
- 标签数量按**当前可见范围**自动控制：多个交易日同时显示时每段只有几十个像素，放不下的交界标签隔一个丢一个，只保留每个交易日的日期；用滚轮或下方滑块**放大**到一两个交易日后，所有边界时间和段名才会出现；缩回去又恢复。

**曲线**

- 相邻两笔之间用**斜线**直接连接，每个拐点都落在一笔真实的平仓上。没有用阶梯线（只有水平和垂直，看不出趋势），也没有用平滑曲线（会在拐点处画出数据里不存在的圆弧和超调）。
- 夜盘没有成交时，曲线在夜盘段是一条水平线：那是前一段累计盈亏的延续，表示这段时间账户没有变化。
- 缩放：滚轮缩放、拖动下方滑块查看局部，默认显示全部。

### 鼠标悬停

悬停到某一笔会显示：成交时间、合约、方向（`卖平` / `买平`）、手数、成交价、（如果是合并的）合并了几笔成交、本笔盈亏、手续费（含对应开仓）、累计盈亏。

同一时刻有几笔不能合并的平仓（合约不同或买卖方向不同）时，它们的横坐标相同，悬停提示会把这几笔**一起列出来**（标题写“此位置共 N 笔平仓”），不会漏掉其中的某一笔；被归入最近时段而叠在同一个位置的几笔也一样，各自显示真实的成交时间。

**数据与隐私**：导入的交易记录原文件保存在 `%LOCALAPPDATA%\futures-quantitative\review_files\`（本机，不会上传），解析结果同时入库（`review_trades.db`），应用重启后无需重新导入；界面里的分析结果缓存只保留最近 5 份。

**测试**：`python tests/test_review.py`（解析与计算）、`python tests/test_review_api.py`（接口，含 Excel 上传）。

## 深度行情

项目共六个模块：量化监控、下单交易、交易复盘、深度行情、策略回测、数据库管理。

**数据库管理**（首页「数据库管理」）负责 tick 数据的导入与管理；**深度行情**（首页「深度行情」）只负责选合约、看图。

- **数据库管理**：「导入方式」卡片（高度固定，切换不跳动）用下拉框在「批量导入」和「单个导入」间切换，批量导入带进度条（先显示上传进度，再显示后端已导入 N / 共 M 份）；导入状态保存在前端 store 里，导入中途切到别的页面再回来进度仍在，应用被刷新后会向后端要运行中的任务继续显示（上传阶段被中断的任务无法恢复）。「批量导入」——先选品种（下拉框可多选，如 `fu`、`ag`；压缩包只扫描一遍，结果里按品种统计命中数，没有数据的品种会标红），再上传全量压缩包（`YYYYMM/YYYYMMDD/合约.zip` 结构，月/日层是文件夹或 zip 均可），系统从每个交易日里挑出该品种所有合约（`fu2611.zip`、`fu2701.zip` …，不会误含 `fut…`），解压出 CSV 后读取文件内的交易日，改名为「合约名_YYYYMMDD」入库（与单个导入规则一致，原始 CSV 不保留）；已导入过的数据（同名，或该交易日已被已有数据覆盖）默认跳过（只读元数据，不重复解析），可勾选直接覆盖；单个合约文件损坏不影响其他文件，结果里会列出失败项。另可拖拽或点击导入 tick CSV（可一次多选，已导入过的数据逐个询问是否覆盖）；**合约表就是行情库的台账**：按合约合并显示数据份数、交易日数、tick 数、时间范围、是否有 BS 列；点开合约，第一行列出「已导入交易日」（连续区间折叠显示，导入前对照它避免重复导入），下面是每份数据的导入时间和来源（原文件名 / 压缩包内路径）；支持删除单份数据或整个合约（CSV 导入后已删除，删除不可恢复，确认框里会提示）；以前版本遗留的 CSV 在首次打开时自动迁入行情库（见下），解析不了的文件单独列出并说明原因。
- **深度行情**：左侧是已导入的合约列表（最近导入的在最前），点击即切换；进入页面自动打开上次看的合约（没有则打开最近导入的）；从数据库管理点「查看」会直接打开对应合约。没有数据时右侧引导去数据库管理。
- **按合约合并**：同一合约的多个文件（比如每个交易日一个）会合成一条时间线，交易日下拉里可选。成交量增量在**每个文件内部**单独差分后再拼接（不会把相邻文件的累计值错误相减）；多个文件覆盖同一交易日时，只保留 tick 数最多的那个文件，避免成交量翻倍，并给出提示。
- **合约识别**：取文件里的合约代码列（`symbol` / `InstrumentID` …）；没有这一列时用文件名（去掉扩展名）当合约名。
- **行情库（持久化）**：导入的 tick CSV 解析一次后存成 `depth_files/store/<合约>_<交易日>.npz`（numpy 列式、压缩，不依赖 pickle），**打开合约直接加载，不再解析 CSV**；原始 CSV 导入成功后不再保留。台账 `depth_files/.ledger.json` 记录每份数据的合约 / 交易日 / tick 数 / 时间范围 / 导入时间 / 来源，列表只读台账（重启后约 0.01 秒）。npz 自带完整元数据，台账丢失 / 损坏 / 版本不符会自动从库文件重建（重建时会校验压缩包每个成员的 CRC，元数据完好但数据损坏的库文件不会被当成「已导入」），不丢「已导入」信息；批量导入每 20 份落盘一次台账。实测 769 个文件：CSV 共 2,421MB，入库后 133MB（约 5.5%）；打开 + 5 分钟 K 线约 0.03~0.3 秒（取决于合约大小）。npz 往返与直接解析 CSV 逐字段一致（含 K 线、足迹图）。

**CSV 格式**（UTF-8 或 GBK，首行为表头；列名不区分大小写，自动识别下列常见写法，两种格式都可以直接导入）：

| 含义 | 可识别的列名 |
|---|---|
| 合约 | `symbol` / `code` / `InstrumentID` / `合约` |
| 时间 | `time` / `TradingTime` / `datetime` / `时间` |
| 最新价 | `current` / `LastPrice` / `price` / `最新价` |
| 成交量、成交额、持仓量（**当日累计**） | `volume` `money`/`Turnover` `position`/`OpenInterest` |
| 成交性质 | `BS`：`多开` `空开` `多平` `空平` `双开` `双平` `多换` `空换`（也认 BO/SO/BC/SC） |
| 盘口，n=1~5，**有几档显示几档** | `a{n}_p` `a{n}_v` `b{n}_p` `b{n}_v`，或 `AskPrice{n}` `AskVolume{n}` `BidPrice{n}` `BidVolume{n}` |

时间支持：`YYYYMMDDHHMMSSmmm`（17 位）、14 位 / 12 位纯数字，以及 `2026-9-17 8:59`（Excel 另存的不补零、只到分钟）、`2026/9/17 21:00:01`、`2026-09-17 09:00:00.500`；同一列允许混合写法。

- **必需列**只有 `time` 和 `current`；没有成交量 / 盘口列时对应功能降级（界面给出提示）。
- **成交量差分**：`volume` 按交易日分组后差分得到每笔增量，交易日内数值回退视为重置。文件从盘中截取时（首笔累计量远大于后续增量，且不在开盘后 2 分钟内），首笔增量记 0，避免首根 K 线成交量虚高，界面会给出提示。
- **时间只到分钟**：同一分钟的多笔 tick 时间戳相同，开 / 收价按文件行顺序取；盘口按 tick 序号定位（不是按时间戳），所以同一分钟内逐笔步进、回放不会错乱。请保持文件原有的行顺序。
- **成交性质**：有 `BS` 列时，悬停 K 线显示该分钟各类成交的手数，盘口面板显示当前这一笔的性质。
- **交易日**：20:00 之后的夜盘归下一个交易日，周末顺延到周一（与复盘模块一致）。
- **K 线**：按真实时间向下取整对齐（5 分钟线对齐 9:00、9:05…），支持 1/5/15/30/60 分钟和日线；日线按交易日聚合。
- **历史盘口**：鼠标悬停 K 线预览该根 K 线最后一笔 tick 的盘口；点击 K 线定格到它的第一笔，之后可「上一笔 / 下一笔」步进，或按 2~100 笔/秒回放。
- **足迹图**（工具栏切换「K 线 / 足迹图」，仅支持带 `BS` 列的文件，旧格式会提示无法区分买卖方向）：
  - 每根 K 线内按价位显示成交量：左半格绿 = 卖方主动，右半格红 = 买方主动，色块深浅按全局最大价位量归一化。
  - 方向由 `BS` 判定：买方主动 = 多开、空平；卖方主动 = 空开、多平；双开 / 双平 / 多换 / 空换方向不明，计为「中性」（悬停价位时显示，格子里不画）。
  - **价位归属是近似**：tick 只有一个最新价，一笔 tick 的成交量增量整笔算在它的最新价上，半秒内跨价位的成交无法拆开。
  - **大单圆圈**：单笔 tick 成交量增量 ≥ 阈值，画在对应价位格子的右侧边缘；圆圈颜色边框红 / 绿 = 买方 / 卖方主动，紫色填充，圈内是手数。同一根 K 线同一价位的多笔大单合并成一个圆（手数相加，悬停可看各笔性质）。
  - **大单阈值**：默认 100 手，工具栏「⚙ 设置」里调整，保存在浏览器 localStorage（`depth.bigOrder`）。调高只在前端过滤，调低会重新请求。注意这里的「大单」是**半秒快照内的集中成交**，不等于单个委托。
  - 操作：滚轮横向缩放，Shift+滚轮纵向缩放，拖动平移，悬停显示该价位的买 / 卖量，点击 K 线联动右侧盘口与回放。
  - 当前是**全量加载**（几万笔的 1 分钟线约 1.5MB、耗时不到 1 秒）；如果数据量更大出现卡顿，再改成按可视范围分段加载。
- **保存位置**：行情库在 `%LOCALAPPDATA%\futures-quantitative\depth_files\store\`（开发版、安装版共用，重装 / 清理编译目录都不会丢）；环境变量 `DEPTH_FILES_DIR` 可改位置。**旧版本升级**：以前行情库放在后端 exe 旁边（开发模式是 `src-tauri/target/debug/backend-dist/depth_files`），升级后第一次启动会自动搬到新位置——先完整复制并校验文件数和每个文件的大小，通过后才把旧目录改名为 `depth_files.migrated`（**不删除**，确认无误后请自行删除）；新位置已有数据时不动、不覆盖；搬迁失败时本次继续使用旧位置，数据不会消失，下次启动重试。复盘文件夹 `review_files`、交易日历缓存同理；设置了 `DEPTH_FILES_DIR` / `REVIEW_FILES_DIR` / `TRADING_CALENDAR_FILE` 的项不搬迁。早期版本遗留的 `.meta_index.json` 不会被搬走（只留在旧目录的 `.migrated` 备份里）。**遗留 CSV 迁移**：以前版本导入、仍放在 `depth_files/` 根目录的 CSV（或你手动放进去的 CSV），首次打开列表时在**后台**自动迁入行情库（实测 769 个文件约 210 秒，页面显示进度，已迁移的合约陆续出现）；每个文件都是「先入库、成功后才删除 CSV」，中途关闭不丢数据，下次接着迁；库里已有同一合约同一交易日的数据时，只有**内容一致**（tick 数和起止时间相同）才删除多余的 CSV，内容不同的**保留原处**并在「无法识别的文件」里说明（CSV 导入后不再保留，不能想当然地删）；迁移与手动导入共用一把写锁，迁移在解析期间如果你刚导入了同一份数据，不会被旧数据覆盖；迁移期间可以导入新数据，但暂时不能打开或删除合约（返回 409）；解析不了的 CSV 保留原处并在「无法识别的文件」里列出，不会反复重试。
- **性能**：打开合约从行情库加载（不再解析 CSV）；解析结果在后端内存缓存，深度行情、回测、交易复盘共用同一套缓存（`services/tick_cache.py`）：同一个合约只加载一次、内存里只有一份，合约数据变化（导入 / 覆盖 / 删除）后自动失效；按内存预算淘汰最久没用的（默认 768MB；机器内存小时用环境变量 `TICK_CACHE_MB` 调低）。
- 红涨绿跌：盘口里买盘（多方）为红、卖盘（空方）为绿，与全站一致。
- 测试：`python tests/test_depth_market.py`。改动 `backend/core/depth_market.py` / `backend/routes/depth_routes.py` 后需重新执行 `npm run backend:build`。

## 数据备份与迁移

换电脑、重装系统、或者只是想备份时，可以把本机的数据整体导出成一个压缩包，在另一台电脑上导入。入口：**数据库 → 「数据备份与迁移」标签页**；也可以用命令行（见下）。

### 数据都放在哪

全部在 `%LOCALAPPDATA%\futures-quantitative\`（开发版、安装版共用）：

| 内容 | 位置 |
|---|---|
| 设置（自选合约、交易设置、跟单参数） | `settings.db` |
| 跟单记录（永久保留） / 跟单运行日志（30 天） | `copy_records.db` / `copy_logs.db` |
| 复盘解析缓存 / 最近使用 | `review_trades.db` / `recent.db` |
| 登录凭据（密码用 Windows DPAPI 加密） | `credentials.db` |
| 未结束的反网格轮次 | `copy_rounds.db` |
| 复盘导入的 Excel 原文件 | `review_files\` |
| 历史行情库（tick 的 npz + 台账） | `depth_files\` |

旧版本把行情库和复盘文件放在后端 exe 旁边，升级后第一次启动会自动搬过来（见「深度行情 → 保存位置」）。

### 导出什么、不导出什么

| | |
|---|---|
| **导出** | 设置、跟单记录、跟单日志、最近使用、复盘解析缓存、复盘原文件；**历史行情数据可选**（体积大，每次导出时勾选，默认不带） |
| **不导出：登录凭据** | 密码用「本机的这个 Windows 用户」加密，换电脑 / 换用户都无法解开；明文导出又不安全。**到新电脑重新登录即可** |
| **不导出：未结束的反网格轮次** | 它对应的是账户里当前真实存在的仓位，属于运行状态；搬到别的电脑 / 时间点去「接管」不存在或已变化的仓位，有害无益 |
| 不导出 | 日志文件、崩溃日志、交易日历缓存（都可以重新生成） |

导出包是一个 zip，里面有 `manifest.json`（格式版本、软件版本、导出时间、各数据库的表结构版本）、`db/*.db`（用 SQLite 的 `VACUUM INTO` 取的一致快照：**软件运行中导出也是安全的**）、`review_files/`、可选的 `depth_files/store/`。

### 导入怎么处理本机已有的数据

导入分两步，**第一步不改任何数据**：先选包 -> 检查并显示包里有什么 -> 你选方式 -> 确认后才真正导入。

| 方式 | 效果 | 适合 |
|---|---|---|
| **合并**（默认，推荐） | 两边的数据都保留；同一项设置两边不一样时以导出包为准；跟单记录 / 日志按内容去重；本机已有的同名文件**不会被覆盖** | 新旧两台电脑的数据要合到一起；同一个包导入两次也不会让记录翻倍 |
| **覆盖** | 设置、跟单记录、日志、最近使用、复盘缓存以导出包为准，本机这些数据被替换（会二次确认） | 新电脑初始化 |

两种方式都**不会删除**本机的复盘文件和行情文件（体积大、删了无法恢复）。

### 安全措施

- **导入前自动备份**：把本机现有的数据库和复盘文件（不含行情）打成 `backups\导入前自动备份_时间.zip`，只留最近 5 个；备份失败就取消导入，本机数据不动。导错了可以用这个备份再导入一次恢复。
- **校验导出包**：必须是本软件的包；格式和各库表结构版本不能高于本软件（来自更新版本的软件会提示先升级）；zip 里每个路径都必须在固定布局内，拒绝 `..`、绝对路径、盘符等；成员数量和解压体积有上限（防 zip 炸弹）。
- **数据库整库事务**：中途出错整个库回滚，保持导入前的样子；文件逐个原子写入（先写临时文件再改名，大小对不上就拒绝）。
- **跟单运行中不允许导入**（会改配置和记录），请先停止跟单。
- 数据库用 SQL 写进运行中的库，而不是替换文件，所以导入后**不需要重启软件**，界面和缓存会自动刷新。

### 命令行

不开界面也能导出 / 导入，适合新电脑初始化或定时备份（`scripts/backup_data.py`）：

```bash
python scripts/backup_data.py export 备份.zip                 # 导出（不含行情）
python scripts/backup_data.py export 备份.zip --with-depth    # 导出，并带上历史行情
python scripts/backup_data.py inspect 备份.zip                # 只看包里有什么，不改任何数据
python scripts/backup_data.py import 备份.zip                 # 导入，默认合并
python scripts/backup_data.py import 备份.zip --replace       # 导入，覆盖
```

导入前要输入 `yes` 确认（`--yes` 跳过，用于脚本）；检测到软件后端在运行（默认端口 5000 或 `BACKEND_PORT`）会拒绝，`--yes` 也不能绕过。打包版端口是随机的、检测不到，所以导入前请自己确认软件已关闭。数据位置沿用软件本体的规则（`LOCALAPPDATA` / `DEPTH_FILES_DIR` / `REVIEW_FILES_DIR`）。退出码：0 成功，1 失败，2 参数错误。

### 实测

用真实的行情库（4508 份、约 729MB）和 22 个复盘文件，在沙盒里做了完整往返：带行情导出约 29 秒（包 729MB，npz 已经是压缩格式所以用「仅存储」，不重复压缩）；不带行情约 0.5MB、瞬间完成；在空白环境导入约 2 秒，逐字节比对与原数据一致，行情库台账重建后 CRC 校验无错误；同一个包再导入一次为空操作。以上是在我的开发机上的耗时，换机器会有差异。
## 构建发布

```bash
npm run backend:build   # 1. 打包后端（已内置 data/）
npm run build           # 2. 构建前端并生成安装包
```

产物位于 `src-tauri/target/release/`（可执行文件）和 `src-tauri/target/release/bundle/nsis/`（NSIS 安装包）。只构建 NSIS 一种格式；需要 MSI 等其它格式时，把 `tauri.conf.json` 的 `bundle.targets` 改成对应值（如 `["nsis", "msi"]`）。

### 关于后端打包

`npm run backend:build`（`scripts/build-backend.mjs`）按 **`packaging/python-backend.spec`** 打包，该 spec 入库，是打包配置的唯一来源，修改时请注意保持：

- 入口是 **`backend/app.py`**；`pathex` 指向项目根目录，才能解析 `from backend import ...`。
- **onedir**：输出 `src-tauri/backend-dist/python-backend.exe` + `_internal/`，由 `tauri.conf.json` 的 `bundle.resources` 打进安装包，Rust 在运行时从资源目录启动它。不再使用 `externalBin`，所以也不需要带目标三元组后缀的副本。
- `data/` 整体打进包内；`backend/config.py` 的 `find_data_file` 会依次在 PyInstaller 资源目录、exe 同级目录和项目目录中查找。
- 中间产物放在 `.build/`，构建完成后自动删除；最终输出 `src-tauri/backend-dist/` 已在 `.gitignore` 中，不会提交（仅保留 `.gitkeep`，让全新克隆也能通过 Tauri 的编译期检查）。构建脚本只清空该目录里的产物、**始终保留 `.gitkeep`**，不会再让它在 git 里反复出现「删除 / 新增」。

## 故障排除

| 现象 | 原因与处理 |
|---|---|
| `Port 5173 is already in use` | 上次 `tauri dev` 异常结束，残留 Vite 占着端口。`npm run dev` 的 `beforeDevCommand` 会自动清理本项目的残留 Vite；若被其它程序占用会提示 pid，手动结束即可。 |
| 编译报 `PermissionDenied` / `拒绝访问`（tauri-build） | 有残留的 `python-backend.exe` 锁住了文件。结束进程后重试：`Stop-Process -Name python-backend -Force`。应用内已用 Job Object 避免此问题。 |
| 前端报 `ECONNREFUSED 127.0.0.1:5000`（开发模式） | 后端没起来或崩溃，或 5000 被其它程序占用。看终端里的 `[Backend STDERR]`；单独运行 `src-tauri\backend-dist\python-backend.exe` 验证；或 `npm run backend:dev` 排查源码。5000 被占用时可设置环境变量 `BACKEND_PORT` 换端口（Rust、Vite、后端都读它）。 |
| 窗口显示「后端服务启动超时」 | 后端 60 秒内没监听端口。看终端的 `[Backend STDERR]`；确认已执行 `npm run backend:build` 且 `src-tauri/backend-dist/python-backend.exe` 存在。 |
| 量化回测 / 交易复盘 K 线提示「本地行情库里没有合约…的数据」 | 回测和复盘 K 线只读「数据库管理 → 历史行情数据管理」里导入的 tick。到该页导入对应合约（且覆盖所需交易日）的 tick CSV 后刷新即可（回测 / 复盘不会触发遗留 CSV 迁移，迁移完成后才能看到那些数据）。 |
| 交易复盘提示“没有识别到必需的列” | 导出文件的列名不在识别范围内。提示里会列出已识别的列（有多张工作表时会说明是哪一张）；把表头改成上面表格里的常见叫法，或把文件发给开发者适配。 |
| 交易复盘提示“文件里只有日期，没有具体的成交时间” | 导入的是只有日期的表（例如结算单里的「平仓明细」）。同一天的成交分不出先后，无法按成交时间聚合。请导入带「成交时间」列的「成交明细」工作表。 |
| 交易复盘提示“当前筛选下只有开仓，没有平仓” | 曲线只统计「平」的成交。这个筛选范围里的成交都还没有平仓，把时间范围拉长，或换一个有平仓的品种。 |
| 交易复盘打开后，X 轴只有几个日期、没有时间 | 正常：多个交易日同时显示时每段只有几十个像素，放不下时间标签。用滚轮或下方滑块放大到一两个交易日，边界时间和段名就会出现。 |
| 交易复盘里有几笔成交叠在同一个位置（夜盘 23:00 处、或某段的边界上） | 这些成交落在四个固定时段之外（夜盘延续到凌晨、集合竞价、撮合延迟），被归入最近的时段、贴在该段边界上，悬停时一起列出，各自显示真实时间。夜盘晚于 23:00 收盘的品种，需调整 `backend/core/review.py` 里 `SESSIONS` 的夜盘结束时间。 |
| 交易复盘提示“交易记录已失效” | sidecar 重启过（内存里的记录已清空），重新导入文件即可。 |
| 修改了 `backend/core/review.py` 但没有效果 | 开发模式下后端是打包后的 exe，改 Python 代码后需要重新执行 `npm run backend:build`。 |
| 提示「未找到后端可执行文件」 | 确认 `src-tauri/backend-dist/python-backend.exe` 存在，没有则执行 `npm run backend:build`。 |
| Rust 编译失败 | `rustup update`，必要时 `cd src-tauri && cargo clean`。 |
| 前端白屏 | 先 `npm run frontend:dev`，浏览器访问 http://localhost:5173 确认前端本身正常。 |
| 每次启动直接进入主页 | 登录态应在 `sessionStorage`，若仍出现，清理应用的 WebView 缓存目录后重试。 |

## 更多文档

- [`docs/README_BACKTEST.md`](docs/README_BACKTEST.md)：回测功能使用说明
- [`frontend/README.md`](frontend/README.md)：前端说明
- `packaging/python-backend.spec`：后端打包定义
