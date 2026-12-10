<template>
  <div class="backtest-container" :class="{ 'is-fill': !result && !loading }">
    <!-- 顶部导航栏 -->
    <nav class="navbar">
      <div class="nav-left">
        <router-link :to="backTo" class="back-btn">
          <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round">
            <polyline points="15 18 9 12 15 6"/>
          </svg>
          返回策略总览
        </router-link>
        <h1 class="nav-page-title">{{ strategyInfo?.name || '策略回测' }}</h1>
      </div>
      <div class="nav-right">
        <UserMenu />
      </div>
    </nav>

    <div class="detail-page">
      <!-- 工具条 -->
      <div class="overview-toolbar">
        <div class="toolbar-title">
          <span class="toolbar-sub">
            {{ result?.symbolName || params.symbol }} · {{ strategyInfo?.period || '-' }}分钟线 · {{ result?.stats.timeSpan || '--' }}
          </span>
        </div>
        <div class="toolbar-controls">
          <el-select
            v-model="params.symbol"
            class="toolbar-select"
            filterable
            placeholder="选择合约（来自数据库管理）"
            :disabled="loading || !contracts.length"
            @change="onSymbolChange"
          >
            <!-- 有最近记录：「最近使用」（最多 5 个，最新在上）+「全部合约」；没有记录时直接平铺，
                 不能用空标题的分组（el-option-group 无论 label 是否为空都会渲染一行标题）。
                 最近使用里的合约不在「全部合约」里重复出现：同一个 value 出现两次会让选中态 / 键盘导航错乱 -->
            <template v-if="recentContracts.length">
              <el-option-group label="最近使用">
                <el-option v-for="c in recentContracts" :key="c.symbol" :label="c.label" :value="c.symbol" />
              </el-option-group>
              <el-option-group label="全部合约">
                <el-option v-for="c in otherContracts" :key="c.symbol" :label="c.label" :value="c.symbol" />
              </el-option-group>
            </template>
            <template v-else>
              <el-option v-for="c in contracts" :key="c.symbol" :label="c.label" :value="c.symbol" />
            </template>
          </el-select>
          <el-radio-group v-model="params.days" :disabled="loading">
            <el-radio-button v-for="o in dayOptions" :key="o.value" :value="o.value">{{ o.label }}</el-radio-button>
          </el-radio-group>
          <el-button v-if="optionsSchema.length" :disabled="loading" :title="optionsSummary" @click="openOptionsDialog">参数设置</el-button>
          <el-button type="primary" :loading="loading" :disabled="!params.symbol" @click="load">{{ result ? '重新回测' : '开始回测' }}</el-button>
        </div>
      </div>

      <!-- 策略参数设置：由后端 optionsSchema 声明（如龙虎榜·做空散户的开仓所需总分）。
           弹窗里改的是草稿，点「保存」才生效；保存后不会自动回测，需点「重新回测」 -->
      <el-dialog
        v-model="optionsVisible"
        title="参数设置"
        width="420px"
        align-center
        append-to-body
        class="backtest-options-dialog"
      >
        <div v-for="opt in optionsSchema" :key="opt.key" class="options-item">
          <div class="options-label">{{ opt.label }}</div>
          <el-radio-group v-model="optionsDraft[opt.key]" class="options-choices">
            <el-radio v-for="c in opt.choices" :key="String(c.value)" :value="c.value">{{ c.label }}</el-radio>
          </el-radio-group>
          <div v-if="opt.help" class="options-help">{{ opt.help }}</div>
        </div>
        <template #footer>
          <el-button @click="resetOptionsDraft">恢复默认</el-button>
          <el-button @click="optionsVisible = false">取消</el-button>
          <el-button type="primary" @click="confirmOptions">保存</el-button>
        </template>
      </el-dialog>

      <!-- 数据范围说明：本地行情库里的 tick 只覆盖有限的交易日，数据不够所选天数时必须明说。
           宽度按内容自适应；可以手动关闭，下一次加载时重新出现 -->
      <el-alert
        v-if="coverageNotice && !noticeClosed"
        class="overview-alert"
        type="info"
        :title="coverageNotice"
        show-icon
        @close="noticeClosed = true"
      />

      <!-- 还没回测：只展示策略信息，点「开始回测」才生成报告 -->
      <div v-if="!result && !loading" class="detail-body">
        <p v-if="strategyInfo" class="detail-desc">{{ strategyInfo.description }}</p>
        <div class="detail-start">
          <div class="detail-start-text">
            {{ params.symbol ? '尚未回测。选择合约和时间范围后，点击「开始回测」生成报告。' : contractsLoaded && !contracts.length ? '本地历史行情库为空，请先到「数据库管理 → 历史行情」导入 tick 数据。' : '请先选择合约。' }}
          </div>
          <el-button type="primary" size="large" :disabled="!params.symbol" @click="load">开始回测</el-button>
        </div>
      </div>

      <div v-if="result" class="detail-body">
        <p class="detail-desc">{{ result.strategy.description }}</p>

        <!-- 核心指标 -->
        <div class="stat-grid">
          <div v-for="item in statItems" :key="item.label" class="stat-item">
            <div class="stat-label">{{ item.label }}</div>
            <div class="stat-value" :class="item.cls">{{ item.value }}</div>
            <div v-if="item.sub" class="stat-sub">{{ item.sub }}</div>
          </div>
        </div>

        <!-- K 线 + 买卖点 -->
        <section class="detail-card">
          <div class="detail-card-head">
            <h3>K线与买卖点</h3>
            <div class="legend">
              <span class="legend-item"><i class="lg-tri up"></i>多头开仓</span>
              <span class="legend-item"><i class="lg-tri down"></i>空头开仓</span>
              <span class="legend-item"><i class="lg-dot"></i>平仓</span>
              <span class="legend-item"><i class="lg-line up"></i>盈利</span>
              <span class="legend-item"><i class="lg-line down"></i>亏损</span>
            </div>
            <!-- 只切换图上显示的 K 线周期，回测结果不变；买卖点按时间重新落到新周期的 K 线上 -->
            <el-select
              v-model="viewPeriod"
              class="kline-period-select"
              size="small"
              :loading="klineLoading"
              :disabled="loading || klineLoading"
              @change="changeViewPeriod"
            >
              <el-option
                v-for="o in PERIOD_OPTIONS"
                :key="o.value"
                :value="o.value"
                :label="o.value === strategyPeriod ? `${o.label}（回测周期）` : o.label"
              />
            </el-select>
          </div>
          <el-alert
            v-if="klineNotice"
            class="kline-notice"
            type="warning"
            :title="klineNotice"
            show-icon
            :closable="false"
          />
          <div ref="klineRef" class="detail-kline"></div>
        </section>

        <!-- 每日总分（仅带打分的策略，如龙虎榜·做空散户）：横轴日期，纵轴三家总分之和，悬浮看各家得分 -->
        <section v-if="scoreSeries" class="detail-card">
          <div class="detail-card-head">
            <h3>{{ scoreSeries.title }}</h3>
            <span class="detail-card-sub">{{ scoreSeries.seats.join(' + ') }} 三家得分之和，鼠标悬浮查看当天各家得分</span>
          </div>
          <div v-if="!scoreSeries.points.length" class="detail-card-sub">该时间范围内没有龙虎榜数据</div>
          <div v-show="scoreSeries.points.length" ref="scoreRef" class="detail-score"></div>
        </section>

        <!-- 盈利曲线 -->
        <section class="detail-card">
          <div class="detail-card-head">
            <h3>盈利曲线</h3>
            <span class="detail-card-sub">累计盈亏（元），起始资金 {{ result.initialCapital }}</span>
          </div>
          <div ref="equityRef" class="detail-equity"></div>
        </section>

        <!-- 成交明细 -->
        <section class="detail-card">
          <div class="detail-card-head">
            <h3>成交明细</h3>
            <span class="detail-card-sub">共 {{ result.trades.length }} 笔，点击一行可在 K 线上定位</span>
          </div>
          <el-table
            :data="pagedTrades"
            class="trade-table"
            size="small"
            highlight-current-row
            empty-text="该时间范围内没有产生交易"
            @row-click="focusTrade"
          >
            <!-- 序号只是表格里从上往下的行号（跨页连续），不是真实下单顺序 -->
            <el-table-column label="序号" width="64">
              <template #default="{ $index }">{{ (page - 1) * PAGE_SIZE + $index + 1 }}</template>
            </el-table-column>
            <el-table-column label="方向" width="64">
              <template #default="{ row }">
                <span :class="row.side === 'long' ? 'positive' : 'negative'">{{ sideText(row.side) }}</span>
              </template>
            </el-table-column>
            <el-table-column prop="entryTime" label="开仓时间" min-width="150" />
            <el-table-column label="开仓价" width="90" align="right">
              <template #default="{ row }">{{ row.entryPrice.toFixed(2) }}</template>
            </el-table-column>
            <el-table-column prop="exitTime" label="平仓时间" min-width="150" />
            <el-table-column label="平仓价" width="90" align="right">
              <template #default="{ row }">{{ row.exitPrice.toFixed(2) }}</template>
            </el-table-column>
            <el-table-column prop="lots" label="手数" width="60" align="right" />
            <el-table-column label="止盈 / 止损价" min-width="130" align="right">
              <template #default="{ row }">{{ row.takeProfit == null ? '无' : row.takeProfit.toFixed(2) }} / {{ row.stopLoss == null ? '无' : row.stopLoss.toFixed(2) }}</template>
            </el-table-column>
            <el-table-column v-if="result.trades.some((t) => t.signal)" prop="signal" label="信号" min-width="120" />
            <el-table-column prop="reason" label="平仓原因" width="90" />
            <el-table-column label="持仓K线" width="80" align="right">
              <template #default="{ row }">{{ row.holdBars }}</template>
            </el-table-column>
            <el-table-column label="盈亏(元)" width="100" align="right">
              <template #default="{ row }">
                <span :class="pnlClass(row.profit)">{{ fmtMoney(row.profit) }}</span>
              </template>
            </el-table-column>
            <el-table-column label="账户权益" width="100" align="right">
              <template #default="{ row }">{{ row.capital.toFixed(2) }}</template>
            </el-table-column>
          </el-table>
          <div class="trade-pagination">
            <!-- 小号分页；「共 N 条」用 slot 自己渲染，避免为了改一句文案去引入全局中文语言包而影响其它页面 -->
            <el-pagination
              v-model:current-page="page"
              size="small"
              :page-size="PAGE_SIZE"
              :total="result.trades.length"
              layout="slot, prev, pager, next"
              background
            >
              <span class="trade-pagination-total">共 {{ result.trades.length }} 条</span>
            </el-pagination>
          </div>
        </section>
      </div>
    </div>

    <div v-if="loading" class="loading-overlay">
      <div class="loading-spinner"></div>
      <div class="loading-text">正在回测...</div>
    </div>
  </div>
