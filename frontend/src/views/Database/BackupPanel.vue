<template>
  <div class="db-content backup-panel">
    <!-- ============ 导入对话框：选包 -> 检查 -> 选模式 -> 导入（与另外两个 Tab 的导入对话框一致） ============ -->
    <el-dialog v-model="importVisible" title="导入数据" width="520px" class="db-import-dialog"
               append-to-body :close-on-click-modal="!importBusy && !inspectBusy" :close-on-press-escape="!importBusy && !inspectBusy"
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

        <div v-if="importBusy" class="db-bulk-status bk-status">
          <el-progress :percentage="importPercent" :stroke-width="14" :format="() => `${importPercent}%`"
                       :indeterminate="importPercent >= 100" :duration="2" />
          <div class="db-bulk-progress-text">{{ importText }}</div>
        </div>
      </template>

      <template #footer>
        <el-button :disabled="importBusy" @click="onCancelClick">{{ inspected ? '返回重选' : (importResult ? '关闭' : '取消') }}</el-button>
        <el-button v-if="inspected" type="primary" :loading="importBusy"
                   :disabled="inspected.running || exportBusy" @click="confirmImport">
          {{ importBusy ? '导入中...' : (mode === 'replace' ? '覆盖导入' : '合并导入') }}
        </el-button>
      </template>
    </el-dialog>

    <!-- ============ 导出 ============ -->
    <div class="db-panel bk-panel">
      <div class="db-panel-head">
        <span>导出数据（换电脑 / 备份）</span>
        <span class="db-total" v-if="estimate">
          共 {{ exportCount }} 项 · 预计 {{ formatSize(exportSize) }}
        </span>
        <el-button size="small" type="primary" plain :loading="exportBusy" :disabled="!estimate || importBusy" @click="startExport">
          {{ exportBusy ? '导出中…' : '导出数据' }}
        </el-button>
      </div>

      <div class="db-ledger-tip">
        把本机的复盘记录、跟单记录、自选合约、各项设置打成一个压缩包。换了电脑后，在新电脑的这个页面导入即可恢复。
        <b>不会导出登录密码</b>（密码用本机的 Windows 账户加密，换电脑后无法解开，请在新电脑上重新登录）；未平仓的反网格轮次属于运行状态，也不会导出。
      </div>

      <div v-if="!estimate" class="db-empty">{{ estimateError || '正在统计数据量...' }}</div>

      <div v-else class="db-table">
        <div class="db-row db-row-head bk-row">
          <span class="c-check">导出</span>
          <span class="c-symbol">数据内容</span>
          <span class="c-num">数量</span>
          <span class="c-num">大小</span>
        </div>

        <div class="db-row db-row-item bk-row bk-static">
          <span class="c-check"><el-checkbox :model-value="true" disabled /></span>
          <span class="c-symbol"><b>⚙ 设置与跟单数据</b><small>设置、跟单记录、跟单日志、最近使用</small></span>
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

      <div v-if="includeDepth && estimate && estimate.depthFiles.size > 500 * 1048576" class="bk-banner warn bk-inline">
        行情数据较大，打包和保存会花一些时间，请耐心等待。
      </div>

      <div v-if="exportBusy" class="db-bulk-status bk-status bk-inline">
        <el-progress :percentage="exportPercent" :stroke-width="14" :format="() => `${exportPercent}%`"
                     :indeterminate="exportPercent >= 100" :duration="2" />
        <div class="db-bulk-progress-text">{{ exportText }}</div>
      </div>
      <div v-if="exportResult" class="bk-banner ok bk-inline">{{ exportResult }}</div>
      <div v-if="exportError" class="bk-banner error bk-inline">{{ exportError }}</div>
    </div>

    <!-- ============ 导入 ============ -->
    <div class="db-panel bk-panel">
      <div class="db-panel-head">
        <span>导入数据（从另一台电脑恢复）</span>
        <el-button class="bk-head-btn" size="small" type="primary" plain :loading="importBusy" :disabled="exportBusy"
                   @click="openImport">
          {{ importBusy ? '导入中…' : '导入数据' }}
        </el-button>
      </div>

      <div class="db-ledger-tip">
        选择之前导出的 .zip 压缩包。会先检查包内容，由你确认后才真正导入；导入前自动备份本机现有数据，不会删除本机已有的复盘和行情文件。
      </div>

      <div v-if="importBusy && !importVisible" class="db-bulk-status bk-status bk-inline">
        <el-progress :percentage="importPercent" :stroke-width="14" :format="() => `${importPercent}%`"
                     :indeterminate="importPercent >= 100" :duration="2" />
        <div class="db-bulk-progress-text">{{ importText }}</div>
      </div>

      <div v-if="importResult" class="bk-result-card">
        <div class="bk-result-title">✓ {{ importResult.summary }}</div>
        <div v-if="importResult.backupPath" class="bk-result-line">导入前的本机数据已自动备份到：{{ importResult.backupPath }}</div>
        <div class="bk-result-line">{{ importResult.credentialsNotice }}</div>
      </div>
      <div v-else-if="importError" class="bk-banner error bk-inline">{{ importError }}</div>
      <div v-else-if="!importBusy" class="db-empty bk-empty">
        还没有导入记录。点上方“导入数据”选择导出包，检查通过后选择合并或覆盖即可恢复。
      </div>
    </div>
  </div>
