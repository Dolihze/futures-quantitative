<template>
  <div class="backtest-container">
    <!-- 顶部导航栏 -->
    <nav class="navbar">
      <div class="nav-left">
        <router-link to="/" class="back-btn">
          <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round">
            <polyline points="15 18 9 12 15 6"/>
          </svg>
          返回首页
        </router-link>
      </div>
      <div class="nav-right">
        <UserMenu />
      </div>
    </nav>

    <div class="overview-page">
      <!-- 工具条：合约、时间范围。只决定点进详情页后的回测参数，首页本身不回测 -->
      <div class="overview-toolbar">
        <div class="toolbar-title">
          <h2>策略回测</h2>
          <span class="toolbar-sub">
            {{ symbolName }} · 近 {{ params.days }} 天 · 不含手续费与滑点 · 进入策略后点击「开始回测」生成报告
          </span>
        </div>
        <div class="toolbar-controls">
          <el-select
            v-model="params.symbol"
            class="toolbar-select"
            filterable
            placeholder="选择合约（来自数据库管理）"
            :disabled="!contracts.length"
            @change="onSymbolChange"
          >
            <!-- 有最近记录：「最近使用」（最多 3 个，最新在上）+「全部合约」；没有记录时直接平铺，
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
          <el-radio-group v-model="params.days" @change="syncQuery">
            <el-radio-button v-for="o in dayOptions" :key="o.value" :value="o.value">{{ o.label }}</el-radio-button>
          </el-radio-group>
        </div>
      </div>

      <!-- 本地行情库里还没有任何合约：引导去数据库管理导入 tick -->
      <el-alert
        v-if="contractsLoaded && !contracts.length"
        class="overview-alert"
        type="warning"
        title="本地历史行情库为空：回测使用「数据库管理 → 历史行情」里导入的 tick 数据，请先导入合约。"
        show-icon
        :closable="false"
      >
        <router-link to="/database?tab=market">去数据库管理导入 →</router-link>
      </el-alert>

      <!-- 策略表格：只展示策略信息，不做任何回测 -->
      <el-table
        v-loading="loading"
        :data="strategies"
        class="strategy-table"
        row-class-name="strategy-row"
        empty-text="暂无策略"
        @row-click="openDetail"
      >
        <el-table-column label="序号" width="64">
          <template #default="{ $index }">{{ $index + 1 }}</template>
        </el-table-column>
        <el-table-column prop="name" label="策略名称" min-width="180">
          <template #default="{ row }">
            <span class="strategy-name">{{ row.name }}</span>
          </template>
        </el-table-column>
        <el-table-column prop="category" label="类型" width="110" />
        <el-table-column label="K线周期" width="100">
          <template #default="{ row }">{{ row.period }}分钟线</template>
        </el-table-column>
        <el-table-column label="仓位" width="110">
          <template #default="{ row }">{{ row.managed ? '每次 1 手' : '每笔固定手数' }}</template>
        </el-table-column>
        <el-table-column
          prop="description"
          label="策略说明"
          min-width="360"
          :show-overflow-tooltip="{ popperClass: 'strategy-desc-popper', placement: 'top' }"
        />
        <el-table-column prop="created" label="创建时间" width="150" />
        <el-table-column label="操作" width="110" align="center" fixed="right">
          <template #default="{ row }">
            <el-button type="primary" link @click.stop="openDetail(row)">去回测 ›</el-button>
          </template>
        </el-table-column>
      </el-table>
    </div>
  </div>
</template>

<script setup>
import { ref, reactive, computed, onMounted } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { getBacktestStrategies, getBacktestContracts, recordBacktestSymbol } from '@/api'
import { notify } from '@/utils/notify'
import { buildDayOptions, clampDays } from './range'

