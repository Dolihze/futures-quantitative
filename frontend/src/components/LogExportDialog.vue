<template>
  <el-dialog v-model="visible" :title="title" width="400px" append-to-body align-center
             class="log-export-dialog" destroy-on-close @open="onOpen">
    <div v-if="loading" class="le-empty">正在读取日志日期...</div>
    <div v-else-if="loadError" class="le-empty">{{ loadError }}</div>
    <div v-else-if="!dates.length" class="le-empty">暂无日志可导出</div>

    <template v-else>
      <!-- 范围选项（单选）：近 N 天以「最近一条日志的日期」为终点往前推（不是以今天），日志停更后也不会选空 -->
      <el-radio-group v-model="mode" class="le-modes" @change="onModeChange">
        <el-radio v-for="p in PRESETS" :key="p.key" :value="p.key">{{ p.label }}</el-radio>
      </el-radio-group>

      <!-- 自定义范围：只在选了「自定义」时出现；只有有日志的日期可选，有日志的日期在面板里高亮 -->
      <el-date-picker
        v-if="mode === CUSTOM"
        v-model="range"
        type="daterange"
        value-format="YYYY-MM-DD"
        range-separator="至"
        start-placeholder="开始日期"
        end-placeholder="结束日期"
        :disabled-date="disabledDate"
        :default-value="defaultPanelDate"
        :clearable="false"
        unlink-panels
        popper-class="le-picker-popper"
        class="le-picker"
      >
        <template #default="cell">
          <div class="el-date-table-cell" :class="{ 'le-has-log': hasLog(cell) }">
            <span class="el-date-table-cell__text">{{ cell.text }}</span>
          </div>
        </template>
      </el-date-picker>

      <p class="le-summary" :class="{ 'is-empty': !summary.days }">
        <template v-if="summary.days">
          所选范围 ({{ rangeText }}) 内 <b>{{ summary.days }}</b> 天有日志，共 {{ summary.meta }}
        </template>
        <template v-else-if="rangeText">所选范围内（{{ rangeText }}）没有日志</template>
        <template v-else>请选择日期范围</template>
      </p>

      <p v-if="note" class="le-note">{{ note }}</p>
    </template>
    <template #footer>
      <el-button @click="visible = false">取消</el-button>
      <el-button type="primary" :loading="exporting" :disabled="!summary.days" @click="onConfirm">
        导出
      </el-button>
    </template>
  </el-dialog>
</template>

<script setup>
/**
 * 通用「按日期范围导出日志」弹框，应用日志（zip）与运行日志（Excel）共用。
 *
 * 为什么不是逐天勾选的列表：日志可能积累到几百上千天，列表既长又没法快速选一段。
 * 这里用「范围单选（近 1 天 / 近 7 天 / 近 30 天 / 全部 / 自定义）+ 日期范围选择器」：
 * 只有选了「自定义」才显示日历，日历里只允许选有日志的日期（并高亮），下方实时汇总所选范围内的天数和体量。
 *
 * props:
 *  - title      弹框标题
 *  - loadDates  () => Promise<{ date: 'YYYY-MM-DD', value: number }[]>，date 是有日志的日期，value 是体量（字节数或条数）
 *  - formatMeta (days: number, total: number) => string，把所选范围的体量格式化成文字（如 "3.5 MB" / "120 条"）
 *  - doExport   ({ start, end }) => Promise<void>，start / end 为 YYYY-MM-DD（含两端）；错误由调用方处理好
 *  - note       补充说明（可选）
 */
import { computed, ref } from 'vue'

const props = defineProps({
  title: { type: String, default: '导出日志' },
  loadDates: { type: Function, required: true },
  formatMeta: { type: Function, default: (days, total) => String(total) },
  doExport: { type: Function, required: true },
  note: { type: String, default: '' }
})

const visible = defineModel({ type: Boolean, default: false })

const CUSTOM = 'custom'
const PRESETS = [
  { key: '1', label: '近1天', days: 1 },
  { key: '7', label: '近7天', days: 7 },
  { key: '30', label: '近30天', days: 30 },
  { key: 'all', label: '全部', days: 0 },
  { key: CUSTOM, label: '自定义', days: -1 }
]

const loading = ref(false)
const loadError = ref('')
const exporting = ref(false)
/** @type {import('vue').Ref<{ date: string, value: number }[]>} 升序 */
const dates = ref([])
/** @type {import('vue').Ref<string[]>} [开始, 结束] */
const range = ref([])
const mode = ref('1')
const daySet = ref(new Set())

const oldest = computed(() => dates.value[0]?.date || '')
const newest = computed(() => dates.value[dates.value.length - 1]?.date || '')