</template>

<script setup>
import { ref, computed, onMounted, onBeforeUnmount } from 'vue'
import { ElMessageBox } from 'element-plus'
import { notify } from '@/utils/notify'
import { saveBlobAs } from '@/utils/saveFile'
import {
  getBackupEstimate, startBackupExport, getBackupTask, downloadBackup,
  inspectBackup, startBackupImport, cancelBackupUpload
} from '@/api/backup'

const emit = defineEmits(['imported'])

const formatSize = (n) => {
  if (n >= 1073741824) return `${(n / 1073741824).toFixed(2)} GB`
  if (n >= 1048576) return `${(n / 1048576).toFixed(1)} MB`
  return `${Math.max(1, Math.round(n / 1024))} KB`
}
const errText = (e, fallback) => e?.response?.data?.message || e?.message || fallback

// ---------------- 导出 ----------------
const estimate = ref(null)
const estimateError = ref('')
const includeDepth = ref(false)
const exportBusy = ref(false)
const exportPercent = ref(0)
const exportText = ref('')
const exportResult = ref('')
const exportError = ref('')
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
  exportError.value = ''
  exportResult.value = ''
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
    const blob = await downloadBackup(started.taskId)
    const saved = await saveBlobAs(blob, started.fileName, { name: '数据导出包', extensions: ['zip'] })
    if (saved) {
      exportResult.value = `已导出（${formatSize(blob.size)}），保存到：${saved}`
      notify.success('导出完成')
    } else {
      exportResult.value = '已取消保存'
    }
  } catch (e) {
    exportError.value = errText(e, '导出失败')
  } finally {
    exportBusy.value = false
  }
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
const importResult = ref(null)
const importError = ref('')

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
  importResult.value = null
  importError.value = ''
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
  importError.value = ''
  importResult.value = null
  importBusy.value = true
  importPercent.value = 0
  importText.value = '正在导入...'
  try {
    const started = await startBackupImport(info.uploadId, mode.value)
    inspected.value = null          // 后端已取走这个包：不能再用同一个 uploadId
    importVisible.value = false     // 进度和结果回到面板里显示
    const task = await waitTask(started.taskId, (t) => {
      importPercent.value = t.total ? Math.min(99, Math.round((t.done / t.total) * 100)) : 0
      importText.value = t.current ? `正在导入：${t.current}` : '正在导入...'
    })
    if (!task) return
    if (task.status !== 'done') throw new Error(task.message || '导入失败')
    const r = task.result
    const f = r.files
    importResult.value = {
      summary: `导入完成：复盘文件新增 ${f.reviewWritten} 个${f.reviewSkipped ? `、跳过已有 ${f.reviewSkipped} 个` : ''}`
        + (info.manifest.includesDepth ? `；行情数据新增 ${f.depthWritten} 份${f.depthSkipped ? `、跳过已有 ${f.depthSkipped} 份` : ''}` : ''),
      backupPath: r.backupPath,
      credentialsNotice: `提示：${r.credentialsNotice}`
    }
    notify.success('导入完成')
    emit('imported')
    loadEstimate()
  } catch (e) {
    // 失败后回到「选文件」步骤：后端已取走（或已作废）这个包，用户需要重新选择
    importError.value = errText(e, '导入失败')
    inspected.value = null
    importVisible.value = false
  } finally {
    importBusy.value = false
  }
}