const route = useRoute()
const router = useRouter()
const loading = ref(false)
const strategies = ref([])
// 回测对象是「数据库管理」里已导入的具体合约（如 fu2611），下拉框选择，默认库里的第一个合约
const contracts = ref([])
const contractsLoaded = ref(false)
// 最近手动选过的合约代码（最新在前，最多 3 个，入库保存）；下拉框顶部据此展示「最近使用」
const recentSymbols = ref([])
const recentContracts = computed(() =>
  recentSymbols.value.map((s) => contracts.value.find((c) => c.symbol === s)).filter(Boolean)
)
// 「全部合约」分组：去掉已在「最近使用」里的，避免同一合约出现两次
const otherContracts = computed(() => {
  const recent = new Set(recentContracts.value.map((c) => c.symbol))
  return contracts.value.filter((c) => !recent.has(c.symbol))
})
const params = reactive({
  symbol: String(route.query.symbol || ''),
  days: Number(route.query.days) || 30,
  lots: 5
})
const symbolName = computed(() => contracts.value.find((c) => c.symbol === params.symbol)?.label || params.symbol || '未选择合约')
// 时间范围可选项按所选合约的数据覆盖天数收敛（合约列表里就带有 dayCount，不用回测就能知道）
const availableDays = computed(() => contracts.value.find((c) => c.symbol === params.symbol)?.dayCount || 0)
const dayOptions = computed(() => buildDayOptions(availableDays.value))

// 合约和时间范围同步到 URL：刷新页面、从详情页返回时保持选择
function syncQuery() {
  router.replace({ query: { symbol: params.symbol, days: params.days } })
}

// 读取本地行情库里已导入的合约和「最近使用」。
// 进页面默认合约：URL 里带了且库里还有就用 URL 的（从详情页返回要保持刚才的选择）；
// 否则用后端给的 default = 最近使用的第一个（没有记录时是库里第一个）
async function loadContracts() {
  try {
    const res = await getBacktestContracts()
    if (res.success) {
      contracts.value = res.data
      recentSymbols.value = res.recent || []
      if (!contracts.value.some((c) => c.symbol === params.symbol)) params.symbol = res.default || ''
      params.days = clampDays(params.days, availableDays.value)
      syncQuery()
    }
  } catch (e) {
    console.warn('获取本地合约列表失败', e)
  } finally {
    contractsLoaded.value = true
  }
}

// 用户在下拉框里手动选了合约：记入「最近使用」（放到最前面）。
// 只有手动选择才记录——进页面自动载入的合约不记，否则每次进页面都会改变顺序。
// 记录失败只打日志：它只是辅助体验
async function onSymbolChange(symbol) {
  params.days = clampDays(params.days, availableDays.value)
  syncQuery()
  try {
    const res = await recordBacktestSymbol(symbol)
    if (res?.success) recentSymbols.value = res.recent || []
  } catch (e) {
    console.warn('记录最近使用的合约失败', e)
  }
}

// 只读取策略清单（元数据），不回测，瞬间返回
async function loadStrategies() {
  loading.value = true
  try {
    const res = await getBacktestStrategies()
    if (res.success) strategies.value = res.data
    else notify.error(res.message || '加载策略失败')
  } catch (e) {
    notify.error(e?.response?.data?.message || e?.message || '加载失败，请检查后端是否启动')
  } finally {
    loading.value = false
  }
}

// 进入详情页：只带参数，不回测；详情页里点「开始回测」才生成报告
function openDetail(s) {
  if (!params.symbol) {
    notify.error('请先选择合约（需要先在「数据库管理」导入 tick 数据）')
    return
  }
  router.push({
    path: `/backtest/${s.id}`,
    query: { symbol: params.symbol, days: params.days, lots: params.lots }
  })
}

onMounted(() => {
  loadStrategies()
  loadContracts()
})
</script>

<style scoped>
@import '@/styles/Backtest.css';
</style>

<!-- 策略说明的溢出提示气泡挂在 body 下，scoped 命不中，单独以非 scoped 方式引入 -->
<style>
@import '@/styles/BacktestPopper.css';
</style>