</template>

<script setup>
import { ref, reactive, computed, nextTick, onMounted, onUnmounted } from 'vue'
import { useRoute } from 'vue-router'
import { notify } from '@/utils/notify'
import * as echarts from 'echarts'
import {
  runBacktest,
  getBacktestKline,
  getBacktestStrategies,
  getBacktestContracts,
  recordBacktestSymbol,
  getBacktestStrategyConfig,
  saveBacktestStrategyConfig
} from '@/api'
import { chartColors, onThemeChange } from '@/utils/chartTheme'
import { fmtMoney, fmtRatio, pnlClass, sideText } from './format'
import { buildDayOptions, clampDays } from './range'
import { mapTrades } from './klineMap'

// K 线图可切换的显示周期（分钟），与后端 BACKTEST_PERIODS 一致
const PERIOD_OPTIONS = [
  { value: '1', label: '1分钟' },
  { value: '5', label: '5分钟' },
  { value: '15', label: '15分钟' },
  { value: '30', label: '30分钟' },
  { value: '60', label: '60分钟' },
  { value: '1440', label: '日K' }
]
const periodLabel = (p) => (String(p) === '1440' ? '日' : `${p}分钟`)

// 成交明细每页条数
const PAGE_SIZE = 10
// 红涨绿跌（和复盘页的 K 线一致）
const UP = '#dc2626'
const DOWN = '#16a34a'

