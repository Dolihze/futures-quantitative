<template>
  <el-dialog v-model="visible" title="历史跟单记录" width="860px" append-to-body align-center
             class="record-history-dialog" destroy-on-close @open="onOpen">
    <!-- 筛选 -->
    <div class="rh-filters">
      <el-date-picker v-model="range" type="daterange" size="small" value-format="YYYY-MM-DD"
                      range-separator="至" start-placeholder="开始日期" end-placeholder="结束日期"
                      class="rh-range" @change="onFilter" />
      <el-select v-model="status" size="small" clearable placeholder="全部状态" class="rh-status" @change="onFilter">
        <el-option v-for="s in STATUS_OPTIONS" :key="s" :label="s" :value="s" />
      </el-select>
      <el-input v-model="keyword" size="small" clearable placeholder="合约 / 说明" class="rh-keyword"
                @keyup.enter="onFilter" @clear="onFilter" />
      <el-button size="small" type="primary" :loading="loading" @click="onFilter">查询</el-button>
    </div>

    <!-- 表格：服务端分页（历史记录永久保留，可能很多，不能一次全拉到页面里） -->
    <el-table :data="rows" size="small" v-loading="loading" empty-text="没有符合条件的记录" height="360"
              class="rh-table">
      <el-table-column label="时间" width="150">
        <template #default="{ row }">{{ formatTime(row.ts) }}</template>
      </el-table-column>
      <el-table-column prop="symbol" label="合约" width="76" show-overflow-tooltip />
      <el-table-column label="对方操作" min-width="110" show-overflow-tooltip>
        <template #default="{ row }">
          <template v-if="row.src_action && row.src_action !== '-'">{{ row.src_action }} {{ row.src_volume }}手 @{{ row.src_price }}</template>
          <template v-else>-</template>
        </template>
      </el-table-column>
      <el-table-column label="我的操作" min-width="120" show-overflow-tooltip>
        <template #default="{ row }">
          <template v-if="row.action">{{ ACTION_TEXT[row.action] || row.action }} {{ row.volume }}手<template v-if="row.price"> @{{ row.price }}</template></template>
          <template v-else>-</template>
        </template>
      </el-table-column>
      <el-table-column label="状态" width="84">
        <template #default="{ row }">
          <el-tag size="small" :type="statusType(row.status)">{{ row.status }}</el-tag>
        </template>
      </el-table-column>
      <!-- 平仓盈亏：只有平仓类记录且已成交、能算出来时才有值，其余显示 - -->
      <el-table-column label="平仓盈亏" width="96">
        <template #default="{ row }">
          <span v-if="hasClosePnl(row)" :class="row.close_pnl > 0 ? 'rh-up' : row.close_pnl < 0 ? 'rh-down' : ''">{{ Number(row.close_pnl).toFixed(2) }}</span>
          <template v-else>-</template>
        </template>
      </el-table-column>
      <el-table-column prop="message" label="说明" min-width="160" show-overflow-tooltip />
    </el-table>

    <div class="rh-footer">
      <span class="rh-purge">
        <el-date-picker v-model="purgeDate" type="date" size="small" value-format="YYYY-MM-DD"
                        placeholder="选择日期" class="rh-purge-date" :clearable="true" />
        <el-popconfirm :title="`确定删除 ${purgeDate} 之前（不含当天）的全部记录吗？删除后无法恢复。`" width="280"
                       confirm-button-text="删除" cancel-button-text="取消" confirm-button-type="danger"
                       :disabled="!purgeDate" @confirm="onPurge">
          <template #reference>
            <el-button size="small" type="danger" plain :disabled="!purgeDate" :loading="purging">
              清理此日期之前的记录
            </el-button>
          </template>
        </el-popconfirm>
      </span>
      <el-pagination v-model:current-page="page" :page-size="PAGE_SIZE" :total="total"
                     layout="slot, prev, pager, next" size="small" background @current-change="load">
        <span class="rh-total">共 {{ total }} 条</span>
      </el-pagination>
    </div>
  </el-dialog>
</template>

<script setup>
import { ref } from 'vue'
import { notify } from '@/utils/notify'
import { getMonitorRecordHistory, purgeMonitorRecords } from '@/api/monitor'

const props = defineProps({
  // 清理成功后通知父页面：把内存里展示的最近记录也刷新一下
  onPurged: { type: Function, default: null },
})

const visible = defineModel({ type: Boolean, default: false })

const PAGE_SIZE = 10
const STATUS_OPTIONS = ['已委托', '已成交', '部分成交', '已撤单', '已拒绝', '已跳过', '失败', '已结束']
const ACTION_TEXT = {
  open_long: '买多开仓', open_short: '卖空开仓', close_long: '卖出平多', close_short: '买入平空',
}

const range = ref(null)        // [start, end]
const status = ref('')
const keyword = ref('')
const rows = ref([])
const total = ref(0)
const page = ref(1)
const loading = ref(false)
const purgeDate = ref('')
const purging = ref(false)

const statusType = (s) => ({
  已成交: 'success', 部分成交: 'warning', 已委托: 'primary', 已撤单: 'info',
  已拒绝: 'danger', 失败: 'danger', 已跳过: 'info',
}[s] || 'info')

// 平仓盈亏：只有平仓类记录、有成交、且后端算得出来（close_pnl 不是 null）才显示数字，其余一律显示 -
const hasClosePnl = (r) => String(r.action || '').startsWith('close') && r.close_pnl !== null && r.close_pnl !== undefined

const pad = (n) => String(n).padStart(2, '0')
// 完整「年-月-日 时:分:秒」：历史记录跨很多天，只显示时分秒分不清是哪天的
const formatTime = (ts) => {
  if (!ts) return ''
  const d = new Date(ts * 1000)
  return `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())} ${pad(d.getHours())}:${pad(d.getMinutes())}:${pad(d.getSeconds())}`
}

// 防止快速切换筛选 / 翻页时，先发出的慢请求后返回、把新结果盖掉
let seq = 0
const load = async () => {
  const mine = ++seq
  loading.value = true
  try {
    const res = await getMonitorRecordHistory({
      page: page.value,
      pageSize: PAGE_SIZE,
      start: range.value?.[0] || undefined,
      end: range.value?.[1] || undefined,
      status: status.value || undefined,
      keyword: keyword.value.trim() || undefined,
    })
    if (mine !== seq) return
    if (res?.success) {
      rows.value = res.data.records
      total.value = res.data.total
      // 清理后总页数变少：当前页超出就退回最后一页重查
      const last = Math.max(1, Math.ceil(total.value / PAGE_SIZE))
      if (page.value > last) {
        page.value = last
        load()
      }
    } else {
      notify.error(res?.message || '查询历史记录失败')
    }
  } catch (e) {
    if (mine === seq) notify.error('查询历史记录失败')
  } finally {
    if (mine === seq) loading.value = false
  }
}

const onFilter = () => {
  page.value = 1
  load()
}

const onOpen = () => {
  page.value = 1
  load()
}

const onPurge = async () => {
  if (!purgeDate.value) return
  purging.value = true
  try {
    const res = await purgeMonitorRecords(purgeDate.value)
    if (res?.success) {
      notify.success(`已删除 ${res.data.deleted} 条记录`)
      purgeDate.value = ''
      props.onPurged?.()
      load()
    } else {
      notify.error(res?.message || '清理失败')
    }
  } catch (e) {
    notify.error('清理失败')
  } finally {
    purging.value = false
  }
}
</script>

<style scoped>
@import '@/styles/RecordHistoryDialog.css';
</style>
