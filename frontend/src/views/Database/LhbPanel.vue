<template>
  <div class="db-content">
    <!-- 导入对话框：选 CSV（可多个）-> 开始导入 -->
    <el-dialog v-model="importVisible" title="导入龙虎榜" width="520px" class="db-import-dialog"
               append-to-body :close-on-click-modal="!importing" :close-on-press-escape="!importing"
               @closed="onDialogClosed">
      <div class="db-single lhb-single">
        <el-upload
          ref="uploadRef"
          drag
          multiple
          :auto-upload="false"
          :show-file-list="false"
          accept=".csv"
          :disabled="importing"
          :on-change="handleFileChange"
          class="db-upload"
        >
          <div class="db-upload-text">
            <div class="db-upload-main">拖拽龙虎榜 CSV 到此处，或 <em>点击选择</em>（可一次选多个）</div>
            <div class="db-upload-tip">
              支持 .csv（UTF-8 / GBK），单个 200MB 以内。表头必须包含：交易日期、交易所、品种代码、合约代码、席位、是否汇总、数据粒度、
              多头持仓、多头变动、空头持仓、空头变动、净持仓。整份文件校验通过才会入库，有问题的行会提示行号和原因。
            </div>
          </div>
        </el-upload>

        <div v-if="tasks.length" class="db-tasks">
          <div v-for="t in tasks" :key="t.id" class="db-task" :class="t.status">
            <div class="db-task-line">
              <span class="task-icon">{{ taskIcon(t.status) }}</span>
              <span class="task-name" :title="t.name">{{ t.name }}</span>
              <span class="task-size">{{ formatSize(t.size) }}</span>
              <span class="task-msg" :title="t.message">{{ firstLine(t.message) }}</span>
              <a v-if="t.status === 'pending' && !importing" class="task-remove" title="移除" @click="removeTask(t.id)">✕</a>
            </div>
            <pre v-if="t.status === 'error' && t.message.includes('\n')" class="lhb-task-detail">{{ t.message }}</pre>
            <el-progress v-if="t.status === 'running'" :percentage="t.percent" :stroke-width="6"
                         :show-text="false" :indeterminate="t.percent >= 100" :duration="2" class="task-progress" />
          </div>
        </div>
      </div>

      <template #footer>
        <span v-if="tasks.length" class="db-dialog-hint">{{ summaryText }}</span>
        <el-button :disabled="importing" @click="importVisible = false">{{ doneCount ? '关闭' : '取消' }}</el-button>
        <el-button v-if="doneCount" :disabled="importing" @click="clearDone">清空列表</el-button>
        <el-button type="primary" :loading="importing" :disabled="!pendingCount" @click="startImport">
          {{ importing ? '导入中...' : `开始导入${pendingCount ? `（${pendingCount}）` : ''}` }}
        </el-button>
      </template>
    </el-dialog>

    <!-- 品种台账 -->
    <div class="db-panel">
      <div class="db-panel-head">
        <span>已导入的品种（{{ products.length }}）· 导入文件（{{ files.length }}）</span>
        <span v-if="products.length" class="db-total">
          共 {{ totalRows.toLocaleString() }} 行席位数据 · 占用 {{ formatSize(size) }}
        </span>
        <el-button size="small" type="primary" plain @click="importVisible = true">导入龙虎榜</el-button>
      </div>
      <div v-if="products.length" class="db-ledger-tip">
        这里是龙虎榜库的台账：导入的 CSV 解析后存进数据库，原始 CSV 不再保留。展开品种可以看到每个合约的数据范围；
        同名文件、或「品种 x 交易日」已有数据时，重复导入会提示是否覆盖。
        这份数据是手动导入的、无法重新获取，建议定期在「数据备份与迁移」里导出备份。
      </div>

      <div v-if="!products.length" class="db-empty">
        {{ loading ? '加载中...' : '还没有数据。点击右上角「导入龙虎榜」导入席位持仓排名 CSV。' }}
      </div>

      <div v-else class="db-table">
        <div class="db-row lhb-row db-row-head">
          <span class="c-symbol">品种 / 合约</span>
          <span class="c-num">交易所</span>
          <span class="c-num">席位数</span>
          <span class="c-num">交易日</span>
          <span class="c-num">数据行数</span>
          <span class="c-range">日期范围</span>
          <span class="c-op">操作</span>
        </div>

        <template v-for="p in productRows" :key="p.key">
          <div class="db-row lhb-row db-row-item db-row-product" :class="{ open: expandedKey === p.key }" @click="toggle(p)">
            <span class="c-symbol">
              <i class="arrow">{{ expandedKey === p.key ? '▾' : '▸' }}</i>
              <b>{{ p.product }}</b>
              <small v-if="p.label">{{ p.label }}</small>
              <em class="product-count">{{ p.contractCount }} 个合约</em>
            </span>
            <span class="c-num lhb-exchange">{{ p.exchange }}</span>
            <span class="c-num">{{ p.seatCount.toLocaleString() }}</span>
            <span class="c-num">{{ p.days }}</span>
            <span class="c-num">{{ p.rows.toLocaleString() }}</span>
            <span class="c-range">{{ p.start }} ~ {{ p.end }}</span>
            <span class="c-op">
              <a class="op-link danger" @click.stop="removeProduct(p)">删除</a>
            </span>
          </div>

          <template v-if="expandedKey === p.key">
            <div v-if="detailLoading" class="db-row lhb-row db-row-contract"><span class="c-symbol"><small>加载中...</small></span></div>
            <div v-for="c in details" :key="c.contract" class="db-row lhb-row db-row-contract lhb-contract">
              <span class="c-symbol">
                <b>{{ c.contract || '（品种级汇总）' }}</b>
              </span>
              <span class="c-num"></span>
              <span class="c-num"></span>
              <span class="c-num">{{ c.days }}</span>
              <span class="c-num">{{ c.rows.toLocaleString() }}</span>
              <span class="c-range">{{ c.start }} ~ {{ c.end }}</span>
              <span class="c-op"></span>
            </div>
          </template>
        </template>
      </div>
    </div>

    <!-- 导入记录 -->
    <div v-if="files.length" class="db-panel lhb-files-panel">
      <div class="db-panel-head"><span>导入记录（{{ files.length }}）</span></div>
      <div class="db-files flat lhb-files">
        <div v-for="f in files" :key="f.name" class="db-file lhb-file">
          <span class="f-name" :title="f.name">📄 {{ f.name }}</span>
          <span class="f-days">{{ f.start }} ~ {{ f.end }}（{{ f.days }} 天）</span>
          <span class="f-num">{{ f.rows.toLocaleString() }} 行</span>
          <span class="f-src" :title="f.products.join('、')">{{ f.products.join('、') }}</span>
          <span class="f-time">{{ formatTime(f.importedAt) }}</span>
          <a class="op-link danger" title="只删除这条记录，不删除数据" @click.stop="removeFile(f.name)">删除记录</a>
        </div>
      </div>
    </div>
  </div>
