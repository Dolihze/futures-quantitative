<template>
  <div class="backtest-container is-fill">
    <!-- 顶部导航栏 -->
    <nav class="navbar">
      <div class="nav-left">
        <router-link to="/" class="back-btn">
          <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round">
            <polyline points="15 18 9 12 15 6"/>
          </svg>
          返回首页
        </router-link>
        <h1 class="nav-page-title">策略回测</h1>
      </div>
      <div class="nav-right">
        <UserMenu />
      </div>
    </nav>

    <div class="overview-page">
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
      <div class="strategy-card">
      <el-table
        v-loading="loading"
        :data="pagedStrategies"
        height="100%"
        class="strategy-table"
        row-class-name="strategy-row"
        empty-text="暂无策略"
        @row-click="openDetail"
      >
        <el-table-column label="序号" width="64">
          <template #default="{ $index }">{{ (page - 1) * pageSize + $index + 1 }}</template>
        </el-table-column>
        <el-table-column prop="name" label="策略名称" min-width="140">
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
          min-width="220"
          :show-overflow-tooltip="{ popperClass: 'strategy-desc-popper', placement: 'top' }"
        />
        <el-table-column prop="created" label="创建时间" width="150" />
        <el-table-column label="操作" width="110" align="center">
          <template #default="{ row }">
            <el-button type="primary" link @click.stop="openDetail(row)">去回测 ›</el-button>
          </template>
        </el-table-column>
      </el-table>
      </div>

      <div class="strategy-pager">
        <el-pagination
          v-model:current-page="page"
          v-model:page-size="pageSize"
          :page-sizes="PAGE_SIZES"
          :total="strategies.length"
          layout="total, prev, pager, next, sizes"
          background
          size="small"
        />
      </div>
    </div>
  </div>
</template>

<script setup>
import { ref, computed, watch, onMounted } from 'vue'
import { useRouter } from 'vue-router'
import { getBacktestStrategies, getBacktestContracts } from '@/api'
import { notify } from '@/utils/notify'

const router = useRouter()
const loading = ref(false)
const strategies = ref([])

// 分页：前端切片（策略清单是一次性返回的元数据）。每页 20 / 50 / 100 条，默认 20
const PAGE_SIZES = [20, 50, 100]
const page = ref(1)
const pageSize = ref(20)
const pagedStrategies = computed(() => {
  const start = (page.value - 1) * pageSize.value
  return strategies.value.slice(start, start + pageSize.value)
})
// 切换每页条数回到第一页；数据变少导致当前页越界时收回到最后一页
watch(pageSize, () => { page.value = 1 })
watch(strategies, (list) => {
  const maxPage = Math.max(1, Math.ceil(list.length / pageSize.value))
  if (page.value > maxPage) page.value = maxPage
})
// 只用来判断本地行情库是否为空（为空时引导去导入）；合约和时间范围在详情页选择
const contracts = ref([])
const contractsLoaded = ref(false)

async function loadContracts() {
  try {
    const res = await getBacktestContracts()
    if (res.success) contracts.value = res.data
  } catch (e) {
    console.warn('获取本地合约列表失败', e)
  } finally {
    contractsLoaded.value = true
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

// 进入详情页：不回测；合约和时间范围在详情页选，点「开始回测」才生成报告
function openDetail(s) {
  if (!contracts.value.length) {
    notify.error('本地历史行情库为空，请先在「数据库管理」导入 tick 数据')
    return
  }
  router.push({ path: `/backtest/${s.id}` })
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
