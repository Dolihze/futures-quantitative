<template>
  <div class="db-content backup-panel">
    <!-- ============ 导入对话框：选包 -> 检查 -> 选模式 -> 导入（与另外两个 Tab 的导入对话框一致） ============ -->
    <el-dialog v-model="importVisible" title="导入备份" width="520px" class="db-import-dialog"
               append-to-body @closed="onDialogClosed">
      <!-- 导入进行中（对话框可随时关闭，进度在 store 里，重新打开直接显示）：只显示进度 -->
      <template v-if="importBusy">
        <div class="bk-banner">正在导入，可以关闭此窗口，导入会在后台继续；再次打开可查看进度。</div>
        <div class="db-bulk-status bk-status">
          <el-progress :percentage="importPercent" :stroke-width="14" :format="() => `${importPercent}%`"
                       :indeterminate="importPercent >= 100" :duration="2" />
          <div class="db-bulk-progress-text">{{ importText }}</div>
        </div>
      </template>

      <!-- 第 1 步：选择导出包 -->
      <template v-else-if="!inspected">
        <el-upload
          drag
          :auto-upload="false"
          :show-file-list="false"
          accept=".zip"
          :limit="1"
          :disabled="importBusy || inspectBusy"
          :on-change="onPickFile"
          class="db-upload bk-upload"
        >
          <div class="db-upload-text">
            <div class="db-upload-main">拖拽导出包到此处，或 <em>点击选择</em></div>
            <div class="db-upload-tip">选择本软件导出的 .zip 压缩包。先检查内容，确认后才会真正导入；导入前会自动备份本机现有的数据。</div>
          </div>
        </el-upload>
        <div v-if="inspectBusy" class="db-bulk-status bk-status">
          <el-progress :percentage="inspectPercent" :stroke-width="14" :format="() => `${inspectPercent}%`"
                       :indeterminate="inspectPercent >= 100" :duration="2" />
          <div class="db-bulk-progress-text">{{ inspectPercent >= 100 ? '正在检查导出包...' : `正在读取 ${inspectPercent}%` }}</div>
        </div>
        <div v-if="inspectError" class="db-bulk-status bk-status">
          <div class="db-bulk-fail"><span>检查失败</span><span>{{ inspectError }}</span></div>
        </div>
      </template>

      <!-- 第 2 步：确认内容和处理方式 -->
      <template v-else>
        <div class="bk-pkg">
          <div class="bk-pkg-title" :title="inspected.fileName">🗄 {{ inspected.fileName }}</div>
          <div class="bk-pkg-meta">
            <span>导出时间：{{ inspected.manifest.exportedAt }}</span>
            <span>软件版本：{{ inspected.manifest.appVersion }}</span>
          </div>
          <div class="bk-pkg-tags">
            <span class="bk-tag">设置 / 跟单记录 / 跟单日志</span>
            <span class="bk-tag" :class="{ off: !inspected.includesLhb }">
              {{ inspected.includesLhb ? '龙虎榜数据' : '不含龙虎榜数据' }}
            </span>
            <span class="bk-tag">
              复盘文件 {{ inspected.reviewFiles.count }} 个<template v-if="inspected.reviewFiles.overlap">（{{ inspected.reviewFiles.overlap }} 个本机已有）</template>
            </span>
            <span class="bk-tag" :class="{ off: !inspected.manifest.includesDepth }">
              {{ inspected.manifest.includesDepth ? `行情数据 ${inspected.depthFiles.count} 份` : '不含行情数据' }}
            </span>
          </div>
        </div>

        <div v-if="inspected.running" class="bk-banner warn">
          本机的跟单正在运行，导入会改动跟单配置和记录。请先到「量化监控」停止跟单，再回来导入。
        </div>

        <div class="bk-mode-title">本机已有数据时怎么处理？</div>
        <el-radio-group v-model="mode" :disabled="importBusy" class="bk-radios">
          <el-radio value="merge" class="bk-radio" :class="{ active: mode === 'merge' }">
            <b>合并（推荐）</b>
            <span class="bk-radio-desc">两边的数据都保留；同一项设置两边不一样时，以导出包为准。已有的同名文件不会被覆盖。</span>
          </el-radio>
          <el-radio value="replace" class="bk-radio" :class="{ active: mode === 'replace' }">
            <b>覆盖</b>
            <span class="bk-radio-desc">设置、跟单记录等以导出包为准，本机这些数据会被替换（导入前会自动备份）。本机的复盘和行情文件不会被删除。适合新电脑初始化。</span>
          </el-radio>
        </el-radio-group>

        <div class="bk-banner">导入不包含登录密码，导入后请在登录页重新登录。</div>

      </template>

      <template #footer>
        <el-button @click="onCancelClick">{{ importBusy ? '关闭' : (inspected ? '返回重选' : '取消') }}</el-button>
        <el-button v-if="inspected && !importBusy" type="primary"
                   :disabled="inspected.running || exportBusy" @click="confirmImport">
          {{ mode === 'replace' ? '覆盖导入' : '合并导入' }}
        </el-button>
      </template>
    </el-dialog>

    <!-- ============ 导出对话框：选择导出内容 -> 开始导出 ============ -->
    <el-dialog v-model="exportVisible" title="导出备份" width="560px" class="db-import-dialog"
               append-to-body>
      <p class="bk-dialog-intro">
        把本机的复盘记录、跟单记录、自选合约、各项设置打成一个压缩包。换了电脑后，在新电脑的「导入备份」里导入即可恢复。
      </p>

      <div v-if="!estimate" class="db-empty">{{ estimateError || '正在统计数据量...' }}</div>

      <div v-else class="db-table bk-dialog-table">
        <div class="db-row db-row-head bk-row">
          <span class="c-check">导出</span>
          <span class="c-symbol">数据内容</span>
          <span class="c-num">数量</span>
          <span class="c-num">大小</span>
        </div>

        <div class="db-row db-row-item bk-row bk-static">
          <span class="c-check"><el-checkbox :model-value="true" disabled /></span>
          <span class="c-symbol"><b>🛠️ 设置与跟单数据</b><small>设置、跟单记录、跟单日志、最近使用</small></span>
          <span class="c-num">{{ (estimate.databases || []).length }} 个库</span>
          <span class="c-num">{{ formatSize(smallDbSize) }}</span>
        </div>

        <div class="db-row db-row-item bk-row" @click="toggleReview">
          <span class="c-check" @click.stop>
            <el-checkbox v-model="includeReview" :disabled="exportBusy" />
          </span>
          <span class="c-symbol"><b>📄 历史交易记录</b><small>复盘用的成交明细文件</small></span>
          <span class="c-num">{{ estimate.reviewFiles.count }} 个</span>
          <span class="c-num">{{ formatSize(estimate.reviewFiles.size) }}</span>
        </div>

        <div class="db-row db-row-item bk-row" @click="toggleLhb">
          <span class="c-check" @click.stop>
            <el-checkbox v-model="includeLhb" :disabled="exportBusy" />
          </span>
          <span class="c-symbol"><b>🏆 龙虎榜数据</b><small>全量席位历史数据</small></span>
          <span class="c-num">{{ estimate.lhb.count }} 个库</span>
          <span class="c-num">{{ formatSize(estimate.lhb.size) }}</span>
        </div>

        <div class="db-row db-row-item bk-row" :class="{ disabled: !estimate.depthFiles.count }"
             @click="toggleDepth">
          <span class="c-check" @click.stop>
            <el-checkbox v-model="includeDepth" :disabled="exportBusy || !estimate.depthFiles.count" />
          </span>
          <span class="c-symbol"><b>📈 历史行情数据</b><small>{{ estimate.depthFiles.count ? '可选，体积通常很大' : '本机还没有行情数据' }}</small></span>
          <span class="c-num">{{ estimate.depthFiles.count }} 份</span>
          <span class="c-num">{{ formatSize(estimate.depthFiles.size) }}</span>
        </div>
      </div>

      <div class="bk-banner">
        <b>不会导出登录密码</b>（密码用本机的 Windows 账户加密，换电脑后无法解开，请在新电脑上重新登录）。
      </div>

      <div v-if="exportBusy" class="db-bulk-status bk-status">
        <el-progress :percentage="exportPercent" :stroke-width="14" :format="() => `${exportPercent}%`"
                     :indeterminate="exportPercent >= 100" :duration="2" />
        <div class="db-bulk-progress-text">{{ exportText }}</div>
      </div>

      <template #footer>
        <span v-if="estimate" class="db-dialog-hint">共 {{ exportCount }} 项 · 预计 {{ formatSize(exportSize) }}</span>
        <el-button @click="exportVisible = false">{{ exportBusy ? '关闭' : '取消' }}</el-button>
        <el-button type="primary" :loading="exportBusy" :disabled="!estimate || importBusy || exportBusy" @click="startExport">
          {{ exportBusy ? '导出中...' : '开始导出' }}
        </el-button>
      </template>
    </el-dialog>

    <!-- ============ 数据恢复记录：独占下方剩余空间 ============ -->
    <div class="db-panel bk-panel bk-fill">
      <div class="db-panel-head">
        <span>数据恢复记录（{{ records.length }}）</span>
        <span class="db-total" v-if="records.length">
          成功 {{ recordOkCount }} 次<template v-if="recordErrCount"> · 失败 {{ recordErrCount }} 次</template>
        </span>
        <!-- 不用 :loading（会禁用按钮）：任务进行中按钮仍可点击，重新打开对话框直接显示 store 里的最新进度 -->
        <el-button class="db-import-btn" :class="{ 'bk-head-btn': !records.length }" size="small" type="primary" plain
                   :disabled="importBusy" @click="openExport">
          <el-icon v-if="exportBusy" class="is-loading db-import-btn-icon"><Loading /></el-icon>
          <span>{{ exportBusy ? `导出中 ${exportPercent}%` : '导出备份' }}</span>
        </el-button>
        <el-button class="db-import-btn" size="small" type="primary" plain :disabled="exportBusy" @click="openImport">
          <el-icon v-if="importBusy" class="is-loading db-import-btn-icon"><Loading /></el-icon>
          <span>{{ importBusy ? `导入中 ${importPercent}%` : '导入备份' }}</span>
        </el-button>
        <el-button size="small" type="danger" plain
                   :disabled="!selectedRecords.length || recordDeleting" :loading="recordDeleting"
                   @click="removeSelectedRecords">批量删除{{ selectedRecords.length ? `（${selectedRecords.length}）` : '' }}</el-button>
      </div>

      <!-- 导入记录表：每次导入（成功 / 失败）一行，持久化在本机 -->
      <div v-if="!records.length" class="db-empty bk-empty">
        {{ recordsLoading ? '加载中...' : '还没有数据恢复记录。点右上角“导入备份”选择导出包，检查通过后选择合并或覆盖即可恢复；导入成功或失败都会记在这里。' }}
      </div>

      <div v-else class="db-table bk-records">
        <div class="db-row db-row-head bk-record-row">
          <span class="c-check">
            <el-checkbox :model-value="recordsAllChecked" :indeterminate="recordsIndeterminate"
                         :disabled="recordDeleting" @change="toggleAllRecords" />
          </span>
          <span class="c-days">导入时间</span>
          <span class="c-symbol">导出包</span>
          <span class="c-mode">方式</span>
          <span class="c-mode">状态</span>
          <span class="c-days">结果</span>
          <span class="c-num">耗时</span>
          <span class="c-op">操作</span>
        </div>

        <template v-for="r in pagedRecords" :key="r.id">
          <div class="db-row db-row-item bk-record-row" :class="{ selected: selectedRecords.includes(r.id), open: expandedRecord === r.id }"
               @click="toggleRecordExpand(r.id)">
            <span class="c-check" @click.stop>
              <el-checkbox :model-value="selectedRecords.includes(r.id)" :disabled="recordDeleting"
                           @change="toggleRecordSelect(r.id)" />
            </span>
            <span class="c-days">{{ formatDateTime(r.startedAt) }}</span>
            <span class="c-symbol"><b :title="r.fileName">🗄 {{ r.fileName }}</b></span>
            <span class="c-mode">
              <em class="bk-tag-pill" :class="r.mode">{{ r.mode === 'replace' ? '覆盖' : '合并' }}</em>
            </span>
            <span class="c-mode">
              <em class="bk-tag-pill" :class="r.status">{{ r.status === 'done' ? '成功' : '失败' }}</em>
            </span>
            <span class="c-days" :class="{ 'bk-bad': r.status === 'error' }" :title="r.summary">{{ r.summary || '--' }}</span>
            <span class="c-num">{{ formatDuration(r.finishedAt - r.startedAt) }}</span>
            <span class="c-op">
              <a class="op-link" @click.stop="toggleRecordExpand(r.id)">{{ expandedRecord === r.id ? '收起' : '详情' }}</a>
              <a class="op-link danger" @click.stop="removeRecord(r.id)">删除</a>
            </span>
          </div>

          <!-- 展开：本次导入的详细信息 -->
          <div v-if="expandedRecord === r.id" class="db-files bk-record-detail">
            <div class="bk-detail-line"><span>导出包</span><b>{{ r.fileName }}</b></div>
            <div v-if="r.detail.exportedAt" class="bk-detail-line">
              <span>导出时间</span><b>{{ r.detail.exportedAt }}</b>
              <span>软件版本</span><b>{{ r.detail.appVersion || '--' }}</b>
              <span>含龙虎榜</span><b>{{ r.detail.includesLhb ? '是' : '否' }}</b>
              <span>含行情数据</span><b>{{ r.detail.includesDepth ? '是' : '否' }}</b>
            </div>
            <div class="bk-detail-line">
              <span>开始</span><b>{{ formatDateTime(r.startedAt, true) }}</b>
              <span>结束</span><b>{{ formatDateTime(r.finishedAt, true) }}</b>
            </div>
            <div v-if="r.detail.files" class="bk-detail-line">
              <span>复盘文件</span><b>新增 {{ r.detail.files.reviewWritten || 0 }}，跳过 {{ r.detail.files.reviewSkipped || 0 }}</b>
              <template v-if="r.detail.includesDepth">
                <span>行情数据</span><b>新增 {{ r.detail.files.depthWritten || 0 }}，跳过 {{ r.detail.files.depthSkipped || 0 }}</b>
              </template>
            </div>
            <div v-if="r.backupPath" class="bk-detail-line"><span>自动备份</span><b class="bk-path">{{ r.backupPath }}</b></div>
            <div v-if="r.status === 'error'" class="bk-detail-line bk-bad"><span>失败原因</span><b>{{ r.summary }}</b></div>
          </div>
        </template>
      </div>
    </div>
    <div class="db-pager">
      <el-pagination
        v-model:current-page="recordPage"
        v-model:page-size="recordPageSize"
        :page-sizes="PAGE_SIZES"
        :total="records.length"
        layout="total, prev, pager, next, sizes"
        background
        size="small"
      />
    </div>
  </div>