</template>

<script setup>
import { ref, computed, onMounted } from 'vue'
import { ElMessageBox } from 'element-plus'
import { notify } from '@/utils/notify'
import {
  uploadLhbSeatFile, getLhbSeatSummary, getLhbSeatContracts, deleteLhbSeatProduct, deleteLhbSeatFile
} from '@/api/lhb'
import { FUTURES_PRODUCTS } from '@/constants/futuresProducts'

const emit = defineEmits(['changed'])

const PRODUCT_NAMES = Object.fromEntries(FUTURES_PRODUCTS.map((p) => [p.value, p.label]))

const loading = ref(false)
const products = ref(/** @type {import('@/api/types').LhbSeatProduct[]} */ ([]))
const files = ref(/** @type {import('@/api/types').LhbSeatFile[]} */ ([]))
const totalRows = ref(0)
const size = ref(0)

const expandedKey = ref('')
const details = ref(/** @type {import('@/api/types').LhbSeatContract[]} */ ([]))
const detailLoading = ref(false)

const productRows = computed(() => products.value.map((p) => ({
  ...p,
  key: `${p.product}|${p.exchange}`,
  label: PRODUCT_NAMES[p.product.toLowerCase()] || ''
})))

const formatSize = (n) => (n >= 1048576 ? `${(n / 1048576).toFixed(1)} MB` : `${Math.max(1, Math.round(n / 1024))} KB`)
const formatTime = (sec) => {
  const d = new Date(sec * 1000)
  const p = (v) => String(v).padStart(2, '0')
  return `${d.getFullYear()}-${p(d.getMonth() + 1)}-${p(d.getDate())} ${p(d.getHours())}:${p(d.getMinutes())}`
}
const firstLine = (s) => String(s || '').split('\n')[0]

