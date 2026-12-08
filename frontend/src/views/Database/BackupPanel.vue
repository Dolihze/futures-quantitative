<template>
  <div class="db-content backup-panel">
    <!-- ============ 导入对话框：选包 -> 检查 -> 选模式 -> 导入（与另外两个 Tab 的导入对话框一致） ============ -->
    <el-dialog v-model="importVisible" title="导入备份" width="520px" class="db-import-dialog"
               append-to-body :show-close="!importBusy && !inspectBusy"
               :close-on-click-modal="!importBusy && !inspectBusy" :close-on-press-escape="!importBusy && !inspectBusy"
               @closed="onDialogClosed">
      <!-- 第 1 步：选择导出包 -->
      <template v-if="!inspected">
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
        <el-button :disabled="importBusy" @click="onCancelClick">{{ inspected ? '返回重选' : '取消' }}</el-button>
        <el-button v-if="inspected" type="primary" :loading="importBusy"
                   :disabled="inspected.running || exportBusy" @click="confirmImport">
          {{ importBusy ? '导入中...' : (mode === 'replace' ? '覆盖导入' : '合并导入') }}
        </el-button>
      </template>
    </el-dialog>

    <!-- ============ 导出对话框：选择导出内容 -> 开始导出 ============ -->
    <el-dialog v-model="exportVisible" title="导出备份" width="560px" class="db-import-dialog"
               append-to-body :show-close="!exportBusy" :close-on-click-modal="!exportBusy" :close-on-press-escape="!exportBusy">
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
          <span class="c-symbol"><b>⚙ 设置与跟单数据</b><small>设置、跟单记录、跟单日志、最近使用、龙虎榜</small></span>
          <span class="c-num">{{ (estimate.databases || []).length }} 个库</span>
          <span class="c-num">{{ formatSize(smallDbSize) }}</span>
        </div>

        <div class="db-row db-row-item bk-row bk-static">
          <span class="c-check"><el-checkbox :model-value="true" disabled /></span>
          <span class="c-symbol"><b>📄 历史交易记录</b><small>复盘用的成交明细文件</small></span>
          <span class="c-num">{{ estimate.reviewFiles.count }} 个</span>
          <span class="c-num">{{ formatSize(estimate.reviewFiles.size) }}</span>
        </div>

        <div class="db-row db-row-item bk-row" :class="{ selected: includeDepth, disabled: !estimate.depthFiles.count }"
             @click="toggleDepth">
          <span class="c-check" @click.stop>
            <el-checkbox v-model="includeDepth" :disabled="exportBusy || !estimate.depthFiles.count" />
          </span>
          <span class="c-symbol"><b>🗄 历史行情数据</b><small>{{ estimate.depthFiles.count ? '可选，体积通常很大' : '本机还没有行情数据' }}</small></span>
          <span class="c-num">{{ estimate.depthFiles.count }} 份</span>
          <span class="c-num">{{ formatSize(estimate.depthFiles.size) }}</span>
        </div>
      </div>

      <div v-if="includeDepth && estimate && estimate.depthFiles.size > 500 * 1048576" class="bk-banner warn">
        行情数据较大，打包和保存会花一些时间，请耐心等待。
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
        <el-button :disabled="exportBusy" @click="exportVisible = false">取消</el-button>
        <el-button type="primary" :loading="exportBusy" :disabled="!estimate || importBusy" @click="startExport">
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
        <el-button :class="{ 'bk-head-btn': !records.length }" size="small" type="primary" plain
                   :loading="exportBusy" :disabled="importBusy" @click="openExport">
          {{ exportBusy ? '导出中…' : '导出备份' }}
        </el-button>
        <el-button size="small" type="primary" plain :loading="importBusy" :disabled="exportBusy" @click="openImport">
          {{ importBusy ? '导入中…' : '导入备份' }}
        </el-button>
        <el-button size="small" type="danger" plain
                   :disabled="!selectedRecords.length || recordDeleting" :loading="recordDeleting"
                   @click="removeSelectedRecords">批量删除{{ selectedRecords.length ? `（${selectedRecords.length}）` : '' }}</el-button>
      </div>

      <!-- 导入进行中（对话框已关闭）：在记录表上方显示进度，结束后自动消失 -->
      <div v-if="importBusy" class="db-bulk-status bk-status bk-progress">
        <el-progress :percentage="importPercent" :stroke-width="14" :format="() => `${importPercent}%`"
                     :indeterminate="importPercent >= 100" :duration="2" />
        <div class="db-bulk-progress-text">{{ importText }}</div>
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
import { ref, computed, onMounted, onBeforeUnmount } from 'vue'
import { ElMessageBox } from 'element-plus'
import { notify } from '@/utils/notify'
import { saveUrlAs } from '@/utils/saveFile'
import { usePager, PAGE_SIZES } from '@/utils/usePager'
import {
  getBackupEstimate, startBackupExport, getBackupTask,
  inspectBackup, startBackupImport, cancelBackupUpload, getImportRecords, deleteImportRecords
} from '@/api/backup'

const emit = defineEmits(['imported'])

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
const includeDepth = ref(false)
const exportBusy = ref(false)
const exportPercent = ref(0)
const exportText = ref('')
// 各小数据库的总大小（行情和复盘文件单独列）
const smallDbSize = computed(() => (estimate.value?.databases || []).reduce((s, d) => s + d.size, 0))
// 本次将导出的项目数 / 预计大小（随「历史行情数据」勾选变化）
const exportCount = computed(() => (estimate.value ? 2 + (includeDepth.value ? 1 : 0) : 0))
const exportSize = computed(() => {
  const e = estimate.value
  if (!e) return 0
  return smallDbSize.value + e.reviewFiles.size + (includeDepth.value ? e.depthFiles.size : 0)
})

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
    } else {
      estimateError.value = res?.message || '统计数据量失败'
    }
  } catch (e) {
    estimateError.value = errText(e, '统计数据量失败')
  }
}

