<template>
  <div class="lhb-container">
    <!-- 筛选：日期 + 席位 / 合约搜索 -->
    <div class="lhb-filter">
      <span class="lhb-label">日期</span>
      <el-date-picker
        v-model="date"
        type="date"
        size="small"
        value-format="YYYY-MM-DD"
        format="YYYY-MM-DD"
        placeholder="选择交易日"
        :clearable="false"
        :disabled-date="disabledDate"
        class="lhb-date"
        @change="load"
      />
      <el-button size="small" :disabled="!prevDate" @click="shiftDate(prevDate)">◀ 前一交易日</el-button>
      <el-button size="small" :disabled="!nextDate" @click="shiftDate(nextDate)">后一交易日 ▶</el-button>

      <el-input
        v-model="seatKeyword"
        size="small"
        clearable
        placeholder="搜索席位 / 合约"
        class="lhb-search"
      />
      <span class="lhb-count">{{ date || '—' }} · 共 {{ filteredRows.length }} 条</span>
    </div>

    <!-- 品种 / 合约 / 席位：表头下拉多选，对全量数据过滤后再分页；
         五个数值列：自定义排序，作用于全量再分页 -->
    <div class="lhb-card">
    <el-table
      :data="pagedRows"
      v-loading="loading"
      class="lhb-table"
      height="100%"
      :row-class-name="rowClass"
      :empty-text="emptyText"
      @sort-change="onSortChange"
    >
      <!-- 品种 / 合约 / 席位：自定义筛选弹层（搜索框 + 多选），搜索为前端模糊匹配 -->
      <el-table-column prop="product" label="品种" width="150">
        <template #header>
          品种
          <LhbColumnFilter
            v-model="colFilters.product"
            :options="productFilters"
            :recent="recentProducts"
            label="品种"
            search-placeholder="搜索品种（支持模糊匹配）"
            @confirm="recordRecentProducts"
          />
        </template>
        <template #default="{ row }">{{ productName(row.product) }}（{{ row.product }}）</template>
      </el-table-column>
      <!-- 合约：只有在「品种」列选了具体品种后才出现筛选，选项为所选品种的合约 -->
      <el-table-column prop="contract" label="合约" min-width="90">
        <template #header>
          合约
          <LhbColumnFilter
            v-if="contractFilterEnabled"
            v-model="colFilters.contract"
            :options="contractFilters"
            label="合约"
            search-placeholder="搜索合约（支持模糊匹配）"
          />
        </template>
        <template #default="{ row }">
          <span v-if="row.contract" class="lhb-contract">{{ row.contract }}</span>
          <el-tag v-else size="small" type="info">品种级汇总</el-tag>
        </template>
      </el-table-column>
      <!-- 席位：自定义筛选弹层（搜索框 + 最近使用），Element 自带的列筛选没有这两样 -->
      <el-table-column prop="seat" label="席位" min-width="100" show-overflow-tooltip>
        <template #header>
          席位
          <LhbColumnFilter
            v-model="colFilters.seat"
            :options="seatFilters"
            :recent="recentSeats"
            label="席位"
            search-placeholder="搜索席位（支持模糊匹配）"
            @confirm="recordRecentSeats"
          />
        </template>
        <template #default="{ row }">
          {{ row.seat }}
          <el-tag v-if="row.is_total" size="small" type="warning" class="lhb-tag">汇总</el-tag>
        </template>
      </el-table-column>
      <el-table-column prop="long_position" label="多头持仓" width="110" align="right" sortable="custom">
        <template #default="{ row }">{{ num(row.long_position) }}</template>
      </el-table-column>
      <el-table-column prop="long_change" label="多头变动" width="110" align="right" sortable="custom">
        <template #default="{ row }"><span :class="signClass(row.long_change)">{{ num(row.long_change, true) }}</span></template>
      </el-table-column>
      <el-table-column prop="short_position" label="空头持仓" width="110" align="right" sortable="custom">
        <template #default="{ row }">{{ num(row.short_position) }}</template>
      </el-table-column>
      <el-table-column prop="short_change" label="空头变动" width="110" align="right" sortable="custom">
        <template #default="{ row }"><span :class="signClass(row.short_change)">{{ num(row.short_change, true) }}</span></template>
      </el-table-column>
      <el-table-column prop="net_position" label="净持仓" width="110" align="right" sortable="custom">
        <template #default="{ row }"><span :class="signClass(row.net_position)">{{ num(row.net_position) }}</span></template>
      </el-table-column>
      <el-table-column prop="net_change" label="净持仓变动" width="130" align="right" sortable="custom">
        <template #default="{ row }"><span :class="signClass(row.net_change)">{{ num(row.net_change, true) }}</span></template>
      </el-table-column>
    </el-table>
    </div>

    <div class="lhb-pager">
      <el-pagination
        v-model:current-page="page"
        v-model:page-size="pageSize"
        :page-sizes="PAGE_SIZES"
        :total="filteredRows.length"
        layout="total, prev, pager, next, sizes"
        background
        size="small"
      />
    </div>
  </div>