const route = useRoute()
const loading = ref(false)
const result = ref(null)
const strategyInfo = ref(null) // 策略元数据：进页面就有，不依赖回测结果
// 回测对象是「数据库管理」里已导入的具体合约（如 fu2611），在本页下拉框选择。
// URL 的 symbol / days 可选（旧链接兼容），没有时用后端给的默认合约
const params = reactive({
  symbol: String(route.query.symbol || ''),
  days: Number(route.query.days) || 30,
  lots: Number(route.query.lots) || 5
})
const backTo = { path: '/backtest' }

// ---------- 策略参数设置 ----------
// 可调参数由后端策略声明（strategyInfo.optionsSchema）；没有声明的策略不显示「参数设置」按钮。
// options = 已生效的取值（回测时带上）；optionsDraft = 弹窗里正在改的草稿，点「确定」才写回 options
const optionsSchema = computed(() => strategyInfo.value?.optionsSchema || [])
const options = reactive({})
const optionsDraft = reactive({})
const optionsVisible = ref(false)
// 当前生效的参数摘要（显示在工具条副标题）：取选中项的 label
const optionsSummary = computed(() =>
  optionsSchema.value
    .map((o) => o.choices.find((c) => c.value === options[o.key])?.label)
    .filter(Boolean)
    .join('、')
)
const defaultOptions = () => Object.fromEntries(optionsSchema.value.map((o) => [o.key, o.default]))

// 只给还没有取值的参数补默认值；已选的值不能被默认值覆盖
// （不要写成 Object.assign(options, defaultOptions(), options)：目标和来源是同一个对象，默认值会先把已选的值冲掉）
function initOptions() {
  for (const [k, v] of Object.entries(defaultOptions())) {
    if (options[k] === undefined) options[k] = v
  }
}

function openOptionsDialog() {
  initOptions()
  Object.assign(optionsDraft, options)
  optionsVisible.value = true
}

function resetOptionsDraft() {
  Object.assign(optionsDraft, defaultOptions())
}

async function confirmOptions() {
  const changed = optionsSchema.value.some((o) => options[o.key] !== optionsDraft[o.key])
  Object.assign(options, optionsDraft)
  optionsVisible.value = false
  // 已有报告时，参数变了说明报告已过期，提示用户重新回测
  if (changed && result.value) notify.info('参数已修改，点击「重新回测」生效')
  if (changed) await persistOptions()
}

// 把当前生效的参数设置入库（按策略 id 保存，下次打开自动带出）。失败只提示，不影响本次回测
async function persistOptions() {
  try {
    const res = await saveBacktestStrategyConfig(String(route.params.strategyId), { ...options })
    if (!res?.success) throw new Error(res?.message || '保存失败')
  } catch (e) {
    notify.warning(`参数设置未能保存：${e?.response?.data?.message || e?.message || '保存失败'}`)
  }
}

// 读取该策略已入库的参数设置，作为 options 的初始值；读不到（没保存过 / 失败）就用声明的默认值
async function loadSavedOptions() {
  try {
    const res = await getBacktestStrategyConfig(String(route.params.strategyId))
    if (res?.success && res.saved) {
      for (const o of optionsSchema.value) {
        if (res.options[o.key] !== undefined) options[o.key] = res.options[o.key]
      }
    }
  } catch (e) {
    console.warn('读取已保存的参数设置失败', e)
  }
}