onMounted(async () => {
  loadEstimate()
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
          exportResult.value = done.status === 'done' ? '后台导出已完成，请重新点「导出数据」保存文件' : ''
          exportError.value = done.status === 'error' ? done.message : ''
        } else if (done.status === 'done') {
          importResult.value = { summary: '后台导入已完成', backupPath: done.result?.backupPath || '', credentialsNotice: `提示：${done.result?.credentialsNotice || ''}` }
          emit('imported')
        } else {
          importError.value = done.message
        }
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
/* 公共样式（面板 / 表格 / 上传区 / 进度）复用 Database.css，这里只放备份页独有的部分 */
@import '@/styles/Database.css';

/* 两个面板各占内容高度，整页内容多时在页内滚动（不像另外两个 Tab 那样让单个列表撑满） */
.backup-panel {
  gap: 0;
  overflow-y: auto;
}

.backup-panel > .db-panel.bk-panel {
  display: block;
  flex: none;
}

/* 导出清单表：勾选 / 数据内容 / 数量 / 大小 */
.bk-row {
  grid-template-columns: 56px minmax(220px, 3fr) 100px 110px;
}

.bk-row .c-symbol small {
  flex: 1;
}

.bk-row.bk-static {
  cursor: default;
}

.bk-row.bk-static:hover {
  background: transparent;
}

.bk-row.selected {
  background: rgba(var(--primary-rgb), 0.1);
}

.bk-row.disabled {
  cursor: not-allowed;
  opacity: 0.6;
}

.db-panel-head .bk-head-btn {
  margin-left: auto;
}

/* 面板内的提示条 / 进度 / 结果：与表格保持同样的左右留白 */
.bk-inline {
  margin: 12px 0 0;
}

.bk-status {
  flex: none;
  margin-top: 12px;
}

/* 提示条（蓝：说明；黄：警告；绿：成功；红：失败） */
.bk-banner {
  margin: 12px 0 0;
  padding: 9px 12px;
  border-radius: 6px;
  background: rgba(var(--primary-rgb), 0.08);
  color: var(--text-secondary);
  font-size: 12px;
  line-height: 1.6;
  word-break: break-all;
}

.bk-banner.warn {
  background: rgba(230, 162, 60, 0.12);
  color: #e6a23c;
}

.bk-banner.ok {
  background: rgba(103, 194, 58, 0.1);
  color: var(--down);
}

.bk-banner.error {
  background: rgba(245, 108, 108, 0.1);
  color: var(--up);
}

/* 导入结果卡片 */
.bk-result-card {
  padding: 12px 14px;
  border: 1px solid rgba(103, 194, 58, 0.35);
  border-radius: 8px;
  background: rgba(103, 194, 58, 0.08);
}

.bk-result-title {
  color: var(--down);
  font-size: 13px;
  font-weight: 600;
  line-height: 1.6;
}

.bk-result-line {
  margin-top: 4px;
  color: var(--text-secondary);
  font-size: 12px;
  line-height: 1.6;
  word-break: break-all;
}

.bk-empty {
  padding: 22px 8px;
}

</style>

<style>
/* 导入对话框挂载在 body 下，样式不能 scoped */
.db-import-dialog .bk-banner {
  margin: 12px 0 0;
  padding: 9px 12px;
  border-radius: 6px;
  background: rgba(var(--primary-rgb), 0.08);
  color: var(--text-secondary);
  font-size: 12px;
  line-height: 1.6;
  word-break: break-all;
}

.db-import-dialog .bk-banner.warn {
  margin: 12px 0 0;
  background: rgba(230, 162, 60, 0.12);
  color: #e6a23c;
}

.db-import-dialog .bk-status {
  margin-top: 12px;
}

/* 对话框内：导出包信息卡片 */
.db-import-dialog .bk-pkg {
  padding: 12px 14px;
  border: 1px solid var(--border-panel);
  border-radius: 8px;
  background: rgba(var(--primary-rgb), 0.04);
}

.db-import-dialog .bk-pkg-title {
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
  color: var(--text-body);
  font-size: 14px;
  font-weight: 600;
}

.db-import-dialog .bk-pkg-meta {
  display: flex;
  flex-wrap: wrap;
  gap: 16px;
  margin-top: 6px;
  color: var(--text-muted);
  font-size: 12px;
}

.db-import-dialog .bk-pkg-tags {
  display: flex;
  flex-wrap: wrap;
  gap: 6px;
  margin-top: 10px;
}

.db-import-dialog .bk-tag {
  padding: 2px 10px;
  border-radius: 10px;
  background: rgba(var(--primary-rgb), 0.12);
  color: var(--primary);
  font-size: 12px;
}

.db-import-dialog .bk-tag.off {
  background: rgba(127, 127, 127, 0.15);
  color: var(--text-muted);
}

.db-import-dialog .bk-mode-title {
  margin: 14px 0 8px;
  color: var(--text-body);
  font-size: 13px;
  font-weight: 600;
}

/* 合并 / 覆盖：两张可点选的卡片 */
.db-import-dialog .bk-radios {
  display: flex;
  flex-direction: column;
  align-items: stretch;
  gap: 8px;
  width: 100%;
}

.db-import-dialog .bk-radio {
  box-sizing: border-box;
  width: 100%;
  height: auto;
  margin-right: 0;
  padding: 10px 14px;
  align-items: flex-start;
  white-space: normal;
  border: 1px solid var(--border-panel);
  border-radius: 8px;
  transition: border-color 0.15s, background 0.15s;
}

.db-import-dialog .bk-radio:hover {
  border-color: rgba(var(--primary-rgb), 0.5);
}

.db-import-dialog .bk-radio.active {
  border-color: var(--primary);
  background: rgba(var(--primary-rgb), 0.07);
}

.db-import-dialog .bk-radio .el-radio__label {
  display: block;
  white-space: normal;
}

.db-import-dialog .bk-radio-desc {
  display: block;
  margin-top: 2px;
  color: var(--text-secondary);
  font-size: 12px;
  font-weight: 400;
  line-height: 1.6;
}
</style>
