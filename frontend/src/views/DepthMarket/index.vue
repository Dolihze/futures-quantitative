<template>
  <div class="depth-container">
    <!-- 顶部导航栏 -->
    <nav class="navbar">
      <div class="nav-left">
        <router-link to="/" class="back-btn">
          <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round">
            <polyline points="15 18 9 12 15 6"/>
          </svg>
          返回首页
        </router-link>
        <h1 class="nav-page-title">深度行情</h1>
      </div>
      <div class="nav-right">
        <UserMenu />
      </div>
    </nav>

    <!-- 页面顶部：自选 / 所有合约切换 + 搜索 + 刷新，两个视图共用 -->
    <div class="scope-bar">
      <el-radio-group v-model="scope" size="small">
        <el-radio-button value="watch">自选合约</el-radio-button>
        <el-radio-button value="all">所有合约</el-radio-button>
        <el-radio-button value="lhb">龙虎榜</el-radio-button>
      </el-radio-group>
      <el-input
        v-if="scope !== 'lhb'"
        v-model="keyword"
        size="small"
        clearable
        placeholder="搜索合约代码 / 名称"
        class="all-search"
      />
      <span v-if="scope !== 'lhb'" class="all-count">
        <template v-if="scope === 'all'">共 {{ filteredContracts.length }} 个合约，自选 {{ watchCount }}/{{ MAX_WATCH }} 个</template>
        <template v-else>自选 {{ watchCount }}/{{ MAX_WATCH }} 个合约</template>
      </span>
      <a v-if="scope !== 'lhb'" class="saved-files-refresh" :class="{ disabled: contractsLoading }" @click="loadContracts">刷新</a>
      <a v-else class="saved-files-refresh" @click="lhbRef?.reload()">刷新</a>
      <router-link to="/database" class="manage-link inline">管理 / 导入数据 →</router-link>
    </div>

    <!-- 龙虎榜：每日席位持仓排名，支持日期 / 品种筛选。v-if 切走时卸载，切回来重新取最新数据 -->
    <DepthLhb v-if="scope === 'lhb'" ref="lhbRef" />

    <!-- 所有合约：一张大表，列出全部已导入合约；不展示深度行情，选合约加入自选后进入自选查看 -->
    <div v-if="scope === 'all'" class="all-container">
      <div class="all-card">
      <el-table
        :data="pagedContracts"
        v-loading="contractsLoading"
        class="all-table"
        height="100%"
        row-key="symbol"
        empty-text="还没有历史数据，请先到「数据库管理」导入 tick 数据"
        @sort-change="onSortChange"
      >
        <el-table-column prop="symbol" label="合约" min-width="90" sortable="custom">
          <template #default="{ row }">
            <span class="contract-symbol">{{ row.symbol }}</span>
            <el-tag v-if="isWatched(row.symbol)" size="small" type="warning" class="watch-tag">自选</el-tag>
          </template>
        </el-table-column>
        <el-table-column prop="name" label="名称" min-width="90" show-overflow-tooltip />
        <el-table-column label="数据范围" min-width="135">
          <template #default="{ row }">{{ rangeText(row) }}</template>
        </el-table-column>
        <el-table-column prop="dayCount" label="交易日" width="90" align="right" sortable="custom" />
        <el-table-column prop="tickCount" label="Tick 数" width="110" align="right" sortable="custom">
          <template #default="{ row }">{{ compactNum(row.tickCount) }}</template>
        </el-table-column>
        <el-table-column label="操作" width="200" align="center">
          <template #default="{ row }">
            <el-button size="small" type="primary" link @click="enterWatch(row.symbol)">进入自选</el-button>
            <el-button
              v-if="isWatched(row.symbol)"
              size="small"
              link
              @click="removeWatch(row.symbol)"
            >移出自选</el-button>
            <el-button v-else size="small" link @click="addWatch(row.symbol)">加入自选</el-button>
          </template>
        </el-table-column>
      </el-table>
      </div>

      <div class="all-pager">
        <el-pagination
          v-model:current-page="page"
          v-model:page-size="pageSize"
          :page-sizes="PAGE_SIZES"
          :total="filteredContracts.length"
          layout="total, prev, pager, next, sizes"
          background
          size="small"
        />
      </div>
    </div>

    <div v-else-if="scope === 'watch'" class="main-container">
      <!-- 左侧：自选合约，点击切换 -->
      <aside class="sidebar">
        <div class="control-panel">
          <div v-if="!filteredWatchContracts.length" class="contract-empty">
            <template v-if="contractsLoading || !contractsLoaded">加载中...</template>
            <template v-else-if="!contracts.length">
              还没有历史数据。
              <router-link to="/database" class="empty-link">去「数据库管理」导入 tick 数据 →</router-link>
            </template>
            <template v-else-if="watchContracts.length">没有匹配的自选合约</template>
            <template v-else>
              还没有自选合约。
              <a class="empty-link" @click="scope = 'all'">去「所有合约」里选择 →</a>
            </template>
          </div>

          <ul v-else class="contract-list">
            <li
              v-for="c in filteredWatchContracts"
              :key="c.symbol"
              class="contract-item"
              :class="{ active: c.symbol === currentSymbol, disabled: loading }"
              :title="`${c.symbol}  ${c.fileCount} 个文件`"
              @click="openContract(c.symbol)"
            >
              <div class="contract-main">
                <span class="contract-symbol">{{ c.symbol }}</span>
                <span v-if="c.name" class="contract-name">{{ c.name }}</span>
                <a class="contract-remove" title="移出自选" @click.stop="removeWatch(c.symbol)">✕</a>
              </div>
              <div class="contract-meta">
                {{ rangeText(c) }} · {{ c.dayCount }} 个交易日 · {{ compactNum(c.tickCount) }} 笔
              </div>
            </li>
          </ul>

          <div v-for="(w, i) in warnings" :key="i" class="depth-warning">⚠ {{ w }}</div>
        </div>
      </aside>

      <!-- 右侧：工具栏 + K 线 + 盘口 -->
      <!-- 切换合约加载中（loading）整个图表区锁定：工具栏、图表、回放条、盘口都不可操作，避免对着旧数据操作或和新合约的请求互相覆盖 -->
      <div class="chart-container" :class="{ locked: loading }" :aria-busy="loading">
        <div v-if="fileInfo" class="chart-header">
          <div class="toolbar">
            <div class="info-item">
              <el-radio-group v-model="viewMode" size="small" @change="onViewModeChange">
                <el-radio-button value="kline">K 线</el-radio-button>
                <el-radio-button value="footprint">足迹图</el-radio-button>
              </el-radio-group>
            </div>
            <div class="info-item">
              <span class="info-label">周期:</span>
              <el-radio-group v-model="period" size="small" @change="loadKline">
                <el-radio-button v-for="p in PERIOD_OPTIONS" :key="p.value" :value="p.value">{{ p.label }}</el-radio-button>
              </el-radio-group>
            </div>
            <div class="info-item">
              <span class="info-label">交易日:</span>
              <el-select v-model="day" size="small" class="day-select" :disabled="period === 1440" @change="loadKline">
                <el-option label="全部" value="" />
                <el-option v-for="d in fileInfo.days" :key="d" :label="d" :value="d" />
              </el-select>
            </div>
            <el-popover placement="bottom-end" :width="280" trigger="click" popper-class="depth-settings">
              <template #reference>
                <el-button size="small" class="settings-btn">⚙ 设置</el-button>
              </template>
              <div class="settings-panel">
                <div class="settings-title">足迹图设置</div>
                <div class="settings-row">
                  <span class="settings-label">大单阈值（手）</span>
                  <el-input-number
                    v-model="bigOrder"
                    :min="1"
                    :max="100000"
                    :step="10"
                    size="small"
                    controls-position="right"
                  />
                </div>
                <div class="settings-tip">单笔 tick 成交量 ≥ 阈值，在足迹图上用圆圈标出。默认 {{ DEFAULT_BIG_ORDER }} 手，修改后自动保存。</div>
                <el-button size="small" @click="bigOrder = DEFAULT_BIG_ORDER">恢复默认</el-button>
              </div>
            </el-popover>
          </div>
        </div>
        <!-- 该品种的交易时段（夜盘收盘时间随品种而变）；日线不显示 -->
        <div v-if="fileInfo && sessionText && period !== 1440" class="depth-sessions" :title="sessionText">{{ sessionText }}</div>

        <div class="depth-body">
          <div class="depth-main">
            <DepthKline
              v-if="viewMode === 'kline'"
              :bars="bars"
              :sessions="sessions"
              :loading="klineLoading"
              :selected-index="selectedBar"
              :empty-title="fileInfo ? '这个范围没有 K 线' : emptyTitle"
              :empty-desc="fileInfo ? '换一个周期或交易日试试' : emptyDesc"
              @hover="onHover"
              @select="onSelect"
            />
            <DepthFootprint
              v-else
              :bars="bars"
              :sessions="sessions"
              :big-orders="bigOrders"
              :big-order="bigOrder"
              :tick-size="tickSize"
              :loading="klineLoading"
              :selected-index="selectedBar"
              :empty-title="footprintError ? '无法生成足迹图' : fileInfo ? '这个范围没有数据' : emptyTitle"
              :empty-desc="footprintError || (fileInfo ? '换一个周期或交易日试试' : emptyDesc)"
              @hover="onHover"
              @select="onSelect"
            />

            <!-- 回放控制条 -->
            <div v-if="fileInfo" class="replay-bar">
              <el-button size="small" :disabled="!canStep" @click="step(-1)">◀ 上一笔</el-button>
              <el-button size="small" type="primary" :disabled="!canStep" @click="togglePlay">
                {{ playing ? '⏸ 暂停' : '▶ 回放' }}
              </el-button>
              <el-button size="small" :disabled="!canStep" @click="step(1)">下一笔 ▶</el-button>
              <div class="replay-speed">
                <span class="info-label">速度:</span>
                <el-select v-model="speed" size="small" class="speed-select">
                  <el-option v-for="s in SPEEDS" :key="s.value" :label="s.label" :value="s.value" />
                </el-select>
              </div>
              <span class="replay-pos">
                {{ cursor >= 0 ? `第 ${(cursor + 1).toLocaleString()} / ${fileInfo.tickCount.toLocaleString()} 笔` : '点击 K 线选择起点' }}
              </span>
              <span v-if="fileInfo.levels === 0" class="replay-note">无盘口列</span>
            </div>
          </div>

          <div class="depth-side">
            <DepthBook :book="shownBook" :prev-price="prevPrice" :loading="bookLoading" :live="playing" />
          </div>
        </div>
      </div>
    </div>
  </div>