const contracts = ref([])
const contractsLoaded = ref(false)
// 最近手动选过的合约代码（最新在前，最多 5 个，入库保存）；下拉框顶部据此展示「最近使用」
const recentSymbols = ref([])
const recentContracts = computed(() =>
  recentSymbols.value.map((s) => contracts.value.find((c) => c.symbol === s)).filter(Boolean)
)
// 「全部合约」分组：去掉已在「最近使用」里的，避免同一合约出现两次
const otherContracts = computed(() => {
  const recent = new Set(recentContracts.value.map((c) => c.symbol))
  return contracts.value.filter((c) => !recent.has(c.symbol))
})

// 时间范围选项按该策略周期实际可得的数据天数收敛（0 = 还没请求过）
const availableDays = ref(0)
const requestedDays = ref(0) // 最近一次请求时用户选的天数（收敛到「全部」之前）
const dayOptions = computed(() => buildDayOptions(availableDays.value))
const noticeClosed = ref(false) // 数据范围提示被手动关闭；每次重新加载数据时复位
const coverageNotice = computed(() => {
  const c = result.value?.coverage
  if (!c || !c.truncated) return ''
  return `所选 ${requestedDays.value} 天超出了可获取的数据范围，已使用全部可得数据（${c.dataFrom.slice(0, 10)} ~ ${c.dataTo.slice(0, 10)}，共 ${c.availableDays} 天，${result.value.strategy.period} 分钟线）。需要更长区间请到「数据库管理」导入更多交易日的 tick 数据。`
})

// 成交明细按时间倒序（最新的在最上面），再分页取当前页的 10 条。
// 序号 # 仍是回测里的第几笔（按时间正序编号），倒序只影响显示顺序。
// 回测结果本身按平仓时间升序产生，这里复制后反转，不改动原数组（K 线标记、盈利曲线都依赖原顺序）。
const page = ref(1)
const sortedTrades = computed(() => [...(result.value?.trades || [])].reverse())
const pagedTrades = computed(() => sortedTrades.value.slice((page.value - 1) * PAGE_SIZE, page.value * PAGE_SIZE))

const klineRef = ref(null)
const equityRef = ref(null)
const scoreRef = ref(null)
let klineChart = null
let equityChart = null
let scoreChart = null
const scoreSeries = computed(() => result.value?.scoreSeries || null)

// ---------- K 线显示周期 ----------
// 回测始终按策略自己的周期跑；这里只决定图上画哪个周期的 K 线。
// 显示周期 = 策略周期时直接用回测返回的 K 线；否则单独请求对应周期的 K 线，买卖点按时间映射过去。
const strategyPeriod = computed(() => String(result.value?.period || result.value?.strategy?.period || ''))
const viewPeriod = ref('')
const klineLoading = ref(false)
const viewBars = ref([]) // 当前图上显示的 K 线（升序）
const klineNotice = ref('')
let klineSeq = 0

// 图上用的成交点：显示周期 = 回测周期时用原始下标，其余按时间映射；hiddenTrades = 落在显示范围之外画不出来的笔数
const viewTrades = computed(() => {
  const all = result.value?.trades || []
  if (viewPeriod.value === strategyPeriod.value) return { trades: all, hidden: 0 }
  return mapTrades(all, viewBars.value)
})

// 显示周期（含图上 K 线）切换。只请求 K 线，不重跑回测
async function changeViewPeriod() {
  if (!result.value) return
  await loadViewBars()
  await nextTick()
  renderKline()
}

async function loadViewBars() {
  const my = ++klineSeq
  klineNotice.value = ''
  if (viewPeriod.value === strategyPeriod.value) {
    viewBars.value = result.value.kline
    return
  }
  klineLoading.value = true
  try {
    // days 用「全部可得数据」：不同周期可得的天数差别很大，取全量后由买卖点映射决定哪些能显示
    const res = await getBacktestKline({ symbol: params.symbol, period: viewPeriod.value, days: 3650 })
    if (my !== klineSeq) return
    if (!res.success || !res.data?.length) throw new Error(res.message || '未获取到K线数据')
    viewBars.value = res.data
    const { hidden } = mapTrades(result.value.trades, res.data)
    if (hidden > 0) {
      klineNotice.value = `${periodLabel(viewPeriod.value)}线数据范围有限，有 ${hidden} 笔交易发生在这段 K 线之外，图上没有显示（成交明细里仍有）。`
    }
  } catch (e) {
    if (my !== klineSeq) return
    // 取不到就退回回测周期，保证图和买卖点始终一致
    viewPeriod.value = strategyPeriod.value
    viewBars.value = result.value.kline
    klineNotice.value = `${e?.response?.data?.message || e?.message || '加载失败'}，已切回回测周期`
  } finally {
    if (my === klineSeq) klineLoading.value = false
  }
}

// ---------- 数据 ----------
let seq = 0