function errorText(error, fallback) {
  const data = error?.response?.data
  if (data?.message) return data.message
  if (error?.code === 'ECONNABORTED') return '请求超时，请稍后重试'
  if (error?.request && !error?.response) return '无法连接后端服务'
  const status = error?.response?.status
  if (status === 404 || status === 405) return `${fallback}：后端不支持这个操作（HTTP ${status}），可能是后端版本过旧，请重启后端`
  if (status) return `${fallback}（HTTP ${status}）`
  return error?.message ? `${fallback}：${error.message}` : fallback
}

async function load() {
  loading.value = true
  try {
    const res = await getLhbSeatSummary()
    products.value = res.products || []
    files.value = res.files || []
    totalRows.value = res.totalRows || 0
    size.value = res.size || 0
    if (expandedKey.value && !productRows.value.some((p) => p.key === expandedKey.value)) {
      expandedKey.value = ''
      details.value = []
    }
  } catch (error) {
    products.value = []
    files.value = []
    notify.error(errorText(error, '读取龙虎榜台账失败'))
  } finally {
    loading.value = false
  }
}

async function toggle(p) {
  if (expandedKey.value === p.key) {
    expandedKey.value = ''
    details.value = []
    return
  }
  expandedKey.value = p.key
  details.value = []
  detailLoading.value = true
  try {
    const res = await getLhbSeatContracts(p.product, p.exchange)
    if (expandedKey.value === p.key) details.value = res.contracts || []
  } catch (error) {
    notify.error(errorText(error, '读取合约明细失败'))
  } finally {
    detailLoading.value = false
  }
}

// ---------- 删除 ----------
async function removeProduct(p) {
  try {
    await ElMessageBox.confirm(
      `确定要删除品种「${p.product}${p.label ? ' ' + p.label : ''}」的龙虎榜数据吗？将删除 ${p.contractCount} 个合约、${p.days} 个交易日、${p.rows.toLocaleString()} 行席位数据。原始 CSV 导入后没有保留，删除后需要重新导入，此操作不可恢复。`,
      '删除品种',
      { confirmButtonText: '删除', cancelButtonText: '取消', type: 'warning' }
    )
  } catch {
    return
  }
  try {
    await deleteLhbSeatProduct(p.product, p.exchange)
    notify.success(`已删除品种 ${p.product}`)
  } catch (error) {
    if (!error?.response?.data?.fileMissing) {
      notify.error(errorText(error, '删除失败'))
      return
    }
  }
  await load()
  emit('changed')
}

async function removeFile(name) {
  try {
    await ElMessageBox.confirm(
      `只删除「${name}」这条导入记录，已入库的数据不会被删除（数据按品种删除）。删除记录后，同名文件可以再次导入而不提示已导入过。`,
      '删除导入记录',
      { confirmButtonText: '删除记录', cancelButtonText: '取消', type: 'warning' }
    )
  } catch {
    return
  }
  try {
    await deleteLhbSeatFile(name)
    notify.success('已删除导入记录')
  } catch (error) {
    if (!error?.response?.data?.fileMissing) {
      notify.error(errorText(error, '删除失败'))
      return
    }
  }
  load()
}

// ---------- 导入：先选文件加入待导入列表 -> 点「开始导入」逐个上传 ----------
// 任务状态：pending 待导入 / running 导入中 / ok / skip / error
const importVisible = ref(false)
const importing = ref(false)
const uploadRef = ref(null)
const tasks = ref([])
let taskSeq = 0