</template>

<script setup>
import { ref, shallowRef, computed, watch, onMounted, onActivated, onDeactivated, onUnmounted } from 'vue'
import { useRoute } from 'vue-router'
import { notify } from '@/utils/notify'
import { SETTING_DEPTH_WATCHLIST } from '@/api/settings'
import { createBackendSetting } from '@/utils/backendSetting'
import { sessionSummary } from '@/utils/tradingSessions'
import {
  getDepthContracts, openDepthContract, warmupDepthContracts,
  getDepthKline, getDepthFootprint, getDepthTicks
} from '@/api'
import DepthKline from './DepthKline.vue'
import DepthFootprint from './DepthFootprint.vue'
import DepthBook from './DepthBook.vue'
import DepthLhb from './DepthLhb.vue'

// App.vue 的 <KeepAlive include> 按这个名字匹配：退出页面时整页（图表实例、K 线、视图缩放、盘口缓存）保留在内存里，重进几乎瞬开
defineOptions({ name: 'DepthMarket' })

const PERIOD_OPTIONS = [
  { value: 1, label: '1分' }, { value: 5, label: '5分' }, { value: 15, label: '15分' },
  { value: 30, label: '30分' }, { value: 60, label: '60分' }, { value: 1440, label: '日线' }
]
// 回放速度 = 每秒推进的 tick 笔数
const SPEEDS = [
  { value: 2, label: '2 笔/秒' }, { value: 5, label: '5 笔/秒' }, { value: 10, label: '10 笔/秒' },
  { value: 30, label: '30 笔/秒' }, { value: 100, label: '100 笔/秒' }
]
const CHUNK = 200   // 回放预取块大小（笔）