async function load() {
  const my = ++seq
  loading.value = true
  noticeClosed.value = false
  try {
    initOptions()
    const res = await runBacktest({ strategy: String(route.params.strategyId), ...params, options: { ...options } })
    if (my !== seq) return
    if (!res.success) {
      notify.error(res.message || '回测失败')
      result.value = null
    } else {
      result.value = res
      page.value = 1
      // 重新回测后 K 线范围可能变了：显示周期回到回测周期，用刚返回的 K 线
      klineSeq++
      klineLoading.value = false
      viewPeriod.value = String(res.period || res.strategy?.period || '')
      viewBars.value = res.kline
      klineNotice.value = ''
      availableDays.value = res.coverage?.availableDays || 0
      // 所选天数超出可得数据时，选中项落到「全部」（结果本来就是全部数据，不必重新请求）
      requestedDays.value = params.days
      params.days = clampDays(params.days, availableDays.value)
    }
  } catch (e) {
    if (my !== seq) return
    notify.error(e?.response?.data?.message || e?.message || '加载失败，请检查后端是否启动')
    result.value = null
  } finally {
    if (my === seq) loading.value = false
  }
  if (my === seq) {
    await nextTick()
    renderAll()
  }
}

// ---------- 统计面板 ----------
const statItems = computed(() => {
  const s = result.value?.stats
  if (!s) return []
  const has = s.tradeCount > 0
  return [
    { label: '胜率', value: has ? `${s.winRate.toFixed(2)}%` : '--', sub: `${s.winCount} 胜 / ${s.lossCount} 负`, cls: !has ? 'neutral' : s.winRate >= 50 ? 'positive' : 'negative' },
    { label: '盈亏比', value: fmtRatio(s), sub: `均盈 ${s.avgWin.toFixed(0)} / 均亏 ${s.avgLoss.toFixed(0)}`, cls: s.plRatio === null ? 'neutral' : s.plRatio >= 1 ? 'positive' : 'negative' },
    { label: '总盈亏(元)', value: fmtMoney(s.totalProfit), sub: `收益率 ${s.returnPct.toFixed(2)}%`, cls: pnlClass(s.totalProfit) },
    { label: '交易笔数', value: String(s.tradeCount), sub: `多 ${s.longCount} / 空 ${s.shortCount}`, cls: 'neutral' },
    { label: '最大回撤', value: `${s.maxDrawdown.toFixed(0)}`, sub: `${s.maxDrawdownPct.toFixed(2)}%`, cls: s.maxDrawdown > 0 ? 'negative' : 'neutral' },
    { label: '盈利因子', value: s.profitFactor === null ? (s.winCount > 0 ? '∞' : '--') : s.profitFactor.toFixed(2), sub: '总盈利 / 总亏损', cls: 'neutral' },
    { label: '单笔最大盈 / 亏', value: `${fmtMoney(s.maxWin)}`, sub: `亏 ${s.maxLoss.toFixed(2)}`, cls: pnlClass(s.maxWin) },
    { label: '最大连胜 / 连亏', value: `${s.maxWinStreak} / ${s.maxLossStreak}`, sub: `平均持仓 ${s.avgHoldBars} 根K线`, cls: 'neutral' },
    { label: '多头胜率', value: s.longCount ? `${s.longWinRate.toFixed(1)}%` : '--', sub: `盈亏 ${fmtMoney(s.longProfit)}`, cls: 'neutral' },
    { label: '空头胜率', value: s.shortCount ? `${s.shortWinRate.toFixed(1)}%` : '--', sub: `盈亏 ${fmtMoney(s.shortProfit)}`, cls: 'neutral' }
  ]
})

// ---------- 图表 ----------
// 容器在 v-if 里：失败后再成功时 DOM 是新建的，旧图表实例还绑在已销毁的节点上，需要重建
function ensureCharts() {
  if (klineChart && klineChart.getDom() !== klineRef.value) {
    klineChart.dispose()
    klineChart = null
  }
  if (equityChart && equityChart.getDom() !== equityRef.value) {
    equityChart.dispose()
    equityChart = null
  }
  if (scoreChart && scoreChart.getDom() !== scoreRef.value) {
    scoreChart.dispose()
    scoreChart = null
  }
  const created = (klineRef.value && !klineChart) || (equityRef.value && !equityChart) || (scoreRef.value && !scoreChart)
  if (klineRef.value && !klineChart) klineChart = echarts.init(klineRef.value)
  if (equityRef.value && !equityChart) equityChart = echarts.init(equityRef.value)
  if (scoreRef.value && !scoreChart) scoreChart = echarts.init(scoreRef.value)
  if (created) observeCharts()   // 图表容器（重新）创建后，让它们的尺寸变化也能触发 resize
}

function renderAll() {
  if (!result.value) return
  ensureCharts()
  renderKline()
  renderEquity()
  renderScore()
}