const pendingCount = computed(() => tasks.value.filter((t) => t.status === 'pending').length)
const doneCount = computed(() => tasks.value.filter((t) => ['ok', 'skip', 'error'].includes(t.status)).length)
const summaryText = computed(() => {
  const n = (s) => tasks.value.filter((t) => t.status === s).length
  const parts = [`共 ${tasks.value.length} 个`]
  if (n('pending')) parts.push(`待导入 ${n('pending')}`)
  if (n('running')) parts.push(`导入中 ${n('running')}`)
  if (n('ok')) parts.push(`成功 ${n('ok')}`)
  if (n('skip')) parts.push(`跳过 ${n('skip')}`)
  if (n('error')) parts.push(`失败 ${n('error')}`)
  return parts.join(' · ')
})

const taskIcon = (status) => ({ ok: '✓', error: '✕', skip: '–', running: '…', pending: '○' }[status] || '…')

function handleFileChange(uploadFile) {
  const file = uploadFile.raw
  if (!file) return
  // 清掉组件内部列表和原生 input，否则再选同一个文件不会触发 change
  uploadRef.value?.clearFiles()
  const nativeInput = /** @type {HTMLInputElement | null} */ (document.querySelector('.lhb-single .db-upload input[type=file]'))
  if (nativeInput) nativeInput.value = ''
  if (tasks.value.some((t) => t.status === 'pending' && t.file?.name === file.name && t.file?.size === file.size)) return
  tasks.value = [...tasks.value, { id: ++taskSeq, name: file.name, size: file.size, file, status: 'pending', percent: 0, message: '待导入' }]
}

const removeTask = (id) => { tasks.value = tasks.value.filter((t) => t.id !== id) }
const clearDone = () => { tasks.value = tasks.value.filter((t) => t.status === 'pending' || t.status === 'running') }

function onDialogClosed() {
  clearDone()
  load()
}

async function startImport() {
  if (importing.value) return
  importing.value = true
  try {
    for (const task of tasks.value.filter((t) => t.status === 'pending')) {
      if (!tasks.value.includes(task)) continue
      await importOne(task.file, task)
    }
  } finally {
    importing.value = false
    await load()
    emit('changed')
  }
}

async function importOne(file, task) {
  const upd = (status, message) => { task.status = status; task.message = message }
  const onProgress = (p) => {
    task.percent = p
    task.message = p >= 100 ? '上传完成，正在校验并入库...' : `上传中 ${p}%`
  }
  task.percent = 0
  upd('running', '上传中 0%')
  try {
    let res
    try {
      res = await uploadLhbSeatFile(file, false, onProgress)
    } catch (error) {
      if (error?.response?.status !== 409 || !error.response.data?.exists) throw error
      try {
        await ElMessageBox.confirm(`${error.response.data.message}\n（本次文件「${file.name}」）`, '数据已导入', {
          confirmButtonText: '覆盖', cancelButtonText: '跳过', type: 'warning'
        })
      } catch {
        upd('skip', '已跳过')
        return
      }
      task.percent = 0
      upd('running', '覆盖导入中...')
      res = await uploadLhbSeatFile(file, true, onProgress)
    }
    upd('ok', `${res.overwritten ? '已覆盖' : '已导入'}：${res.rows.toLocaleString()} 行 · ${res.days} 天 · ${(res.products || []).join('、')}`)
  } catch (error) {
    upd('error', errorText(error, '导入失败'))
  }
}

onMounted(load)
defineExpose({ reload: load })
</script>

<style scoped>
@import '@/styles/Database.css';

.lhb-row {
  grid-template-columns: minmax(180px, 1.4fr) 72px 72px 64px 96px minmax(200px, 1.4fr) 72px;
}

.lhb-exchange {
  color: var(--text-secondary);
}

.lhb-contract {
  height: 34px;
  cursor: default;
}

.lhb-contract:hover {
  background: transparent;
}

.lhb-files-panel {
  flex-shrink: 0;
  max-height: 30vh;
  margin-top: 12px;
  overflow-y: auto;
}

.lhb-file {
  grid-template-columns: minmax(160px, 1.3fr) minmax(210px, 1.3fr) 90px minmax(80px, 1fr) 118px 72px;
}

.lhb-task-detail {
  margin: 4px 0 0 22px;
  padding: 6px 8px;
  white-space: pre-wrap;
  word-break: break-all;
  font-family: inherit;
  font-size: 12px;
  line-height: 1.6;
  color: var(--negative, #f56c6c);
  background: rgba(0, 0, 0, 0.15);
  border-radius: 4px;
}
</style>
