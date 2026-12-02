<template>
  <div class="db-content backup-panel">
    <!-- ============ 导出 ============ -->
    <div class="db-panel">
      <div class="db-panel-head">
        <span>导出数据（换电脑 / 备份）</span>
      </div>
      <div class="bk-body">
        <p class="bk-intro">把本机的复盘记录、跟单记录、自选合约、各项设置打成一个压缩包。换了电脑后，在新电脑的这个页面导入即可恢复。</p>

        <div v-if="estimate" class="bk-list">
          <div class="bk-item">
            <span class="bk-name">设置、跟单记录、跟单日志、最近使用</span>
            <span class="bk-size">{{ formatSize(smallDbSize) }}</span>
          </div>
          <div class="bk-item">
            <span class="bk-name">复盘交易记录文件（{{ estimate.reviewFiles.count }} 个）</span>
            <span class="bk-size">{{ formatSize(estimate.reviewFiles.size) }}</span>
          </div>
          <div class="bk-item" :class="{ muted: !includeDepth }">
            <el-checkbox v-model="includeDepth" :disabled="exportBusy || !estimate.depthFiles.count">
              历史行情数据（{{ estimate.depthFiles.count }} 份）
            </el-checkbox>
            <span class="bk-size">{{ formatSize(estimate.depthFiles.size) }}</span>
          </div>
        </div>
        <div v-else class="bk-hint">{{ estimateError || '正在统计数据量...' }}</div>

        <div v-if="includeDepth && estimate && estimate.depthFiles.size > 500 * 1048576" class="bk-warn">
          行情数据较大，打包和保存会花一些时间，请耐心等待。
        </div>

        <div class="bk-notice">
          <b>不会导出登录密码。</b>密码用本机的 Windows 账户加密，换电脑后无法解开，请在新电脑上重新登录。
          未平仓的反网格轮次属于运行状态，也不会导出。
        </div>

        <div class="bk-actions">
          <el-button type="primary" :loading="exportBusy" :disabled="!estimate || importBusy" @click="startExport">
            {{ exportBusy ? '导出中...' : '导出数据' }}
          </el-button>
          <span v-if="exportBusy" class="bk-progress-text">{{ exportText }}</span>
        </div>
        <el-progress v-if="exportBusy" :percentage="exportPercent" :stroke-width="8" :show-text="false"
                     :indeterminate="exportPercent >= 100" :duration="2" class="bk-progress" />
        <div v-if="exportResult" class="bk-result ok">{{ exportResult }}</div>
        <div v-if="exportError" class="bk-result error">{{ exportError }}</div>
      </div>
    </div>

    <!-- ============ 导入 ============ -->
    <div class="db-panel">
      <div class="db-panel-head">
        <span>导入数据（从另一台电脑恢复）</span>
      </div>
      <div class="bk-body">
        <p class="bk-intro">选择之前导出的压缩包。先检查内容，确认后才会真正导入；导入前会自动备份本机现有的数据。</p>

        <template v-if="!inspected">
          <el-upload
            drag
            :auto-upload="false"
            :show-file-list="false"
            accept=".zip"
            :limit="1"
            :disabled="importBusy"
            :on-change="onPickFile"
            class="db-upload bk-upload"
          >
            <div class="db-upload-text">
              <div class="db-upload-main">拖拽导出包到此处，或 <em>点击选择</em></div>
              <div class="db-upload-tip">选择本软件导出的 .zip 压缩包</div>
            </div>
          </el-upload>
          <el-progress v-if="inspectBusy" :percentage="inspectPercent" :stroke-width="8"
                       :show-text="false" :indeterminate="inspectPercent >= 100" :duration="2" class="bk-progress" />
          <div v-if="inspectBusy" class="bk-hint">{{ inspectPercent >= 100 ? '正在检查导出包...' : `正在读取 ${inspectPercent}%` }}</div>
          <div v-if="inspectError" class="bk-result error">{{ inspectError }}</div>
        </template>

        <template v-else>
          <div class="bk-pkg">
            <div class="bk-pkg-title">{{ inspected.fileName }}</div>
            <div class="bk-pkg-line">导出时间：{{ inspected.manifest.exportedAt }}　软件版本：{{ inspected.manifest.appVersion }}</div>
            <div class="bk-pkg-line">
              包含：设置、跟单记录、跟单日志、最近使用；复盘文件 {{ inspected.reviewFiles.count }} 个<template v-if="inspected.reviewFiles.overlap">（其中 {{ inspected.reviewFiles.overlap }} 个本机已有同名文件）</template>；
              <template v-if="inspected.manifest.includesDepth">行情数据 {{ inspected.depthFiles.count }} 份</template>
              <template v-else>不含行情数据</template>
            </div>
          </div>

          <div v-if="inspected.running" class="bk-warn bk-block">
            本机的跟单正在运行，导入会改动跟单配置和记录。请先到「量化监控」停止跟单，再回来导入。
          </div>

          <div class="bk-mode">
            <div class="bk-mode-title">本机已有数据时怎么处理？</div>
            <el-radio-group v-model="mode" :disabled="importBusy" class="bk-radios">
              <el-radio value="merge" class="bk-radio">
                <b>合并（推荐）</b>
                <span class="bk-radio-desc">两边的数据都保留；同一项设置两边不一样时，以导出包为准。已有的同名文件不会被覆盖。</span>
              </el-radio>
              <el-radio value="replace" class="bk-radio">
                <b>覆盖</b>
                <span class="bk-radio-desc">设置、跟单记录等以导出包为准，本机这些数据会被替换（导入前会自动备份）。本机的复盘和行情文件不会被删除。适合新电脑初始化。</span>
              </el-radio>
            </el-radio-group>
          </div>

          <div class="bk-notice">
            导入不包含登录密码，导入后请在登录页重新登录。
          </div>

          <div class="bk-actions">
            <el-button :disabled="importBusy" @click="cancelInspect">取消</el-button>
            <el-button type="primary" :loading="importBusy" :disabled="inspected.running || exportBusy" @click="confirmImport">
              {{ importBusy ? '导入中...' : (mode === 'replace' ? '覆盖导入' : '合并导入') }}
            </el-button>
            <span v-if="importBusy" class="bk-progress-text">{{ importText }}</span>
          </div>
          <el-progress v-if="importBusy" :percentage="importPercent" :stroke-width="8" :show-text="false"
                       :indeterminate="importPercent >= 100" :duration="2" class="bk-progress" />
        </template>

        <div v-if="importResult" class="bk-result ok">
          <div>{{ importResult.summary }}</div>
          <div class="bk-result-sub">导入前的本机数据已自动备份到：{{ importResult.backupPath }}</div>
          <div class="bk-result-sub">{{ importResult.credentialsNotice }}</div>
        </div>
        <div v-if="importError" class="bk-result error">{{ importError }}</div>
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
.backup-panel {
  display: flex;
  flex-direction: column;
  gap: 16px;
  overflow-y: auto;
  min-height: 0;
}
.bk-body {
  padding: 14px 18px 18px;
}
.bk-intro {
  margin: 0 0 12px;
  color: var(--text-secondary);
  font-size: 13px;
  line-height: 1.6;
}
.bk-list {
  border: 1px solid var(--border-color, #e4e7ed);
  border-radius: 6px;
  margin-bottom: 12px;
}
.bk-item {
  display: flex;
  align-items: center;
  justify-content: space-between;
  padding: 9px 14px;
  font-size: 13px;
}
.bk-item + .bk-item {
  border-top: 1px solid var(--border-color, #e4e7ed);
}
.bk-item.muted .bk-size {
  opacity: 0.55;
}
.bk-size {
  color: var(--text-secondary);
  font-variant-numeric: tabular-nums;
}
.bk-notice {
  margin: 12px 0;
  padding: 9px 12px;
  border-radius: 6px;
  background: rgba(64, 158, 255, 0.08);
  color: var(--text-secondary);
  font-size: 12px;
  line-height: 1.6;
}
.bk-warn {
  margin: 8px 0;
  padding: 9px 12px;
  border-radius: 6px;
  background: rgba(230, 162, 60, 0.12);
  color: #b07219;
  font-size: 12px;
  line-height: 1.6;
}
.bk-block {
  margin: 12px 0;
}
.bk-hint {
  margin: 8px 0;
  color: var(--text-secondary);
  font-size: 12px;
}
.bk-actions {
  display: flex;
  align-items: center;
  gap: 10px;
  margin-top: 8px;
}
.bk-progress-text {
  color: var(--text-secondary);
  font-size: 12px;
}
.bk-progress {
  margin-top: 10px;
}
.bk-result {
  margin-top: 12px;
  padding: 9px 12px;
  border-radius: 6px;
  font-size: 13px;
  line-height: 1.6;
  word-break: break-all;
}
.bk-result.ok {
  background: rgba(103, 194, 58, 0.1);
  color: #4a8f2a;
}
.bk-result.error {
  background: rgba(245, 108, 108, 0.1);
  color: #c45656;
}
.bk-result-sub {
  margin-top: 4px;
  font-size: 12px;
  opacity: 0.9;
}
.bk-pkg {
  margin-bottom: 12px;
  padding: 10px 14px;
  border: 1px solid var(--border-color, #e4e7ed);
  border-radius: 6px;
}
.bk-pkg-title {
  font-weight: 600;
  font-size: 14px;
  margin-bottom: 4px;
  word-break: break-all;
}
.bk-pkg-line {
  color: var(--text-secondary);
  font-size: 12px;
  line-height: 1.7;
}
.bk-mode-title {
  font-size: 13px;
  font-weight: 600;
  margin-bottom: 8px;
}
.bk-radios {
  display: flex;
  flex-direction: column;
  align-items: flex-start;
  gap: 10px;
}
.bk-radio {
  height: auto;
  align-items: flex-start;
  white-space: normal;
}
.bk-radio-desc {
  display: block;
  margin-top: 2px;
  color: var(--text-secondary);
  font-size: 12px;
  font-weight: 400;
  line-height: 1.6;
}
</style>