// ---------- 状态 ----------
const route = useRoute()
const loading = ref(false)
const warnings = ref([])
const fileInfo = ref(null)        // { depthId, filename, symbol, name, tickCount, levels, days, start, end }
const period = ref(1)
const day = ref('')
// bars 动辄几千上万根（足迹图每根还带价位数组），只整体替换、从不改内部字段：shallowRef 避免 Vue 给每个元素套 Proxy
const bars = shallowRef([])
const sessions = ref(null)         // 当前合约品种的交易时段（后端随 K 线返回）
const sessionText = computed(() => sessionSummary(sessions.value))
const klineLoading = ref(false)

// 视图：K 线 / 足迹图。两个视图共用周期、交易日、游标、盘口、回放；足迹图的数据里自带 K 线，bars 直接取它
const viewMode = ref('kline')
const bigOrders = ref([])          // 足迹图接口返回的大单（按请求时的阈值过滤过；前端再按当前阈值过滤）
const tickSize = ref(1)
const footprintError = ref('')

// 大单阈值（手）：默认 100，修改后持久化到 localStorage，下次打开保持
const DEFAULT_BIG_ORDER = 100
const BIG_ORDER_KEY = 'depth.bigOrder'
function loadBigOrder() {
  const n = Number(localStorage.getItem(BIG_ORDER_KEY))
  return Number.isFinite(n) && n >= 1 ? Math.floor(n) : DEFAULT_BIG_ORDER
}
const bigOrder = ref(loadBigOrder())

// 没有打开任何合约时图区的提示：加载中 / 没有数据（引导去数据库管理）/ 有数据但还没选
const emptyTitle = computed(() => {
  if (loading.value || contractsLoading.value || !contractsLoaded.value) return '正在加载...'
  if (!contracts.value.length) return '还没有历史数据'
  return watchContracts.value.length ? '请选择合约' : '还没有自选合约'
})
const emptyDesc = computed(() => {
  if (loading.value || contractsLoading.value || !contractsLoaded.value) return ''
  if (!contracts.value.length) return '请先到「数据库管理」导入历史 tick 数据，导入后可在「所有合约」里加入自选'
  return watchContracts.value.length ? '从左侧点击一个自选合约查看行情' : '请先到「所有合约」里选择合约加入自选'
})

// 从 axios 错误里取后端给的可读提示（silent 请求不会弹全局提示）
function errorText(error, fallback) {
  const data = error?.response?.data
  if (data?.message) return data.message
  if (error?.code === 'ECONNABORTED') return '请求超时，请稍后重试'
  if (error?.request && !error?.response) return '无法连接后端服务，请确认应用已正常启动'
  const status = error?.response?.status
  if (status === 404 || status === 405) return `${fallback}：后端不支持这个操作（HTTP ${status}），可能是后端版本过旧，请重启后端`
  if (status === 502 || status === 503 || status === 504) return `${fallback}：后端没有响应（HTTP ${status}），请确认后端已启动`
  if (status) return `${fallback}（HTTP ${status}）`
  return error?.message ? `${fallback}：${error.message}` : fallback
}