// 日期运算统一按本地时区的「纯日期」处理，避免 new Date('YYYY-MM-DD') 按 UTC 解析造成差一天
const parseDay = (s) => {
  const [y, m, d] = s.split('-').map(Number)
  return new Date(y, m - 1, d)
}
const fmtDay = (d) => {
  const p = (n) => String(n).padStart(2, '0')
  return `${d.getFullYear()}-${p(d.getMonth() + 1)}-${p(d.getDate())}`
}

const disabledDate = (d) => !daySet.value.has(fmtDay(d))
// 日历单元格：该日有日志（且不是被选中 / 范围内的日期）时加高亮样式，一眼看出哪些天可选
const hasLog = (cell) => {
  if (!cell || cell.type === 'next-month' || cell.type === 'prev-month') return false
  return daySet.value.has(fmtDay(new Date(cell.date)))
}
// 日期面板默认停在最近一条日志所在的月份，而不是今天所在月（日志停更后今天那个月可能全是灰的）
const defaultPanelDate = computed(() => (newest.value ? parseDay(newest.value) : new Date()))

const rangeText = computed(() => {
  const [start, end] = range.value || []
  if (!start || !end) return ''
  return start === end ? start : `${start} ~ ${end}`
})

const summary = computed(() => {
  const [start, end] = range.value || []
  if (!start || !end) return { days: 0, meta: '' }
  let days = 0
  let total = 0
  for (const d of dates.value) {
    if (d.date >= start && d.date <= end) {
      days += 1
      total += d.value
    }
  }
  return { days, meta: props.formatMeta(days, total) }
})

const applyPreset = (p) => {
  if (!dates.value.length || p.key === CUSTOM) return    // 自定义：保留当前范围，由用户在日历里改
  const end = newest.value
  if (p.days === 0) {
    range.value = [oldest.value, end]
    return
  }
  // 「最近 N 天」按日历天数往前推（含终点当天），不是「最近 N 个有日志的日子」
  const startDate = parseDay(end)
  startDate.setDate(startDate.getDate() - (p.days - 1))
  const start = fmtDay(startDate)
  range.value = [start < oldest.value ? oldest.value : start, end]
}

const onModeChange = (key) => {
  const p = PRESETS.find((x) => x.key === key)
  if (p) applyPreset(p)
}

const onOpen = async () => {
  loading.value = true
  loadError.value = ''
  dates.value = []
  range.value = []
  mode.value = '1'
  try {
    const list = (await props.loadDates()) || []
    dates.value = [...list].sort((a, b) => (a.date < b.date ? -1 : 1))
    daySet.value = new Set(dates.value.map((d) => d.date))
    // 默认选近 1 天：最常见的需求是「刚才出的问题」，不会一不小心导出一大堆
    if (dates.value.length) applyPreset(PRESETS[0])
  } catch (e) {
    loadError.value = '读取日志日期失败'
  } finally {
    loading.value = false
  }
}

const onConfirm = async () => {
  const [start, end] = range.value || []
  if (!start || !end || !summary.value.days || exporting.value) return
  exporting.value = true
  try {
    await props.doExport({ start, end })
    visible.value = false
  } finally {
    exporting.value = false
  }
}
</script>

<style scoped>
.le-empty { padding: 24px 0; text-align: center; color: var(--el-text-color-secondary); }
.le-modes { display: flex; flex-direction: column; align-items: flex-start; gap: 2px; margin-bottom: 8px; }
.le-picker { width: 100%; margin: 4px 0 6px; }
/* 摘要与补充说明（note）同字号、同左边距（都顶格，不带背景块的内边距） */
.le-summary, .le-note { margin: 8px 0 0; font-size: 12px; line-height: 1.5; color: var(--el-text-color-secondary); }
.le-summary b { color: var(--el-color-primary); font-weight: 600; }
.le-summary.is-empty { color: var(--el-color-warning); }
</style>

<!-- 日历面板挂在 body 下（append-to-body），scoped 样式够不到，所以单独一段非 scoped，用 popper-class 限定范围 -->
<style>
/* 有日志、但没被选中的日期：主色加粗 + 底部小圆点，比普通可选日期更醒目；被选中 / 范围内的日期保持 Element 自带样式 */
.le-picker-popper .el-date-table td.available:not(.current):not(.start-date):not(.end-date):not(.in-range) .le-has-log {
  position: relative;
}
.le-picker-popper .el-date-table td.available:not(.current):not(.start-date):not(.end-date):not(.in-range) .le-has-log .el-date-table-cell__text {
  color: var(--el-color-primary);
  font-weight: 700;
  background: var(--el-color-primary-light-9);
}
.le-picker-popper .el-date-table td.available:not(.current):not(.start-date):not(.end-date):not(.in-range) .le-has-log::after {
  content: '';
  position: absolute;
  left: 50%;
  bottom: 1px;
  width: 4px;
  height: 4px;
  margin-left: -2px;
  border-radius: 50%;
  background: var(--el-color-primary);
}
</style>