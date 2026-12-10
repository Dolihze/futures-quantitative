import { defineStore } from 'pinia'
import { ref, computed } from 'vue'
import { notify } from '@/utils/notify'
import { saveUrlAs } from '@/utils/saveFile'
import { startBackupExport, startBackupImport, getBackupTask } from '@/api/backup'

/**
 * 数据备份与迁移 - 导出 / 导入任务的状态。
 *
 * 为什么放在 store 而不是 BackupPanel 组件里：导出 / 导入要几十秒到几分钟，期间用户可能关掉对话框、
 * 切到别的标签页或页面。组件销毁后组件内的状态和轮询都会丢，回来就看不到进度；放在 store 里，
 * 轮询的生命周期跟对话框 / 页面无关，再次打开对话框直接显示最新进度（做法同 stores/depthImport.js）。
 * 应用被整体刷新 / 重启后 store 也会清空，此时 restore() 向后端要「最近运行中的任务」来恢复
 * （导出 / 导入都在后端线程里跑，不受前端影响）。
 *
 * 导出和导入共用后端的一张任务表，同一时刻只会有一个任务在跑（后端 409 保证），所以这里也只有一份 kind / 进度。
 */

const POLL_INTERVAL = 500
const sleep = (ms) => new Promise((resolve) => setTimeout(resolve, ms))

const friendlyMessage = (msg) => {
  if (!msg) return ''
  if (/Invalid array length|out of memory|Array buffer allocation failed/i.test(msg)) {
    return '文件太大，内存不足，无法完成保存'
  }
  if (/Network Error/i.test(msg)) return '网络错误，请检查网络连接'
  if (/timeout/i.test(msg)) return '请求超时，请稍后重试'
  return msg
}
/** @param {any} e @param {string} fallback */
const errText = (e, fallback) => e?.response?.data?.message || friendlyMessage(
  typeof e === 'string' ? e : e?.message
) || fallback

const percentOf = (t) => (t.total ? Math.min(99, Math.round((t.done / t.total) * 100)) : 0)