</template>

<script setup>
import { ref, computed, watch } from 'vue'
import { notify } from '@/utils/notify'
import { getLhbSeatRanking } from '@/api/lhb'
import { FUTURES_PRODUCTS } from '@/constants/futuresProducts'
import LhbColumnFilter from './LhbColumnFilter.vue'

// 龙虎榜：展示某个交易日的席位持仓排名。数据来自「数据库管理 -> 龙虎榜」导入的 CSV（lhb_seat.db），
// 这里只读。日期默认最新有数据的交易日；切换日期后向后端重新取数，品种 / 合约 / 席位筛选与搜索只在前端过滤当天结果。

const PAGE_SIZES = [20, 50, 100]
const NAMES = Object.fromEntries(FUTURES_PRODUCTS.map((p) => [p.value.toUpperCase(), p.label]))
const productName = (code) => NAMES[code] || code

const date = ref('')
const seatKeyword = ref('')
const rows = ref([])
const dates = ref([])        // 有数据的全部交易日，新到旧
const loading = ref(false)
const loaded = ref(false)

const dateSet = computed(() => new Set(dates.value))
const disabledDate = (d) => {
  if (!dates.value.length) return false
  const s = `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, '0')}-${String(d.getDate()).padStart(2, '0')}`
  return !dateSet.value.has(s)
}
// dates 是新到旧：前一交易日 = 下标 +1，后一交易日 = 下标 -1
const dateIndex = computed(() => dates.value.indexOf(date.value))
const prevDate = computed(() => (dateIndex.value >= 0 ? dates.value[dateIndex.value + 1] : ''))
const nextDate = computed(() => (dateIndex.value > 0 ? dates.value[dateIndex.value - 1] : ''))

// ---------- 表头下拉筛选：品种 / 合约 / 席位 ----------
// 选项取当天全量数据里出现过的值（不是当前页），选中后对全量数据过滤再分页。
const colFilters = ref({ product: [], contract: [], seat: [] })

// 品种级汇总行的合约是空串，选项里显示为「品种级汇总」
const uniqSorted = (vals) => [...new Set(vals)].sort((a, b) => String(a).localeCompare(String(b)))
const productFilters = computed(() =>
  uniqSorted(rows.value.map((r) => r.product)).map((p) => ({ text: `${productName(p)}（${p}）`, value: p })))
// 合约下拉：默认不出现，只有「品种」列选了具体品种才出现，且只列所选品种的合约
const contractFilterEnabled = computed(() => colFilters.value.product.length > 0)
const contractFilters = computed(() => {
  const ps = colFilters.value.product
  if (!ps.length) return []
  return uniqSorted(rows.value.filter((r) => ps.includes(r.product)).map((r) => r.contract))
    .map((c) => ({ text: c || '品种级汇总', value: c }))
})
const seatFilters = computed(() => uniqSorted(rows.value.map((r) => r.seat)).map((s) => ({ text: s, value: s })))

// 品种选择变了：合约筛选只对所选品种有意义，清掉不再属于所选品种的合约（品种清空则合约筛选整体清空）
watch(() => colFilters.value.product, (ps) => {
  if (!colFilters.value.contract.length) return
  if (!ps.length) {
    colFilters.value = { ...colFilters.value, contract: [] }
    return
  }
  const valid = new Set(rows.value.filter((r) => ps.includes(r.product)).map((r) => r.contract))
  const kept = colFilters.value.contract.filter((c) => valid.has(c))
  if (kept.length !== colFilters.value.contract.length) {
    colFilters.value = { ...colFilters.value, contract: kept }
  }
})