// ---------- 合约列表 ----------
// 数据的导入和删除在「数据库管理」模块；这里只负责选合约、看图。
// 一个合约可能对应多个文件（比如每个交易日一个），后端会按合约合并成一条时间线。
const contracts = ref([])
const contractsLoaded = ref(false)    // 后端完整合约列表是否已到达（之前自选列表只能显示本地摘要）
const contractsLoading = ref(false)
const currentSymbol = computed(() => fileInfo.value?.symbol || '')

// 自选合约摘要的本地副本：列表项只用到这几个字段（不含每个文件 / 每个交易日的明细，体积很小）。
// 进页面时先拿它渲染自选列表，不用等后端把 100 多个合约的完整台账（近 2MB）返回；真实数据到达后整体替换
const WATCH_SUMMARY_KEY = 'depth.watchSummary'
const SUMMARY_FIELDS = ['symbol', 'name', 'fileCount', 'dayCount', 'tickCount', 'start', 'end']
function readWatchSummary() {
  try {
    const list = JSON.parse(localStorage.getItem(WATCH_SUMMARY_KEY) || '[]')
    return Array.isArray(list)
      ? list
        .filter((c) => c && typeof c.symbol === 'string' && typeof c.start === 'string' && typeof c.end === 'string')
        .map((c) => ({ ...c, symbol: c.symbol.toUpperCase() }))   // 旧摘要里的小写合约代码
      : []
  } catch {
    return []
  }
}
function saveWatchSummary() {
  try {
    const watched = new Set(watchlist.value)
    const slim = contracts.value
      .filter((c) => watched.has(c.symbol))
      .map((c) => Object.fromEntries(SUMMARY_FIELDS.map((k) => [k, c[k]])))
    localStorage.setItem(WATCH_SUMMARY_KEY, JSON.stringify(slim))
  } catch { /* 存储不可用：只是少一次提前渲染 */ }
}

async function loadContracts() {
  contractsLoading.value = true
  try {
    const res = await getDepthContracts()
    contracts.value = res.contracts || []
    contractsLoaded.value = true
    saveWatchSummary()
    return contracts.value
  } catch (error) {
    contracts.value = []
    contractsLoaded.value = true
    notify.error(errorText(error, '读取合约列表失败'))
    return []
  } finally {
    contractsLoading.value = false
  }
}

let hasOpened = false   // 本次页面会话内是否已经成功打开过合约
// 解析结果设为当前数据：重置回放状态。
// 首次打开默认看最后一个交易日的 1 分钟线；切换合约时保留之前选的周期和交易日，
// 交易日在新合约里不存在时才退回到新合约的最后一个交易日
async function applyResult(res) {
  stopPlay()
  resetCursor()
  const isSwitch = hasOpened          // 之前已经打开过合约 = 切换合约（fileInfo 可能被临时置空，不能用它判断）
  hasOpened = true
  const prevDay = day.value
  fileInfo.value = res
  warnings.value = res.warnings || []
  const lastDay = res.days?.length ? res.days[res.days.length - 1] : ''
  if (!isSwitch) {
    period.value = 1
    day.value = lastDay
  } else if (prevDay !== '' && !res.days?.includes(prevDay)) {
    day.value = lastDay
  }
  // 足迹图要 BS 列：当前合约没有时自动退回 K 线视图，避免一进来就是报错空白页
  if (viewMode.value === 'footprint' && res.hasBs === false) viewMode.value = 'kline'
  await loadKline()
}

let openSeq = 0
async function openContract(symbol) {
  if (loading.value || (symbol === currentSymbol.value && fileInfo.value)) return
  const seq = ++openSeq
  warnings.value = []
  stopPlay()   // 加载新合约期间图表区被锁定：正在回放的先停掉，别继续拿旧合约的 depthId 发请求
  loading.value = true
  try {
    const res = await openDepthContract(symbol)
    if (seq !== openSeq) return
    await applyResult(res)
  } catch (error) {
    if (seq !== openSeq) return
    notify.error(errorText(error, '打开合约失败'))
    // 合约已被删除 / 文件消失：刷新列表，别让用户对着一个点不开的条目
    if (error?.response?.data?.fileMissing) loadContracts()
  } finally {
    if (seq === openSeq) loading.value = false
  }
}

// ---------- 自选合约 / 所有合约 ----------
// scope：watch = 自选合约（默认，深度行情页面）；all = 所有合约（只有一张大表，不展示深度行情）；
// lhb = 龙虎榜（每日席位持仓排名，独立子组件 DepthLhb，自带日期 / 品种筛选，不依赖合约列表）
const scope = ref('watch')
const lhbRef = ref(null)   // 龙虎榜子组件，用于顶部「刷新」
const keyword = ref('')
const WATCH_KEY = 'depth.watchlist'   // 自选合约代码列表：存后端数据库，localStorage 只作本地副本