export const useBackupTaskStore = defineStore('backupTask', () => {
  // 'export' | 'import' | ''（空闲）；busy 为 true 时表示该类任务正在进行（含导出完成后的「保存文件」阶段）
  const kind = ref(/** @type {'export' | 'import' | ''} */ (''))
  const busy = ref(false)
  const percent = ref(0)
  const text = ref('')
  // 每次任务结束（无论成败）自增，页面据此刷新导入记录 / 数据量统计
  const finishedSeq = ref(0)
  // 每次导入成功自增，页面据此刷新复盘文件 / 行情列表
  const importedSeq = ref(0)
  // 导出成功保存后自增，导出对话框据此自动关闭
  const exportSavedSeq = ref(0)

  const exporting = computed(() => busy.value && kind.value === 'export')
  const importing = computed(() => busy.value && kind.value === 'import')

  let polling = false

  /** 轮询任务直到结束；同一时刻只会有一个轮询在跑。返回结束时的任务（轮询被放弃时返回 null）。 */
  async function waitTask(id, onTick) {
    let failures = 0
    for (;;) {
      let t
      try {
        t = (await getBackupTask(id)).task
        failures = 0
      } catch (e) {
        // 偶发网络错误容忍几次；任务不存在（后端重启）直接失败
        if (e?.response?.status === 404 || ++failures >= 5) throw e
        await sleep(POLL_INTERVAL)
        continue
      }
      onTick(t)
      if (t.status !== 'running') return t
      await sleep(POLL_INTERVAL)
    }
  }

  function begin(k, initialText) {
    kind.value = k
    busy.value = true
    percent.value = 0
    text.value = initialText
  }

  function end() {
    busy.value = false
    finishedSeq.value++
  }

  /**
   * 开始导出：后台打包 -> 完成后弹「另存为」保存。返回的 Promise 在整个流程结束后 resolve（出错不 reject）。
   * 可以不 await，关闭对话框 / 离开页面不影响执行。
   * @param {boolean} includeDepth
   * @param {boolean} [includeLhb] 是否带上龙虎榜数据（默认带上）
   * @param {boolean} [includeReview] 是否带上历史交易记录（默认带上）
   */
  async function startExport(includeDepth, includeLhb = true, includeReview = true) {
    if (busy.value || polling) return
    polling = true
    begin('export', '正在打包...')
    try {
      const started = await startBackupExport(includeDepth, includeLhb, includeReview)
      const task = await waitTask(started.taskId, (t) => {
        percent.value = percentOf(t)
        text.value = t.current ? `正在打包：${t.current}` : '正在打包...'
      })
      if (task.status !== 'done') throw new Error(task.message || '导出失败')
      await saveExported(started.taskId, started.fileName)
    } catch (e) {
      notify.error(errText(e, '导出失败'))
    } finally {
      polling = false
      end()
    }
  }

  /** 导出任务完成后保存文件：弹原生「另存为」，由桌面端从后端流式下载写盘。取消保存时不报错。 */
  async function saveExported(taskId, fileName) {
    text.value = '正在保存文件...'
    percent.value = 100
    // 导出包可能有几个 GB：不能先下载成 Blob 再转数组交给桌面端写盘（会报 Invalid array length），
    // 改为由桌面端直接从后端流式下载到所选路径
    const saved = await saveUrlAs(
      `/api/backup/download?id=${encodeURIComponent(taskId)}`,
      fileName,
      { name: '数据导出包', extensions: ['zip'] }
    )
    if (saved) {
      notify.success(`已导出，保存到：${saved}`, { title: '导出完成', duration: 6000 })
      exportSavedSeq.value++      // 导出完成：对话框（若还开着）据此关闭，结果用右上角通知提示
    } else {
      notify.info('已取消保存')    // 取消保存：对话框留着，可以改选内容或重新导出
    }
  }

  /**
   * 开始导入（预检已通过的包）。后端接受任务后立即 resolve 出 true，
   * 之后的轮询在 store 内继续，结果用右上角通知提示。
   * 启动失败（如 409 已有任务）时返回 false，错误已用通知提示。
   * @param {string} uploadId
   * @param {'merge' | 'replace'} mode
   * @returns {Promise<boolean>} 任务是否已被后端接受
   */
  async function startImport(uploadId, mode) {
    if (busy.value || polling) return false
    polling = true
    begin('import', '正在导入...')
    let started
    try {
      started = await startBackupImport(uploadId, mode)
    } catch (e) {
      notify.error(errText(e, '导入失败'))
      polling = false
      end()
      return false
    }
    // 轮询在后台继续，不阻塞调用方（调用方拿到 true 就可以关对话框）
    followImport(started.taskId)
    return true
  }

  async function followImport(taskId) {
    try {
      const task = await waitTask(taskId, (t) => {
        percent.value = percentOf(t)
        text.value = t.current ? `正在导入：${t.current}` : '正在导入...'
      })
      notifyImportResult(task)
    } catch (e) {
      notify.error(errText(e, '导入失败'))
    } finally {
      polling = false
      end()
    }
  }

  function notifyImportResult(task, fallbackText = '导入完成') {
    if (task.status !== 'done') {
      notify.error(task.message || '导入失败')
      return
    }
    notify.success(task.result?.summary || fallbackText, { title: '导入完成', duration: 6000 })
    importedSeq.value++
  }

  /**
   * 页面（重新）进入时调用：
   * - store 里本来就有进行中的任务（切页面回来）：什么也不用做，轮询还在跑；
   * - 否则问后端有没有运行中的任务（应用被刷新 / 重新打开）：有就接管轮询并显示进度。
   * 只恢复「运行中」的任务，已结束的旧任务不再展示。
   * 恢复的导出任务完成后无法自动保存文件（另存为需要用户操作），提示用户重新点「导出备份」。
   */
  async function restore() {
    if (busy.value || polling) return
    let t
    try {
      t = (await getBackupTask())?.task
    } catch {
      return   // 没有任务（404 + noTask）或后端暂时不可用：保持空闲状态
    }
    if (!t || t.status !== 'running' || busy.value || polling) return
    polling = true
    const isExport = t.kind === 'export'
    begin(isExport ? 'export' : 'import', isExport ? '后台仍在导出，请稍候...' : '后台仍在导入，请稍候...')
    percent.value = percentOf(t)
    try {
      const done = await waitTask(t.id, (x) => {
        percent.value = percentOf(x)
        const label = isExport ? '正在打包' : '正在导入'
        text.value = x.current ? `${label}：${x.current}` : `${label}...`
      })
      if (isExport) {
        if (done.status === 'done') notify.success('后台导出已完成，请重新点「导出备份」保存文件')
        else notify.error(done.message || '导出失败')
      } else {
        notifyImportResult(done, '后台导入已完成')
      }
    } catch (e) {
      notify.error(errText(e, isExport ? '导出失败' : '导入失败'))
    } finally {
      polling = false
      end()
    }
  }

  return {
    kind, busy, percent, text, exporting, importing,
    finishedSeq, importedSeq, exportSavedSeq,
    startExport, startImport, restore
  }
})