</template>

<script setup>
import { ref, computed, watch, onMounted, onBeforeUnmount } from 'vue'
import { ElMessageBox } from 'element-plus'
import { Loading } from '@element-plus/icons-vue'
import { notify } from '@/utils/notify'
import { usePager, PAGE_SIZES } from '@/utils/usePager'
import { useBackupTaskStore } from '@/stores/backupTask'
import {
  getBackupEstimate, inspectBackup, cancelBackupUpload, getImportRecords, deleteImportRecords
} from '@/api/backup'

const emit = defineEmits(['imported'])

// 导出 / 导入的任务状态和轮询放在 store（stores/backupTask.js），不随对话框 / 页面销毁：
// 任务进行中可以随时关闭对话框，再次打开直接显示最新进度
const task = useBackupTaskStore()
const exportBusy = computed(() => task.exporting)
const importBusy = computed(() => task.importing)
const exportPercent = computed(() => (task.exporting ? task.percent : 0))
const exportText = computed(() => (task.exporting ? task.text : ''))
const importPercent = computed(() => (task.importing ? task.percent : 0))
const importText = computed(() => (task.importing ? task.text : ''))

const pad = (n) => String(n).padStart(2, '0')
const formatDateTime = (sec, withSeconds = false) => {
  const d = new Date(sec * 1000)
  const base = `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())} ${pad(d.getHours())}:${pad(d.getMinutes())}`
  return withSeconds ? `${base}:${pad(d.getSeconds())}` : base
}
const formatDuration = (sec) => {
  if (!(sec >= 0)) return '--'
  if (sec < 1) return '<1 秒'
  if (sec < 60) return `${Math.round(sec)} 秒`
  return `${Math.floor(sec / 60)} 分 ${Math.round(sec % 60)} 秒`
}