// 每日总分：柱状图，总分 > 0 红（偏多）、< 0 绿（偏空）、= 0 灰；悬浮显示当天各家得分。
// 用日期做类目轴（只有有龙虎榜数据的交易日，休市日不占位）
function renderScore() {
  const s = scoreSeries.value
  if (!scoreChart || !s || !s.points.length) return
  const c = chartColors()
  const pts = s.points
  const scoreColor = (v) => (v > 0 ? UP : v < 0 ? DOWN : c.muted)
  scoreChart.setOption(
    {
      animation: false,
      backgroundColor: c.bg,
      tooltip: {
        trigger: 'axis',
        axisPointer: { type: 'shadow' },
        backgroundColor: c.tooltipBg,
        borderColor: c.accent,
        textStyle: { color: c.tooltipText },
        formatter: (ps) => {
          const p = pts[ps[0].dataIndex]
          const rows = s.seats
            .map((n) => `<div>${n}：<b style="color:${scoreColor(p.parts[n])}">${p.parts[n] > 0 ? '+' : ''}${p.parts[n]}</b></div>`)
            .join('')
          return `<div style="font-weight:bold;margin-bottom:4px">${p.date}</div>${rows}
            <div style="margin-top:4px">总分：<b style="color:${scoreColor(p.total)}">${p.total > 0 ? '+' : ''}${p.total}</b></div>`
        }
      },
      grid: { left: 70, right: 40, top: 20, bottom: 40 },
      xAxis: {
        type: 'category',
        data: pts.map((p) => p.date),
        axisLine: { lineStyle: { color: c.axisLine } },
        axisTick: { show: false },
        axisLabel: { color: c.axisLabel, hideOverlap: true }
      },
      yAxis: {
        type: 'value',
        name: '总分',
        nameTextStyle: { color: c.axisLabel },
        min: -3,
        max: 3,
        interval: 1,
        axisLine: { lineStyle: { color: c.axisLine } },
        axisLabel: { color: c.axisLabel },
        splitLine: { lineStyle: { color: c.splitLine } }
      },
      dataZoom: [{ type: 'inside' }],
      series: [
        {
          type: 'bar',
          data: pts.map((p) => ({ value: p.total, itemStyle: { color: scoreColor(p.total) } })),
          // 总分为 0 的日子柱子高度为 0 看不见，用细线标出
          markLine: {
            silent: true,
            symbol: 'none',
            label: { show: false },
            lineStyle: { color: c.muted, type: 'dashed' },
            data: [{ yAxis: 0 }]
          }
        }
      ]
    },
    true
  )
}

// 开仓三角：尖朝上 = 多头，尖朝下 = 空头；平仓圆点。颜色都按这笔交易的方向（多红空绿），
// 连线颜色按这笔交易的盈亏（盈利红、亏损绿）。
function renderKline() {
  if (!klineChart || !result.value) return
  const c = chartColors()
  const bars = viewBars.value
  const trades = viewTrades.value.trades
  const sideColor = (side) => (side === 'long' ? UP : DOWN)

  const entryPoints = trades.map((t) => ({
    name: `${sideText(t.side)}开`,
    value: [t.entryIndex, t.entryPrice],
    symbol: 'triangle',
    symbolRotate: t.side === 'long' ? 0 : 180,
    symbolSize: 14,
    itemStyle: { color: sideColor(t.side) },
    trade: t,
    kind: 'entry'
  }))
  const exitPoints = trades.map((t) => ({
    name: '平',
    value: [t.exitIndex, t.exitPrice],
    symbol: 'circle',
    symbolSize: 9,
    itemStyle: { color: sideColor(t.side), borderColor: c.markerBorder, borderWidth: 1 },
    trade: t,
    kind: 'exit'
  }))
  const links = trades.map((t) => [
    {
      coord: [t.entryIndex, t.entryPrice],
      lineStyle: { color: t.profit > 0 ? UP : t.profit < 0 ? DOWN : c.text, width: 1.5, type: 'dashed' }
    },
    { coord: [t.exitIndex, t.exitPrice] }
  ])

  const axisLabelFmt = (idx) => {
    const t = bars[idx]?.time
    if (!t) return ''
    // 日K一根一天，只显示日期；分钟线显示 日期 + 时间
    if (viewPeriod.value === '1440') return t.slice(0, 10)
    return `${t.slice(5, 10)}\n${t.slice(11, 16)}`
  }

  klineChart.setOption(
    {
      animation: false,
      backgroundColor: c.bg,
      tooltip: {
        trigger: 'axis',
        axisPointer: { type: 'cross' },
        backgroundColor: c.tooltipBg,
        borderColor: c.accent,
        textStyle: { color: c.tooltipText },
        formatter: (ps) => {
          const k = ps.find((p) => p.seriesType === 'candlestick')
          if (!k) return ''
          const b = bars[k.dataIndex]
          const here = trades.filter((t) => t.entryIndex === k.dataIndex || t.exitIndex === k.dataIndex)
          let html = `<div style="font-weight:bold;margin-bottom:4px">${viewPeriod.value === '1440' ? b.time.slice(0, 10) : b.time}</div>
            <div>开 ${b.open.toFixed(2)} · 高 ${b.high.toFixed(2)} · 低 ${b.low.toFixed(2)} · 收 ${b.close.toFixed(2)}</div>
            <div>成交量 ${b.volume}</div>`
          for (const t of here) {
            const open = t.entryIndex === k.dataIndex
            html += `<div style="margin-top:4px">${sideText(t.side)}单 ${open ? '开仓 @ ' + t.entryPrice.toFixed(2) : `平仓(${t.reason}) @ ${t.exitPrice.toFixed(2)}，盈亏 ${fmtMoney(t.profit)}`}</div>`
          }
          return html
        }
      },
      axisPointer: { link: [{ xAxisIndex: 'all' }] },
      grid: { left: 70, right: 40, top: 20, bottom: 70 },
      xAxis: {
        type: 'category',
        data: bars.map((_, i) => i),
        axisLine: { lineStyle: { color: c.axisLine } },
        axisTick: { show: false },
        axisLabel: { color: c.axisLabel, formatter: axisLabelFmt, hideOverlap: true },
        // 十字光标 X 轴标签：category 数据是索引，这里换成对应 K 线的时间
        axisPointer: {
          label: {
            formatter: (p) => {
              const t = bars[Math.round(Number(p.value))]?.time || ''
              return viewPeriod.value === '1440' ? t.slice(0, 10) : t
            }
          }
        }
      },
      yAxis: {
        type: 'value',
        scale: true,
        axisLine: { lineStyle: { color: c.axisLine } },
        axisLabel: { color: c.axisLabel },
        splitLine: { lineStyle: { color: c.splitLine } }
      },
      dataZoom: [
        { type: 'inside', start: 0, end: 100 },
        {
          type: 'slider',
          bottom: 10,
          height: 20,
          borderColor: c.sliderBorder,
          backgroundColor: c.panel,
          dataBackground: { lineStyle: { color: c.accent }, areaStyle: { color: `rgba(${c.accentRgb}, 0.2)` } }
        }
      ],
      series: [
        {
          name: 'K线',
          type: 'candlestick',
          // ECharts 顺序：[开, 收, 低, 高]
          data: bars.map((b) => [b.open, b.close, b.low, b.high]),
          itemStyle: { color: UP, color0: DOWN, borderColor: UP, borderColor0: DOWN },
          markLine: { silent: true, symbol: 'none', label: { show: false }, data: links }
        },
        {
          name: '开仓',
          type: 'scatter',
          data: entryPoints,
          z: 10,
          tooltip: { show: false }
        },
        {
          name: '平仓',
          type: 'scatter',
          data: exitPoints,
          z: 10,
          tooltip: { show: false }
        }
      ]
    },
    true
  )
}