// 只认字符串数组；undefined 表示本地没有（区别于「用户清空了自选」的 []）
// 合约代码统一全大写（和行情库一致）：旧版本存下的小写自选（fu2701）在这里转成大写并去重
function normalizeWatch(v) {
  if (!Array.isArray(v)) return []
  return [...new Set(v.filter((s) => typeof s === 'string').map((s) => s.trim().toUpperCase()).filter(Boolean))]
}
function readLocalWatch() {
  try {
    const raw = localStorage.getItem(WATCH_KEY)
    return raw === null ? undefined : normalizeWatch(JSON.parse(raw))
  } catch {
    return undefined
  }
}
const watchlist = ref(readLocalWatch() || [])
// 清理 WebView 数据、整体导出 / 迁移都不会丢自选；后端没有而本地有旧值时一次性迁移，后端不可用时继续用本地值
const watchSync = createBackendSetting({
  key: SETTING_DEPTH_WATCHLIST,
  readLocal: readLocalWatch,
  writeLocal: (v) => {
    try { localStorage.setItem(WATCH_KEY, JSON.stringify(v)) } catch { /* 存储不可用：本次会话内仍有效 */ }
  },
  apply: (v) => { watchlist.value = normalizeWatch(v) },
  snapshot: () => [...watchlist.value],
  onSaveError: () => notify.error('自选合约保存失败，重启后可能恢复为之前的自选')
})
watch(watchlist, () => watchSync.save(), { deep: true })

// 合约代码全大写（URL ?symbol= 等外部来源可能是小写）
const upper = (s) => String(s || '').trim().toUpperCase()
const isWatched = (symbol) => watchlist.value.includes(upper(symbol))
// 只展示台账里仍存在的自选合约（合约被删除后自动不显示，但保留在列表里，重新导入后恢复），顺序按加入先后
const cachedWatch = readWatchSummary()
const watchContracts = computed(() => {
  // 完整列表还没到：用本地摘要先渲染（顺序按自选）；到了以后端为准（已删除的合约自动消失）
  const source = contractsLoaded.value ? contracts.value : cachedWatch
  const map = new Map(source.map((c) => [c.symbol, c]))
  return watchlist.value.map((s) => map.get(s)).filter(Boolean)
})
const watchCount = computed(() => watchContracts.value.length)
// 搜索框两个视图共用：按合约代码 / 名称过滤
const matchKeyword = (c) => {
  const k = keyword.value.trim().toLowerCase()
  return !k || c.symbol.toLowerCase().includes(k) || (c.name || '').toLowerCase().includes(k)
}
const filteredWatchContracts = computed(() => watchContracts.value.filter(matchKeyword))

// 所有合约大表：前端排序 + 分页（排序作用于全量过滤结果，再切页）
const PAGE_SIZES = [20, 50, 100]
const page = ref(1)
const pageSize = ref(20)
const sortState = ref({ prop: '', order: '' })   // order: 'ascending' | 'descending' | ''
function onSortChange({ prop, order }) {
  sortState.value = { prop: order ? prop : '', order: order || '' }
}
// 已加入自选的合约始终置顶；自选内部、非自选内部各自保持当前排序（Array.sort 稳定）
const filteredContracts = computed(() => {
  let list = contracts.value.filter(matchKeyword)
  const { prop, order } = sortState.value
  if (prop && order) {
    const dir = order === 'ascending' ? 1 : -1
    list = [...list].sort((a, b) => {
      const x = a[prop]
      const y = b[prop]
      return (typeof x === 'number' && typeof y === 'number' ? x - y : String(x).localeCompare(String(y))) * dir
    })
  }
  const watched = new Set(watchlist.value)
  return [...list.filter((c) => watched.has(c.symbol)), ...list.filter((c) => !watched.has(c.symbol))]
})
const pagedContracts = computed(() => {
  const start = (page.value - 1) * pageSize.value
  return filteredContracts.value.slice(start, start + pageSize.value)
})
// 搜索、每页条数、排序变化后回到第一页；数据变少导致当前页越界时收回到最后一页
watch([keyword, pageSize, sortState], () => { page.value = 1 })
watch(filteredContracts, (list) => {
  const maxPage = Math.max(1, Math.ceil(list.length / pageSize.value))
  if (page.value > maxPage) page.value = maxPage
})

// 自选上限：10 个。只统计库里仍存在的合约；已被删除的残留项在新增时顺手清掉
const MAX_WATCH = 10
function addWatch(symbol) {
  symbol = upper(symbol)
  if (isWatched(symbol)) return true
  const alive = new Set(contracts.value.map((c) => c.symbol))
  const kept = watchlist.value.filter((s) => alive.has(s))
  if (kept.length >= MAX_WATCH) {
    notify.warning(`自选合约最多 ${MAX_WATCH} 个，请先移出不需要的合约`)
    return false
  }
  watchlist.value = [...kept, symbol]
  return true
}
function removeWatch(symbol) {
  watchlist.value = watchlist.value.filter((s) => s !== symbol)
  // 移出的正是当前打开的合约：切到下一个自选合约，没有则清空图区
  if (symbol === currentSymbol.value) {
    stopPlay()
    const next = watchContracts.value[0]
    fileInfo.value = null
    bars.value = []
    resetCursor()
    if (next) openContract(next.symbol)
  }
}
// 从大表进入自选：加入自选（如未加入），切回自选界面并打开该合约
function enterWatch(symbol) {
  if (!addWatch(symbol)) return
  scope.value = 'watch'
  openContract(symbol)
}