// 席位「最近使用」（最新在前，最多 5 个，存 localStorage）：每次在席位下拉里点「确定」时，
// 把本次勾选的席位按所选顺序整体提到最前，原有的顺延，去重后截断。写法同「数据库管理」里的品种下拉
const RECENT_SEATS_KEY = 'depth.lhb.recentSeats'
const RECENT_SEATS_MAX = 5
function loadRecentSeats() {
  try {
    const arr = JSON.parse(localStorage.getItem(RECENT_SEATS_KEY) || '[]')
    return Array.isArray(arr) ? arr.filter((s) => typeof s === 'string').slice(0, RECENT_SEATS_MAX) : []
  } catch {
    return []
  }
}
const recentSeats = ref(loadRecentSeats())
function recordRecentSeats(list) {
  if (!list.length) return
  recentSeats.value = [...list, ...recentSeats.value.filter((s) => !list.includes(s))].slice(0, RECENT_SEATS_MAX)
  try { localStorage.setItem(RECENT_SEATS_KEY, JSON.stringify(recentSeats.value)) } catch { /* 存储不可用：本次会话内仍有效 */ }
}

// 品种「最近使用」：规则同席位（最新在前，最多 5 个，存 localStorage，点「确定」时记录，值为品种代码）
const RECENT_PRODUCTS_KEY = 'depth.lhb.recentProducts'
const RECENT_PRODUCTS_MAX = 5
function loadRecentProducts() {
  try {
    const arr = JSON.parse(localStorage.getItem(RECENT_PRODUCTS_KEY) || '[]')
    return Array.isArray(arr) ? arr.filter((s) => typeof s === 'string').slice(0, RECENT_PRODUCTS_MAX) : []
  } catch {
    return []
  }
}
const recentProducts = ref(loadRecentProducts())
function recordRecentProducts(list) {
  if (!list.length) return
  recentProducts.value = [...list, ...recentProducts.value.filter((s) => !list.includes(s))].slice(0, RECENT_PRODUCTS_MAX)
  try { localStorage.setItem(RECENT_PRODUCTS_KEY, JSON.stringify(recentProducts.value)) } catch { /* 存储不可用：本次会话内仍有效 */ }
}

// ---------- 排序：多头 / 空头持仓与变动、净持仓、净持仓变动 ----------
// 作用于全量再分页；null（--，未上榜）不参与比较，升序降序都排在最后
const sortState = ref({ prop: '', order: '' })   // order: 'ascending' | 'descending' | ''
function onSortChange({ prop, order }) {
  sortState.value = { prop: order ? prop : '', order: order || '' }
}

const filteredRows = computed(() => {
  const k = seatKeyword.value.trim().toLowerCase()
  const { product: ps, contract: cs, seat: ss } = colFilters.value
  let list = rows.value.filter((r) =>
    (!ps.length || ps.includes(r.product)) &&
    (!cs.length || cs.includes(r.contract)) &&
    (!ss.length || ss.includes(r.seat)) &&
    (!k || r.seat.toLowerCase().includes(k) || r.contract.toLowerCase().includes(k)))
  const { prop, order } = sortState.value
  if (prop && order) {
    const dir = order === 'ascending' ? 1 : -1
    list = [...list].sort((a, b) => {
      const x = a[prop]
      const y = b[prop]
      if (x === null || x === undefined) return y === null || y === undefined ? 0 : 1
      if (y === null || y === undefined) return -1
      return (x - y) * dir
    })
  }
  return list
})

const page = ref(1)
const pageSize = ref(20)
const pagedRows = computed(() => {
  const start = (page.value - 1) * pageSize.value
  return filteredRows.value.slice(start, start + pageSize.value)
})
// 筛选 / 排序 / 每页条数 / 数据变化后回到第一页
watch([seatKeyword, pageSize, rows, colFilters, sortState], () => { page.value = 1 })

const emptyText = computed(() => {
  if (loading.value) return ''
  if (!dates.value.length && loaded.value) return '还没有龙虎榜数据，请先到「数据库管理 → 龙虎榜」导入 CSV'
  return '这一天没有符合条件的龙虎榜数据'
})