function renderEquity() {
  if (!equityChart || !result.value) return
  const c = chartColors()
  const base = result.value.initialCapital
  const curve = result.value.equity
  // 曲线按「第几笔交易」画：每笔平仓后的累计盈亏，不用时间轴，避免休市时间拉出长直线
  const labels = curve.map((p) => (p.tradeNo === 0 ? '起点' : `第${p.tradeNo}笔 ${p.time.slice(5, 16)}`))
  const values = curve.map((p) => +(p.equity - base).toFixed(2))
  const last = values[values.length - 1] || 0
  const color = last > 0 ? UP : last < 0 ? DOWN : c.muted

  equityChart.setOption(
    {
      animation: false,
      backgroundColor: c.bg,
      tooltip: {
        trigger: 'axis',
        // 十字虚线：竖线对准当前这笔交易，横线跟着鼠标的纵向位置走；两条轴上的标签分别显示交易序号 / 金额
        axisPointer: {
          type: 'cross',
          lineStyle: { color: c.crossColor, type: 'dashed', width: 1 },
          crossStyle: { color: c.crossColor, type: 'dashed', width: 1 },
          label: { backgroundColor: c.crossLabelBg, color: c.axisPointerLabelText }
        },
        backgroundColor: c.tooltipBg,
        borderColor: c.accent,
        textStyle: { color: c.tooltipText },
        formatter: (ps) => `${ps[0].axisValue}<br/>累计盈亏 ${fmtMoney(ps[0].value)} 元<br/>账户权益 ${(base + ps[0].value).toFixed(2)}`
      },
      grid: { left: 70, right: 40, top: 20, bottom: 40 },
      xAxis: {
        type: 'category',
        data: labels,
        boundaryGap: false,
        axisLine: { lineStyle: { color: c.axisLine } },
        axisLabel: { color: c.axisLabel, hideOverlap: true },
        axisTick: { show: false }
      },
      yAxis: {
        type: 'value',
        scale: true,
        axisLine: { lineStyle: { color: c.axisLine } },
        axisLabel: { color: c.axisLabel },
        splitLine: { lineStyle: { color: c.splitLine } }
      },
      dataZoom: [{ type: 'inside' }],
      series: [
        {
          type: 'line',
          data: values,
          symbol: 'circle',
          symbolSize: 5,
          lineStyle: { width: 2, color },
          itemStyle: { color },
          areaStyle: { color, opacity: 0.12, origin: 0 },
          markLine: {
            silent: true,
            symbol: 'none',
            label: { show: false },
            lineStyle: { color: c.muted, type: 'dashed' },
            data: [{ yAxis: 0 }]
          }
        }
      ]
    },
    true
  )
}