// 离开自选界面（切到所有合约）时停掉回放，避免后台继续请求
watch(scope, (v) => {
  if (v !== 'watch') stopPlay()
  else if (!fileInfo.value) openDefault()
})

// 默认打开：URL 的 ?symbol= > 列表第一个自选合约；只在自选合约范围内选，没有自选则留空图区
function openDefault() {
  const list = watchContracts.value
  if (!list.length) return
  const q = upper(route.query.symbol)
  const want = q && list.some((c) => c.symbol === q) ? q : list[0].symbol
  return openContract(want)
}

// 进入页面：默认展示自选合约。从数据库管理点「查看」带 ?symbol= 过来时，该合约自动加入自选
async function autoOpen() {
  // 先预热：本地自选（后端没有较新的值时就是最终自选）立刻通知后端在后台解析，和下面两个请求并行，
  // 等到真正打开默认合约时往往已经解析好、直接命中缓存。预热失败不影响任何功能
  warmupWatch()
  // 先和后端对账再选默认合约：否则会按本地旧自选打开，随后后端自选到达又被覆盖，界面跳一下
  const [list] = await Promise.all([loadContracts(), watchSync.start()])
  if (!list.length) return
  const q = upper(route.query.symbol)
  if (q && list.some((c) => c.symbol === q)) addWatch(q)
  warmupWatch()   // 后端自选可能和本地不同：对账后再补一次（已排队 / 已缓存的后端会自动跳过）
  await openDefault()
}

// 预热顺序：URL 指定的 > 自选列表顺序（第一个就是默认打开的），让用户最可能点开的合约先解析
function warmupWatch() {
  const q = route.query.symbol
  const order = [typeof q === 'string' ? upper(q) : '', ...watchlist.value]
  // URL 指定的会被 autoOpen 自动加入自选，直接算
  const symbols = [...new Set(order.filter(Boolean))]
  if (symbols.length) warmupDepthContracts(symbols).catch(() => {})
}

// 从数据库管理跳回来时 query 可能变化（同一个组件实例复用），跟着切换
watch(() => route.query.symbol, (sym) => {
  const s = upper(sym)
  if (s && contracts.value.some((c) => c.symbol === s)) enterWatch(s)
})

const compactNum = (n) => (n >= 10000 ? `${(n / 10000).toFixed(n >= 100000 ? 0 : 1)} 万` : String(n))
// 时间范围：同一年内省略年份，跨度大时才显示年
const rangeText = (c) => {
  const a = c.start.slice(0, 10)
  const b = c.end.slice(0, 10)
  const short = (d) => d.slice(5)
  if (a.slice(0, 4) !== b.slice(0, 4)) return `${a} ~ ${b}`
  return a === b ? short(a) : `${short(a)} ~ ${short(b)}`
}

onMounted(autoOpen)

// ---------- KeepAlive：离开 / 重新进入 ----------
// 页面被缓存后，退出不会卸载、重进不会再走 onMounted。首次进入时 onActivated 紧跟 onMounted 触发，用标志位跳过。
let firstActivation = true
// 离开时：停掉回放和各类定时器（缓存中的页面不该在后台继续请求），把没发出的自选修改立刻发出。状态本身全部保留
onDeactivated(() => {
  stopPlay()
  clearTimeout(hoverTimer)
  clearTimeout(bigTimer)
  watchSync.flush()
})
// 重新进入：整页还在内存里，直接显示；只做「静默」的数据新鲜度检查，不阻塞、不闪烁
onActivated(() => {
  if (firstActivation) {
    firstActivation = false
    return
  }
  refreshOnReenter()
})

// 数据库管理页可能导入 / 删除了合约：静默拉一次最新台账（不显示加载态、不清空图区）。
// 当前合约被删除时才收尾；其余情况图表和选中状态原样保留。后端缓存被淘汰的情况由 loadKline 的 expired 重开路径兜底
async function refreshOnReenter() {
  warmupWatch()   // 后端缓存可能被回测 / 复盘挤掉：重进时顺手后台预热，下一次点开仍然很快
  try {
    const res = await getDepthContracts()
    contracts.value = res.contracts || []
    contractsLoaded.value = true
    saveWatchSummary()
  } catch {
    return   // 取不到就沿用旧列表，不打扰用户
  }
  const sym = currentSymbol.value
  if (sym && !contracts.value.some((c) => c.symbol === sym)) {
    // 当前合约已被删除：清空图区并切到下一个自选合约（和 removeWatch 的收尾一致）
    fileInfo.value = null
    bars.value = []
    resetCursor()
    openDefault()
  } else if (!fileInfo.value && scope.value === 'watch') {
    openDefault()
  }
  // 从数据库管理点「查看」带 ?symbol= 回来：和上次 query 相同时 watch 不会触发，这里补一次（enterWatch 对已打开的合约是空操作）
  const q = route.query.symbol
  if (q && contracts.value.some((c) => c.symbol === q) && q !== currentSymbol.value) enterWatch(String(q))
}