let pollTimer = 0
let disposed = false
const sleep = (ms) => new Promise((r) => { pollTimer = setTimeout(r, ms) })

// 轮询一个任务直到结束；onTick 每次拿到进度时回调。页面卸载时放弃（任务在后端继续跑，不受影响）
const waitTask = async (id, onTick) => {
  for (;;) {
    if (disposed) return null
    const res = await getBackupTask(id)
    const t = res.task
    onTick(t)
    if (t.status !== 'running') return t
    await sleep(500)
  }
}

const startExport = async () => {
  exportBusy.value = true
  exportPercent.value = 0
  exportText.value = '正在打包...'
  try {
    const started = await startBackupExport(includeDepth.value)
    const task = await waitTask(started.taskId, (t) => {
      exportPercent.value = t.total ? Math.min(99, Math.round((t.done / t.total) * 100)) : 0
      exportText.value = t.current ? `正在打包：${t.current}` : '正在打包...'
    })
    if (!task) return
    if (task.status !== 'done') throw new Error(task.message || '导出失败')

    exportText.value = '正在保存文件...'
    exportPercent.value = 100
    // 导出包可能有几个 GB：不能先下载成 Blob 再转数组交给桌面端写盘（会报 Invalid array length），
    // 改为由桌面端直接从后端流式下载到所选路径
    const saved = await saveUrlAs(
      `/api/backup/download?id=${encodeURIComponent(started.taskId)}`,
      started.fileName,
      { name: '数据导出包', extensions: ['zip'] }
    )
    if (saved) {
      notify.success(`已导出，保存到：${saved}`, { title: '导出完成', duration: 6000 })
      exportVisible.value = false      // 导出完成：关闭对话框，结果用右上角通知提示
    } else {
      notify.info('已取消保存')        // 取消保存：留在对话框里，可以改选内容或重新导出
    }
  } catch (e) {
    notify.error(errText(e, '导出失败'))
  } finally {
    exportBusy.value = false
  }
}

const openExport = () => {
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
const importBusy = ref(false)
const importPercent = ref(0)
const importText = ref('')

const openImport = () => {
  inspectError.value = ''
  importVisible.value = true
}

// 对话框关闭后：丢掉没确认的预检结果（通知后端删掉暂存包）
const onDialogClosed = () => {
  inspectError.value = ''
  if (inspected.value && !importBusy.value) cancelInspect()
}

// 第一步点「取消 / 关闭」直接关对话框；第二步点「返回重选」回到选文件
const onCancelClick = () => {
  if (inspected.value) cancelInspect()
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
  importBusy.value = true
  importPercent.value = 0
  importText.value = '正在导入...'
  try {
    const started = await startBackupImport(info.uploadId, mode.value)
    inspected.value = null          // 后端已取走这个包：不能再用同一个 uploadId
    importVisible.value = false     // 任务已被接受：立即关闭对话框，进度显示在记录面板上方，结果用右上角通知
    const task = await waitTask(started.taskId, (t) => {
      importPercent.value = t.total ? Math.min(99, Math.round((t.done / t.total) * 100)) : 0
      importText.value = t.current ? `正在导入：${t.current}` : '正在导入...'
    })
    if (!task) return
    if (task.status !== 'done') throw new Error(task.message || '导入失败')
    const r = task.result
    notify.success(r.summary, { title: '导入完成', duration: 6000 })
    emit('imported')
    loadEstimate()
  } catch (e) {
    // 失败：后端已取走（或已作废）这个包，需要重新选择；失败原因用通知提示，也记在恢复记录里
    notify.error(errText(e, '导入失败'))
    inspected.value = null
    importVisible.value = false
  } finally {
    importBusy.value = false
    loadRecords()     // 后端在任务结束时已记下这次导入（成功或失败），刷新记录表
  }
}

onMounted(async () => {
  loadEstimate()
  loadRecords()
  // 页面重新进入时若有任务仍在后台运行（切走又切回来），恢复它的进度显示
  try {
    const res = await getBackupTask()
    const t = res?.task
    if (t?.status === 'running') {
      if (t.kind === 'export') {
        exportBusy.value = true
        exportText.value = '后台仍在导出，请稍候...'
      } else {
        importBusy.value = true
        importText.value = '后台仍在导入，请稍候...'
      }
      const done = await waitTask(t.id, (x) => {
        const pct = x.total ? Math.min(99, Math.round((x.done / x.total) * 100)) : 0
        if (x.kind === 'export') exportPercent.value = pct
        else importPercent.value = pct
      })
      if (done) {
        exportBusy.value = false
        importBusy.value = false
        if (done.kind === 'export') {
          if (done.status === 'done') notify.success('后台导出已完成，请重新点「导出备份」保存文件')
          else notify.error(done.message || '导出失败')
        } else if (done.status === 'done') {
          notify.success(done.result?.summary || '后台导入已完成', { title: '导入完成', duration: 6000 })
          emit('imported')
        } else {
          notify.error(done.message || '导入失败')
        }
        loadRecords()
      }
    }
  } catch {
    // 没有任务（404）或后端暂时不可用：忽略
  }
})

onBeforeUnmount(() => {
  disposed = true
  clearTimeout(pollTimer)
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