// 点击成交明细：把 K 线窗口移到这笔交易附近，并弹出提示
function focusTrade(row) {
  if (!klineChart || !result.value) return
  // 表格里的 row 带的是回测周期的下标；图上显示别的周期时，用映射后的下标定位（同一笔交易按 no 对应）
  const shown = viewTrades.value.trades.find((t) => t.no === row.no)
  if (!shown) {
    notify.info('这笔交易在当前显示周期的 K 线范围之外')
    return
  }
  const total = viewBars.value.length
  const span = Math.max(shown.exitIndex - shown.entryIndex, 10)
  const from = Math.max(shown.entryIndex - span, 0)
  const to = Math.min(shown.exitIndex + span, total - 1)
  klineChart.dispatchAction({ type: 'dataZoom', startValue: from, endValue: to })
  klineChart.dispatchAction({ type: 'showTip', seriesIndex: 0, dataIndex: shown.entryIndex })
  klineRef.value?.scrollIntoView({ behavior: 'smooth', block: 'center' })
}

function handleResize() {
  klineChart?.resize()
  equityChart?.resize()
  scoreChart?.resize()
}

onThemeChange(() => renderAll())

// 弹性布局下图表容器的宽高随窗口变化（宽度跟随页面，高度按视口高度算）：
// 监听容器本身的尺寸变化，比只监听 window.resize 更可靠（例如滚动条出现 / 消失也会改变宽度）
let resizeObserver = null
function observeCharts() {
  if (typeof ResizeObserver === 'undefined') return
  resizeObserver?.disconnect()
  resizeObserver = new ResizeObserver(handleResize)
  if (klineRef.value) resizeObserver.observe(klineRef.value)
  if (equityRef.value) resizeObserver.observe(equityRef.value)
  if (scoreRef.value) resizeObserver.observe(scoreRef.value)
}

// 进页面只取策略元数据（名称 / 周期 / 说明），不回测；回测由用户点「开始回测」触发
async function loadStrategyInfo() {
  try {
    const res = await getBacktestStrategies()
    if (res.success) {
      strategyInfo.value = res.data.find((s) => s.id === String(route.params.strategyId)) || null
      if (!strategyInfo.value) notify.error(`未知策略：${route.params.strategyId}`)
      else {
        if (optionsSchema.value.length) await loadSavedOptions()
        initOptions()
      }
    }
  } catch (e) {
    notify.error(e?.response?.data?.message || e?.message || '加载策略信息失败')
  }
}

// 合约列表自带数据覆盖的自然日数 spanDays（不用回测就能拿到），据此把时间范围选项和选中值收敛好，
// 否则单选按钮组里选中值不在选项中就一个都不会高亮；回测后再按该策略周期实际可得的天数收敛一次（见 load）。
// 必须用自然日数 spanDays，不能用交易日数 dayCount：回测的「最近 N 天」是自然日，和回测返回的
// coverage.availableDays 同一口径，两处不一致会出现「全部(100天)」回测后又变成「全部(151天)」、选中项跳档
function syncAvailableDays() {
  availableDays.value = contracts.value.find((c) => c.symbol === params.symbol)?.spanDays || 0
  params.days = clampDays(params.days, availableDays.value)
}

// 读取本地行情库里已导入的合约和「最近使用」。
// 默认合约：URL 里带了且库里还有就用 URL 的；否则用后端给的 default = 最近使用的第一个（没有记录时是库里第一个）
async function initContracts() {
  try {
    const res = await getBacktestContracts()
    if (res.success) {
      contracts.value = res.data
      recentSymbols.value = res.recent || []
      if (!contracts.value.some((c) => c.symbol === params.symbol)) params.symbol = res.default || ''
    }
  } catch (e) {
    console.warn('获取本地合约列表失败', e)
  } finally {
    contractsLoaded.value = true
  }
  syncAvailableDays()
}

// 用户在下拉框里手动换了合约：旧报告属于上一个合约，清掉让用户重新回测；并记入「最近使用」（放到最前面）。
// 只有手动选择才记录——进页面自动载入的合约不记，否则每次进页面都会改变顺序。记录失败只打日志
async function onSymbolChange(symbol) {
  seq++ // 作废可能还在路上的请求
  result.value = null
  klineSeq++
  klineLoading.value = false
  klineNotice.value = ''
  syncAvailableDays()
  try {
    const res = await recordBacktestSymbol(symbol)
    if (res?.success) recentSymbols.value = res.recent || []
  } catch (e) {
    console.warn('记录最近使用的合约失败', e)
  }
}

onMounted(() => {
  window.addEventListener('resize', handleResize)
  loadStrategyInfo()
  initContracts()
})

onUnmounted(() => {
  seq++
  resizeObserver?.disconnect()
  window.removeEventListener('resize', handleResize)
  klineChart?.dispose()
  equityChart?.dispose()
  scoreChart?.dispose()
  klineChart = equityChart = scoreChart = null
})
</script>

<style scoped>
@import '@/styles/Backtest.css';
</style>

<!-- 参数设置弹窗通过 teleport 挂到 body，scoped 样式够不到，用非 scoped 并以 .backtest-options-dialog 限定范围 -->
<style>
.backtest-options-dialog .options-item + .options-item {
  margin-top: 16px;
}

.backtest-options-dialog .options-label {
  font-size: 14px;
  color: var(--text-primary);
  margin-bottom: 8px;
}

.backtest-options-dialog .options-choices {
  display: flex;
  flex-direction: column;
  align-items: flex-start;
}

.backtest-options-dialog .options-help {
  margin-top: 6px;
  font-size: 12px;
  line-height: 1.5;
  color: var(--text-muted2);
}
</style>