// ---------- K 线 / 足迹图 ----------
// 足迹图接口一次返回 K 线 + 价位成交量 + 大单，切到足迹图时 bars 就是它的结果（字段是 K 线的超集）。
// 大单接口按「当前阈值与 100 取小」请求：前端调高阈值时本地过滤即可，调低阈值时才需要重新请求（见 watch bigOrder）
let klineSeq = 0
let reopening = false   // 防止「失效 -> 重开 -> 又失效」死循环
let fetchedBigOrder = DEFAULT_BIG_ORDER   // 当前 bigOrders 是按多大的阈值取回来的
async function loadKline() {
  if (!fileInfo.value) return
  const seq = ++klineSeq
  stopPlay()
  resetCursor()
  klineLoading.value = true
  footprintError.value = ''
  try {
    const params = {
      depthId: fileInfo.value.depthId,
      period: period.value,
      day: period.value === 1440 ? '' : day.value
    }
    if (viewMode.value === 'footprint') {
      fetchedBigOrder = bigOrder.value
      const res = await getDepthFootprint({ ...params, bigOrder: fetchedBigOrder })
      if (seq !== klineSeq) return
      sessions.value = res.sessions || null
      bars.value = res.bars || []
      bigOrders.value = res.bigOrders || []
      tickSize.value = res.tickSize || 1
    } else {
      const res = await getDepthKline(params)
      if (seq !== klineSeq) return
      sessions.value = res.sessions || null
      bars.value = res.bars || []
    }
  } catch (error) {
    if (seq !== klineSeq) return
    bars.value = []
    bigOrders.value = []
    if (error?.response?.data?.expired) {
      // 后端重启 / 缓存被淘汰：数据本身还在磁盘上，自动按合约重新打开，用户无感
      const sym = fileInfo.value?.symbol
      fileInfo.value = null
      if (sym && !reopening) {
        reopening = true
        try { await openContract(sym) } finally { reopening = false }
      } else {
        notify.error(error.response.data.message)
      }
    } else if (viewMode.value === 'footprint') {
      // 足迹图失败（比如文件没有 BS 列）放在图区里说明，不占用左侧错误栏
      footprintError.value = errorText(error, '生成足迹图失败')
    } else {
      notify.error(errorText(error, '生成 K 线失败'))
    }
  } finally {
    if (seq === klineSeq) klineLoading.value = false
  }
}

function onViewModeChange() {
  loadKline()
}

// 阈值变化：保存；足迹图下，调低阈值（比已取回数据用的阈值更小）需要重新请求才能拿到更多大单，
// 调高则前端本地过滤。请求做 400ms 防抖，避免连续点步进按钮时频繁请求
let bigTimer = null
watch(bigOrder, (v) => {
  const n = Math.max(1, Math.floor(Number(v) || DEFAULT_BIG_ORDER))
  localStorage.setItem(BIG_ORDER_KEY, String(n))
  if (viewMode.value !== 'footprint' || !fileInfo.value) return
  if (n < fetchedBigOrder) {
    clearTimeout(bigTimer)
    bigTimer = setTimeout(async () => {
      try {
        const res = await getDepthFootprint({
          depthId: fileInfo.value.depthId,
          period: period.value,
          day: period.value === 1440 ? '' : day.value,
          bigOrder: n
        })
        bigOrders.value = res.bigOrders || []
        fetchedBigOrder = n
      } catch {
        // 取不到就沿用已有的大单，不打扰用户
      }
    }, 400)
  }
})

// ---------- 历史盘口 ----------
// 盘口来源三种：悬停（预览，不改变游标）、点击/步进/回放（游标，定格）。
// 悬停时显示该 K 线最后一笔 tick 的盘口；鼠标移开恢复显示游标的盘口。
const cursor = ref(-1)              // 当前定格 / 回放所在的 tick 序号，-1 = 未选择
const selectedBar = ref(-1)         // 游标所在的 K 线序号（图上高亮）
const cursorBook = ref(null)
const hoverBook = ref(null)
const bookLoading = ref(false)
const prevPrice = ref(null)
const shownBook = computed(() => hoverBook.value || cursorBook.value)

// tick 缓存：序号 -> book，回放时按块预取，避免逐笔请求
const tickCache = new Map()
const TICK_CACHE_MAX = 5000

function cachePut(list) {
  for (const t of list) tickCache.set(t.index, t)
  // 简单的容量控制：超出时删掉最早插入的一批
  if (tickCache.size > TICK_CACHE_MAX) {
    const drop = tickCache.size - TICK_CACHE_MAX
    let i = 0
    for (const k of tickCache.keys()) {
      if (i++ >= drop) break
      tickCache.delete(k)
    }
  }
}

function resetCursor() {
  cursor.value = -1
  selectedBar.value = -1
  cursorBook.value = null
  hoverBook.value = null
  prevPrice.value = null
  tickCache.clear()
}

