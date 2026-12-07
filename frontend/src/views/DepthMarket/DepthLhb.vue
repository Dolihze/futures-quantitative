<template>
  <div class="lhb-container">
    <!-- 筛选：日期 + 品种 -->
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

      <span class="lhb-label">品种</span>
      <el-select
        v-model="product"
        size="small"
        filterable
        clearable
        placeholder="全部品种"
        class="lhb-product"
        @change="onProductChange"
      >
        <el-option
          v-for="p in productOptions"
          :key="p.product"
          :label="`${p.name}（${p.product}）`"
          :value="p.product"
        />
      </el-select>

      <el-input
        v-model="seatKeyword"
        size="small"
        clearable
        placeholder="搜索席位 / 合约"
        class="lhb-search"
      />
      <span class="lhb-count">{{ date || '—' }} · 共 {{ filteredRows.length }} 条</span>
    </div>

    <el-table
      :data="pagedRows"
      v-loading="loading"
      class="lhb-table"
      height="100%"
      stripe
      :row-class-name="rowClass"
      :empty-text="emptyText"
    >
      <el-table-column label="品种" width="140">
        <template #default="{ row }">{{ productName(row.product) }}（{{ row.product }}）</template>
      </el-table-column>
      <el-table-column label="合约" min-width="110">
        <template #default="{ row }">
          <span v-if="row.contract" class="lhb-contract">{{ row.contract }}</span>
          <el-tag v-else size="small" type="info">品种级汇总</el-tag>
        </template>
      </el-table-column>
      <el-table-column prop="seat" label="席位" min-width="160" show-overflow-tooltip>
        <template #default="{ row }">
          {{ row.seat }}
          <el-tag v-if="row.is_total" size="small" type="warning" class="lhb-tag">汇总</el-tag>
        </template>
      </el-table-column>
      <el-table-column label="多头持仓" width="110" align="right">
        <template #default="{ row }">{{ num(row.long_position) }}</template>
      </el-table-column>
      <el-table-column label="多头变动" width="110" align="right">
        <template #default="{ row }"><span :class="signClass(row.long_change)">{{ num(row.long_change, true) }}</span></template>
      </el-table-column>
      <el-table-column label="空头持仓" width="110" align="right">
        <template #default="{ row }">{{ num(row.short_position) }}</template>
      </el-table-column>
      <el-table-column label="空头变动" width="110" align="right">
        <template #default="{ row }"><span :class="signClass(row.short_change)">{{ num(row.short_change, true) }}</span></template>
      </el-table-column>
      <el-table-column label="净持仓变动" width="120" align="right">
        <template #default="{ row }"><span :class="signClass(row.net_change)">{{ num(row.net_change, true) }}</span></template>
      </el-table-column>
    </el-table>

    <div class="lhb-pager">
      <el-pagination
        v-model:current-page="page"
        v-model:page-size="pageSize"
        :page-sizes="PAGE_SIZES"
        :total="filteredRows.length"
        layout="total, sizes, prev, pager, next, jumper"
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

// 龙虎榜：展示某个交易日的席位持仓排名。数据来自「数据库管理 -> 龙虎榜」导入的 CSV（lhb_seat.db），
// 这里只读。日期默认最新有数据的交易日，品种默认全部；切换后向后端重新取数，席位 / 合约搜索只在前端过滤当天结果。

const PAGE_SIZES = [50, 100, 200]
const NAMES = Object.fromEntries(FUTURES_PRODUCTS.map((p) => [p.value.toUpperCase(), p.label]))
const productName = (code) => NAMES[code] || code

const date = ref('')
const product = ref('')
const seatKeyword = ref('')
const rows = ref([])
const dates = ref([])        // 有数据的全部交易日，新到旧
const products = ref([])     // 有数据的品种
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

const productOptions = computed(() => {
  const seen = new Set()
  return products.value
    .filter((p) => !seen.has(p.product) && seen.add(p.product))
    .map((p) => ({ product: p.product, name: productName(p.product) }))
})

const filteredRows = computed(() => {
  const k = seatKeyword.value.trim().toLowerCase()
  if (!k) return rows.value
  return rows.value.filter((r) => r.seat.toLowerCase().includes(k) || r.contract.toLowerCase().includes(k))
})

const page = ref(1)
const pageSize = ref(50)
const pagedRows = computed(() => {
  const start = (page.value - 1) * pageSize.value
  return filteredRows.value.slice(start, start + pageSize.value)
})
watch([seatKeyword, pageSize, rows], () => { page.value = 1 })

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
// useDefaultDate=true 时不传日期，由后端取（所选品种的）最新交易日
async function load(useDefaultDate = false) {
  const mySeq = ++seq
  loading.value = true
  try {
    const res = await getLhbSeatRanking({ date: useDefaultDate === true ? '' : date.value, product: product.value })
    if (mySeq !== seq) return
    rows.value = res.rows || []
    dates.value = res.dates || []
    products.value = res.products || []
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
// 切换品种：当前日期该品种没有数据时，自动跳到该品种最新有数据的交易日
async function onProductChange(v) {
  product.value = v || ''
  await load()
  if (product.value && !rows.value.length && loaded.value) await load(true)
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

.lhb-product {
  width: 200px;
}

.lhb-search {
  width: 200px;
}

.lhb-count {
  color: var(--text-muted2);
  font-size: 12px;
}

.lhb-table {
  flex: 1;
  min-height: 0;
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
