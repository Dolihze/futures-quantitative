import { defineStore } from 'pinia'
import { ref, computed } from 'vue'

/**
 * 「选文件 -> 开始导入 -> 逐个上传」型导入对话框（交易记录、龙虎榜）的任务队列状态。
 *
 * 为什么放在 store 而不是组件里：导入期间用户可能关掉对话框、切到别的标签页或页面。
 * 组件销毁后组件内的状态和导入循环都会丢（龙虎榜在独立子组件里，切标签就销毁）；
 * 放在 store 里，队列和正在进行的上传请求跟页面无关，再次打开对话框直接显示最新进度（做法同 stores/depthImport.js）。
 *
 * 这类导入是「上传即处理」的单个同步请求，后端没有任务表，所以应用整体刷新 / 重启后无法恢复（与 depthImport 上传阶段一致）。
 *
 * 任务状态：pending 待导入 / running 导入中 / ok / skip / error
 *
 * @param {string} id store id
 */
function createUploadQueueStore(id) {
  return defineStore(id, () => {
    const tasks = ref(/** @type {any[]} */ ([]))
    const importing = ref(false)
    // 每个任务成功导入后自增，页面据此刷新台账 / 文件列表
    const changedSeq = ref(0)
    let taskSeq = 0

    const pendingCount = computed(() => tasks.value.filter((t) => t.status === 'pending').length)
    const runningCount = computed(() => tasks.value.filter((t) => t.status === 'running').length)
    const doneCount = computed(() => tasks.value.filter((t) => ['ok', 'skip', 'error'].includes(t.status)).length)

    /** 选文件：只加入待导入列表（同名同大小且还没开始导入的不重复加） */
    function add(file) {
      if (tasks.value.some((t) => t.status === 'pending' && t.file?.name === file.name && t.file?.size === file.size)) return
      tasks.value = [...tasks.value, { id: ++taskSeq, name: file.name, size: file.size, file, status: 'pending', percent: 0, message: '待导入' }]
    }

    function remove(taskId) {
      tasks.value = tasks.value.filter((t) => t.id !== taskId)
    }

    /** 清掉已结束的任务，保留待导入和导入中的 */
    function clearDone() {
      tasks.value = tasks.value.filter((t) => t.status === 'pending' || t.status === 'running')
    }

    /** 对话框关闭后恢复干净状态；导入进行中什么也不做，避免清掉正在跑的任务 */
    function reset() {
      if (importing.value) return
      tasks.value = []
    }

    /**
     * 开始导入：待导入的文件按顺序逐个处理。返回的 Promise 在全部结束后 resolve（单个失败写在任务里，不会 reject），
     * 调用方可以不 await，关闭对话框 / 离开页面不影响执行。
     * @param {(file: File, task: any) => Promise<void>} importOne 处理单个文件（内部更新 task.status / percent / message）
     */
    async function start(importOne) {
      if (importing.value) return
      importing.value = true
      try {
        for (const task of tasks.value.filter((t) => t.status === 'pending')) {
          if (!tasks.value.includes(task)) continue
          await importOne(task.file, task)
        }
      } finally {
        importing.value = false
        changedSeq.value++
      }
    }

    return { tasks, importing, changedSeq, pendingCount, runningCount, doneCount, add, remove, clearDone, reset, start }
  })
}

/** 交易记录导入队列 */
export const useReviewImportStore = createUploadQueueStore('reviewImport')
/** 龙虎榜导入队列 */
export const useLhbImportStore = createUploadQueueStore('lhbImport')