// ---------------- 导入记录 ----------------
const records = ref([])
const recordsLoading = ref(false)
const expandedRecord = ref(null)
const selectedRecords = ref([])
const recordDeleting = ref(false)

const recordOkCount = computed(() => records.value.filter((r) => r.status === 'done').length)
const recordErrCount = computed(() => records.value.length - recordOkCount.value)
// 分页：表头全选只作用于当前页；跨页勾选的项保留，批量删除作用于全部已勾选
const { page: recordPage, pageSize: recordPageSize, paged: pagedRecords } = usePager(records)
const recordsAllChecked = computed(() => pagedRecords.value.length > 0 && pagedRecords.value.every((r) => selectedRecords.value.includes(r.id)))
const recordsIndeterminate = computed(() => pagedRecords.value.some((r) => selectedRecords.value.includes(r.id)) && !recordsAllChecked.value)

const loadRecords = async () => {
  recordsLoading.value = true
  try {
    const res = await getImportRecords()
    records.value = res?.records || []
    const ids = new Set(records.value.map((r) => r.id))
    selectedRecords.value = selectedRecords.value.filter((id) => ids.has(id))
    if (expandedRecord.value !== null && !ids.has(expandedRecord.value)) expandedRecord.value = null
  } catch (e) {
    records.value = []
    notify.error(errText(e, '读取导入记录失败'))
  } finally {
    recordsLoading.value = false
  }
}

