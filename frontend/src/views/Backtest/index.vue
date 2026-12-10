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
        @row-dblclick="openDetail"
      >
        <el-table-column label="序号" width="64">
          <template #default="{ $index }">{{ (page - 1) * pageSize + $index + 1 }}</template>
        </el-table-column>
        <el-table-column prop="name" label="策略名称" min-width="140">
          <template #default="{ row }">
            <span class="strategy-name">{{ row.name }}</span>
            <svg v-if="isFavorite(row.id)" class="strategy-star" viewBox="0 0 24 24" aria-label="已收藏">
              <title>已收藏</title>
              <defs>
                <linearGradient id="fav-star-grad" x1="0" y1="0" x2="1" y2="1">
                  <stop offset="0%" stop-color="#ffe08a" />
                  <stop offset="100%" stop-color="#f5a623" />
                </linearGradient>
              </defs>
              <path
                d="M12 2.8l2.9 5.9 6.5.95-4.7 4.6 1.1 6.45L12 17.6l-5.8 3.05 1.1-6.45-4.7-4.6 6.5-.95z"
                fill="url(#fav-star-grad)"
                stroke="#f5a623"
                stroke-width="1.2"
                stroke-linejoin="round"
              />
            </svg>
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
        <el-table-column label="操作" width="170" align="center">
          <template #default="{ row }">
            <el-button
              v-if="isFavorite(row.id)"
              type="warning"
              link
              @click.stop="toggleFavorite(row)"
              @dblclick.stop
            >取消收藏</el-button>
            <el-button v-else type="warning" link @click.stop="toggleFavorite(row)" @dblclick.stop>收藏</el-button>
            <el-button type="primary" link @click.stop="openDetail(row)" @dblclick.stop>回测</el-button>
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
import { ref, computed, watch, onMounted, onBeforeUnmount } from 'vue'
import { useRouter } from 'vue-router'
import { getBacktestStrategies, getBacktestContracts } from '@/api'
import { SETTING_BACKTEST_FAVORITES } from '@/api/settings'
import { createBackendSetting } from '@/utils/backendSetting'
import { notify } from '@/utils/notify'

const router = useRouter()
const loading = ref(false)
const strategies = ref([])

// ---- 收藏（置顶）：存后端数据库，localStorage 只作本地副本；最多 10 个，顺序 = 收藏先后 ----
const MAX_FAVORITES = 10   // 与后端 settings_routes.MAX_BACKTEST_FAVORITES 一致
const FAVORITES_KEY = 'backtest.favorites'

function normalizeFavorites(v) {
  if (!Array.isArray(v)) return []
  return [...new Set(v.filter((s) => typeof s === 'string' && s.trim()).map((s) => s.trim()))].slice(0, MAX_FAVORITES)
}
// undefined 表示本地没有（区别于「用户取消了全部收藏」的 []）
function readLocalFavorites() {
  try {
    const raw = localStorage.getItem(FAVORITES_KEY)
    return raw === null ? undefined : normalizeFavorites(JSON.parse(raw))
  } catch {
    return undefined
  }
}
const favorites = ref(readLocalFavorites() || [])
const favoritesSync = createBackendSetting({
  key: SETTING_BACKTEST_FAVORITES,
  readLocal: readLocalFavorites,
  writeLocal: (v) => {
    try { localStorage.setItem(FAVORITES_KEY, JSON.stringify(v)) } catch { /* 存储不可用：本次会话内仍有效 */ }
  },
  apply: (v) => { favorites.value = normalizeFavorites(v) },
  snapshot: () => [...favorites.value],
  onSaveError: () => notify.error('收藏保存失败，重启后可能恢复为之前的收藏')
})
watch(favorites, () => favoritesSync.save(), { deep: true })

const isFavorite = (id) => favorites.value.includes(id)

function toggleFavorite(s) {
  if (isFavorite(s.id)) {
    favorites.value = favorites.value.filter((id) => id !== s.id)
    return
  }
  if (favorites.value.length >= MAX_FAVORITES) {
    notify.error(`最多只能收藏 ${MAX_FAVORITES} 个策略，请先取消其他收藏`)
    return
  }
  favorites.value = [...favorites.value, s.id]
}

// 收藏的策略置顶（按收藏先后），其余保持接口返回的原顺序；只认当前仍存在的策略
const sortedStrategies = computed(() => {
  const order = new Map(favorites.value.map((id, i) => [id, i]))
  const pinned = strategies.value.filter((s) => order.has(s.id)).sort((a, b) => order.get(a.id) - order.get(b.id))
  return [...pinned, ...strategies.value.filter((s) => !order.has(s.id))]
})

// 分页：前端切片（策略清单是一次性返回的元数据）。每页 20 / 50 / 100 条，默认 20
const PAGE_SIZES = [20, 50, 100]
const page = ref(1)
const pageSize = ref(20)
const pagedStrategies = computed(() => {
  const start = (page.value - 1) * pageSize.value
  return sortedStrategies.value.slice(start, start + pageSize.value)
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
  favoritesSync.start()
})
onBeforeUnmount(() => favoritesSync.dispose())
</script>

<style scoped>
@import '@/styles/Backtest.css';
</style>

<!-- 策略说明的溢出提示气泡挂在 body 下，scoped 命不中，单独以非 scoped 方式引入 -->
<style>
@import '@/styles/BacktestPopper.css';
</style>