// 取第 index 笔的盘口：先查缓存，没有则拉一块（以 index 开头，往后 CHUNK 笔）
async function fetchTick(index, prefetchBack = false) {
  if (tickCache.has(index)) return tickCache.get(index)
  const start = prefetchBack ? Math.max(index - CHUNK + 1, 0) : index
  const res = await getDepthTicks({ depthId: fileInfo.value.depthId, start, count: CHUNK })
  cachePut(res.ticks || [])
  return tickCache.get(index) || null
}

// 悬停预览：节流到下一帧，避免鼠标快速滑动时发出大量请求
let hoverTimer = null
let hoverSeq = 0
function onHover(i) {
  clearTimeout(hoverTimer)
  if (i < 0) {
    hoverSeq++
    hoverBook.value = null
    return
  }
  const bar = bars.value[i]
  if (!bar) return
  hoverTimer = setTimeout(async () => {
    const seq = ++hoverSeq
    try {
      const t = await fetchTick(bar.ti1, true)
      if (seq === hoverSeq) hoverBook.value = t
    } catch {
      // 预览失败不打扰用户
    }
  }, 40)
}

// 点击 K 线：游标定位到这根 K 线的第一笔 tick，作为回放起点
async function onSelect(i) {
  const bar = bars.value[i]
  if (!bar) return
  stopPlay()
  selectedBar.value = i
  await moveTo(bar.ti0)
}

async function moveTo(index) {
  const total = fileInfo.value?.tickCount || 0
  if (index < 0 || index >= total) return false
  bookLoading.value = true
  try {
    const t = await fetchTick(index)
    if (!t) return false
    const prev = index > 0 ? tickCache.get(index - 1) : null
    prevPrice.value = prev ? prev.price : null
    cursor.value = index
    cursorBook.value = t
    hoverBook.value = null
    syncSelectedBar(index)
    return true
  } catch (error) {
    notify.error(errorText(error, '获取盘口失败'))
    return false
  } finally {
    bookLoading.value = false
  }
}

// 游标所在 tick 属于哪根 K 线（二分查找；K 线按 ti0 升序）
function syncSelectedBar(index) {
  const arr = bars.value
  let lo = 0
  let hi = arr.length - 1
  let ans = -1
  while (lo <= hi) {
    const mid = (lo + hi) >> 1
    if (arr[mid].ti0 <= index) { ans = mid; lo = mid + 1 } else { hi = mid - 1 }
  }
  selectedBar.value = ans >= 0 && index <= arr[ans].ti1 ? ans : -1
}

// ---------- 步进 / 回放 ----------
const canStep = computed(() => !!fileInfo.value && bars.value.length > 0)
const speed = ref(10)
const playing = ref(false)
let playTimer = null

async function step(delta) {
  stopPlay()
  if (cursor.value < 0) {
    // 还没选起点：从第一根 K 线的第一笔开始
    const first = bars.value[0]
    if (!first) return
    await moveTo(first.ti0)
    return
  }
  await moveTo(cursor.value + delta)
}

function togglePlay() {
  if (playing.value) {
    stopPlay()
    return
  }
  startPlay()
}

async function startPlay() {
  if (cursor.value < 0) {
    const first = bars.value[0]
    if (!first) return
    if (!(await moveTo(first.ti0))) return
  }
  playing.value = true
  scheduleTick()
}

// 用 setTimeout 链而不是 setInterval：每一步等盘口取到再排下一步，网络慢时不会堆积请求
function scheduleTick() {
  clearTimeout(playTimer)
  const interval = Math.max(1000 / speed.value, 16)
  playTimer = setTimeout(async () => {
    if (!playing.value) return
    // 高速时每个定时器推进多笔，保证实际速率接近设定值
    const stepN = Math.max(1, Math.round((speed.value * interval) / 1000))
    const next = cursor.value + stepN
    const total = fileInfo.value?.tickCount || 0
    if (next >= total) {
      await moveTo(total - 1)
      stopPlay()
      return
    }
    // 预取：缓存里没有下一块就提前拉
    if (!tickCache.has(next)) {
      try { await fetchTick(next) } catch { stopPlay(); return }
    }
    if (!playing.value) return
    await moveTo(next)
    // 回放越出当前 K 线范围（比如选了单日）时就停
    if (playing.value) scheduleTick()
  }, interval)
}

function stopPlay() {
  playing.value = false
  clearTimeout(playTimer)
}

// 回放中改速度：立刻按新速度重排下一步
watch(speed, () => {
  if (playing.value) scheduleTick()
})

onUnmounted(() => {
  watchSync.dispose()
  stopPlay()
  clearTimeout(hoverTimer)
  clearTimeout(bigTimer)
})
</script>

<style scoped>
@import '@/styles/DepthMarket.css';
</style>

<!-- el-popover 的内容渲染在 body 下，不在本组件 DOM 内，scoped 样式命中不了，所以设置面板的样式单独用非 scoped 写，类名带 depth- 前缀避免冲突 -->
<style>
@import '@/styles/DepthMarketPopper.css';
</style>