const toggleRecordExpand = (id) => {
  expandedRecord.value = expandedRecord.value === id ? null : id
}
const toggleRecordSelect = (id) => {
  const i = selectedRecords.value.indexOf(id)
  if (i >= 0) selectedRecords.value.splice(i, 1)
  else selectedRecords.value.push(id)
}
const toggleAllRecords = (checked) => {
  const pageIds = pagedRecords.value.map((r) => r.id)
  selectedRecords.value = checked
    ? [...new Set([...selectedRecords.value, ...pageIds])]
    : selectedRecords.value.filter((id) => !pageIds.includes(id))
}

const deleteRecords = async (ids, confirmText) => {
  try {
    await ElMessageBox.confirm(confirmText, '删除导入记录', { confirmButtonText: '删除', cancelButtonText: '取消', type: 'warning' })
  } catch {
    return
  }
  recordDeleting.value = true
  try {
    const res = await deleteImportRecords(ids)
    notify.success(`已删除 ${res?.deleted ?? ids.length} 条导入记录`)
  } catch (e) {
    notify.error(errText(e, '删除导入记录失败'))
  } finally {
    recordDeleting.value = false
    await loadRecords()
  }
}
const removeRecord = (id) => deleteRecords([id], '确定要删除这条导入记录吗？只删除记录本身，不影响已导入的数据。')
const removeSelectedRecords = () => deleteRecords(
  selectedRecords.value.slice(),
  `确定要删除选中的 ${selectedRecords.value.length} 条导入记录吗？只删除记录本身，不影响已导入的数据。`
)