// 与行情页一致：红涨绿跌（--up 红 / --down 绿）
const signClass = (v) => (v > 0 ? 'lhb-up' : v < 0 ? 'lhb-down' : '')
const rowClass = ({ row }) => (row.is_total ? 'lhb-total-row' : '')
function num(v, signed = false) {
  if (v === null || v === undefined) return '--'   // null = 未上榜（该侧不在前 20 名），和 0 区分
  const s = Number(v).toLocaleString()
  return signed && v > 0 ? `+${s}` : s
}

function errorText(error) {
  const data = error?.response?.data
  if (data?.message) return data.message
  if (error?.request && !error?.response) return '无法连接后端服务，请确认应用已正常启动'
  const status = error?.response?.status
  if (status === 404 || status === 405) return `读取龙虎榜失败：后端不支持这个操作（HTTP ${status}），可能是后端版本过旧，请重启后端`
  return status ? `读取龙虎榜失败（HTTP ${status}）` : '读取龙虎榜失败'
}

let seq = 0
// useDefaultDate=true 时不传日期，由后端取最新交易日
async function load(useDefaultDate = false) {
  const mySeq = ++seq
  loading.value = true
  try {
    const res = await getLhbSeatRanking({ date: useDefaultDate === true ? '' : date.value })
    if (mySeq !== seq) return
    // 换日期时保留表头筛选（品种 / 合约 / 席位）和排序，不重置
    rows.value = res.rows || []
    dates.value = res.dates || []
    date.value = res.date || ''
    loaded.value = true
  } catch (error) {
    if (mySeq !== seq) return
    rows.value = []
    notify.error(errorText(error))
  } finally {
    if (mySeq === seq) loading.value = false
  }
}

function shiftDate(d) {
  if (!d) return
  date.value = d
  load()
}
defineExpose({ reload: () => load(true) })
load(true)
</script>

<style scoped>
.lhb-container {
  display: flex;
  flex-direction: column;
  flex: 1;
  min-height: 0;
  padding: 20px;
  background: var(--bg-page-alt);
  box-sizing: border-box;
}

.lhb-filter {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 10px;
  flex-shrink: 0;
  padding-bottom: 14px;
}

.lhb-label {
  color: var(--text-muted2);
  font-size: 12px;
}

.lhb-date {
  width: 150px;
}

.lhb-search {
  width: 200px;
}

.lhb-count {
  color: var(--text-muted2);
  font-size: 12px;
}

/* 表格底色样式与「数据库管理 → 交易记录」一致：--bg-chart 卡片底、无斑马纹、透明表头、仅行底部分隔线 */
/* 卡片底色 / 边框 / 内边距放在外层 .lhb-card：Element Plus 按 el-table 根元素的 clientWidth（含 padding）算列宽，
   根元素自己带 padding 会让列总宽比可视区宽 36px，最右列被裁掉 */
.lhb-card {
  flex: 1;
  min-height: 0;
  display: flex;
  flex-direction: column;
  padding: 8px 18px 4px;
  box-sizing: border-box;
  background: var(--bg-chart);
  border: 1px solid var(--border-panel);
  border-radius: 10px;
  overflow: hidden;
}

.lhb-table {
  flex: 1;
  min-height: 0;
  --el-table-bg-color: transparent;
  --el-table-tr-bg-color: transparent;
  --el-table-expanded-cell-bg-color: transparent;
  --el-table-header-bg-color: transparent;
  --el-table-row-hover-bg-color: rgba(var(--primary-rgb), 0.07);
  --el-table-border-color: var(--border-panel);
  --el-table-text-color: var(--text-body);
  --el-table-header-text-color: var(--text-muted);
}

.lhb-table :deep(th.el-table__cell),
.lhb-table :deep(tr),
.lhb-table :deep(.el-table__fixed-right-patch) {
  background: transparent;
}

.lhb-table :deep(.el-table__inner-wrapper::before) {
  display: none;
}

.lhb-table :deep(.el-scrollbar__bar.is-horizontal) {
  display: none;
}

.lhb-pager {
  display: flex;
  justify-content: flex-end;
  flex-shrink: 0;
  padding-top: 12px;
}

.lhb-contract {
  font-weight: 500;
}

.lhb-tag {
  margin-left: 6px;
}

.lhb-up {
  color: var(--up);
}

.lhb-down {
  color: var(--down);
}

.lhb-table :deep(.lhb-total-row) {
  font-weight: 600;
}
</style>