const formatSize = (n) => {
  if (n >= 1073741824) return `${(n / 1073741824).toFixed(2)} GB`
  if (n >= 1048576) return `${(n / 1048576).toFixed(1)} MB`
  return `${Math.max(1, Math.round(n / 1024))} KB`
}
// 浏览器 / 网络层抛出的英文错误看不懂，换成中文说明；后端返回的 message 本身就是中文，原样显示
const friendlyMessage = (msg) => {
  if (!msg) return ''
  if (/Invalid array length|out of memory|Array buffer allocation failed/i.test(msg)) {
    return '文件太大，内存不足，无法完成保存'
  }
  if (/Network Error/i.test(msg)) return '网络错误，请检查网络连接'
  if (/timeout/i.test(msg)) return '请求超时，请稍后重试'
  return msg
}
const errText = (e, fallback) => e?.response?.data?.message || friendlyMessage(
  typeof e === 'string' ? e : e?.message
) || fallback

// ---------------- 导出 ----------------
const exportVisible = ref(false)
const estimate = ref(null)
const estimateError = ref('')
// 可选的导出项默认全部勾选（历史行情没有数据时不能勾，见 loadEstimate）
const includeReview = ref(true)
const includeLhb = ref(true)
const includeDepth = ref(true)
// 各小数据库的总大小（复盘文件、龙虎榜、行情单独列）
const smallDbSize = computed(() => (estimate.value?.databases || []).reduce((s, d) => s + d.size, 0))
// 本次将导出的项目数 / 预计大小（随各可选项的勾选变化）；「设置与跟单数据」固定导出
const exportCount = computed(() => (estimate.value
  ? 1 + (includeReview.value ? 1 : 0) + (includeLhb.value ? 1 : 0) + (includeDepth.value ? 1 : 0) : 0))
const exportSize = computed(() => {
  const e = estimate.value
  if (!e) return 0
  return smallDbSize.value + (includeReview.value ? e.reviewFiles.size : 0) + (includeLhb.value ? e.lhb.size : 0)
    + (includeDepth.value ? e.depthFiles.size : 0)
})

const toggleReview = () => {
  if (exportBusy.value) return
  includeReview.value = !includeReview.value
}

const toggleLhb = () => {
  if (exportBusy.value) return
  includeLhb.value = !includeLhb.value
}

const toggleDepth = () => {
  if (exportBusy.value || !estimate.value?.depthFiles.count) return
  includeDepth.value = !includeDepth.value
}

const loadEstimate = async () => {
  try {
    const res = await getBackupEstimate()
    if (res?.success) {
      estimate.value = res
      estimateError.value = ''
      if (!res.depthFiles?.count) includeDepth.value = false     // 没有行情数据：不能勾，也不会导出
    } else {
      estimateError.value = res?.message || '统计数据量失败'
    }
  } catch (e) {
    estimateError.value = errText(e, '统计数据量失败')
  }
}

// 不 await：任务在 store 里跑，关闭对话框 / 离开页面不影响执行
const startExport = () => {
  task.startExport(includeDepth.value, includeLhb.value, includeReview.value)
}

const openExport = () => {
  // 导出进行中重新打开对话框：保留当时的勾选（它们决定了进度条对应的内容），否则恢复默认全选
  if (!exportBusy.value) {
    includeReview.value = true
    includeLhb.value = true
    includeDepth.value = true
  }
  loadEstimate()      // 每次打开都重新统计（导入 / 新增数据后数量会变）
  exportVisible.value = true
}

// ---------------- 导入 ----------------
const importVisible = ref(false)
const inspected = ref(null)     // 预检结果；有值表示进入「确认」步骤
const inspectBusy = ref(false)
const inspectPercent = ref(0)
const inspectError = ref('')
/** @type {import('vue').Ref<'merge' | 'replace'>} */
const mode = ref('merge')

const openImport = () => {
  inspectError.value = ''
  importVisible.value = true
}

// 对话框关闭后：丢掉没确认的预检结果（通知后端删掉暂存包）
const onDialogClosed = () => {
  inspectError.value = ''
  if (inspected.value && !importBusy.value) cancelInspect()
}

// 导入进行中点「关闭」只关对话框（任务在后台继续）；第一步点「取消」直接关对话框；第二步点「返回重选」回到选文件
const onCancelClick = () => {
  if (importBusy.value) importVisible.value = false
  else if (inspected.value) cancelInspect()
  else importVisible.value = false
}

const onPickFile = async (uploadFile) => {
  const file = uploadFile.raw
  if (!file || inspectBusy.value) return
  inspectError.value = ''
  inspectBusy.value = true
  inspectPercent.value = 0
  try {
    const res = await inspectBackup(file, (p) => { inspectPercent.value = p })
    if (!res?.success) throw new Error(res?.message || '检查失败')
    if (!importVisible.value) {
      // 检查期间用户已关闭对话框：不再需要这个包，通知后端删掉暂存文件
      if (res.uploadId) cancelBackupUpload(res.uploadId).catch(() => {})
      return
    }
    inspected.value = res
    mode.value = 'merge'
  } catch (e) {
    inspectError.value = errText(e, '检查导出包失败')
  } finally {
    inspectBusy.value = false
  }
}

// 取消：通知后端删掉暂存的包，回到选文件步骤
const cancelInspect = async () => {
  const id = inspected.value?.uploadId
  inspected.value = null
  if (id) cancelBackupUpload(id).catch(() => {})
}

const confirmImport = async () => {
  const info = inspected.value
  if (!info || importBusy.value) return
  if (mode.value === 'replace') {
    try {
      await ElMessageBox.confirm(
        '覆盖导入会用导出包里的设置、跟单记录等替换本机的这些数据。导入前会自动备份本机数据，但仍请确认。',
        '确认覆盖导入',
        { type: 'warning', confirmButtonText: '覆盖导入', cancelButtonText: '取消' }
      )
    } catch {
      return
    }
  }
  // 任务在 store 里跑：对话框保持打开并显示进度，用户可以随时关闭，再次打开继续显示进度
  await task.startImport(info.uploadId, mode.value)
  // 无论后端是否接受：这个包已被取走或作废，不能再用同一个 uploadId（失败原因已由 store 用通知提示），需要重新选择
  inspected.value = null
}

// 任务结束（成功或失败）：刷新记录表（后端在任务结束时已记下这次导入）和数据量统计
watch(() => task.finishedSeq, () => {
  loadRecords()
  loadEstimate()
})
// 导入成功：通知宿主刷新复盘文件 / 行情列表
watch(() => task.importedSeq, () => emit('imported'))
// 导出保存成功：关闭导出对话框
watch(() => task.exportSavedSeq, () => { exportVisible.value = false })

onMounted(() => {
  loadEstimate()
  loadRecords()
  // 页面重新进入时若有任务仍在后台运行（应用被刷新）：接管它，继续显示进度；
  // store 里本来就有进行中的任务（切走又切回来）时 restore 什么也不做，进度直接显示
  task.restore()
})

onBeforeUnmount(() => {
  // 用户预检后没确认就离开：删掉后端暂存的包，不留垃圾
  const id = inspected.value?.uploadId
  if (id) cancelBackupUpload(id).catch(() => {})
})
</script>

<style scoped>
@import '@/styles/Database.css';
@import '@/styles/Backup.css';
</style>

<style>
@import '@/styles/BackupPopper.css';
</style>
