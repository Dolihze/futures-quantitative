/**
 * 数据整体导出 / 导入接口（换电脑、备份、初始化）。
 * 导出和导入都在后端后台执行：接口立即返回 taskId，用 getBackupTask 轮询进度。
 * 全部 silent：失败由调用方在界面里自己展示，不弹全局提示。
 * @typedef {import('./types').ApiResult} ApiResult
 *
 * @typedef {Object} BackupTask
 * @property {string} id
 * @property {'export' | 'import'} kind
 * @property {'running' | 'done' | 'error'} status
 * @property {number} done
 * @property {number} total
 * @property {string} current
 * @property {string} message
 * @property {string} [fileName] 导出任务：建议的文件名
 * @property {any} [result]
 *
 * @typedef {Object} BackupEstimate
 * @property {{ name: string, label: string, size: number }[]} databases
 * @property {{ count: number, size: number }} reviewFiles
 * @property {{ count: number, size: number }} depthFiles
 * @property {{ name: string, reason: string }[]} excluded
 *
 * @typedef {Object} BackupInspect
 * @property {string} uploadId
 * @property {string} fileName
 * @property {{ exportedAt: string, appVersion: string, includesDepth: boolean, excluded: Record<string, string> }} manifest
 * @property {{ count: number, overlap: number }} reviewFiles
 * @property {{ count: number }} depthFiles
 * @property {boolean} running 本机跟单是否正在运行（运行中不能导入）
 */
import { http } from '@/utils/request'

/** 导出前的概况：各类数据的数量和大小。
 * @returns {Promise<ApiResult & BackupEstimate>} */
export function getBackupEstimate() {
  return http({ url: '/api/backup/estimate', method: 'get', silent: true })
}

/** 启动后台导出。
 * @param {boolean} includeDepth 是否带上行情数据（体积大）
 * @returns {Promise<ApiResult & { taskId: string, fileName: string }>} */
export function startBackupExport(includeDepth) {
  return http({ url: '/api/backup/export', method: 'post', data: { includeDepth }, silent: true })
}

/** 任务进度；不传 id 取最近的任务（页面重新进入时恢复进度），没有任务返回 404 + noTask。
 * @param {string} [id]
 * @returns {Promise<ApiResult & { task: BackupTask }>} */
export function getBackupTask(id) {
  return http({ url: '/api/backup/task', method: 'get', params: id ? { id } : {}, silent: true })
}

/** 下载导出任务生成的 zip（二进制）。
 * @param {string} id
 * @param {(percent: number) => void} [onProgress]
 * @returns {Promise<Blob>} */
export function downloadBackup(id, onProgress) {
  return http({
    url: '/api/backup/download',
    method: 'get',
    params: { id },
    responseType: 'blob',
    timeout: 3600000,
    silent: true,
    onDownloadProgress: (e) => {
      if (onProgress && e.total) onProgress(Math.round((e.loaded / e.total) * 100))
    }
  })
}

/** 上传导出包并预检（只校验，不改任何数据）。
 * @param {File} file
 * @param {(percent: number) => void} [onProgress] 上传进度 0-100
 * @returns {Promise<ApiResult & BackupInspect>} */
export function inspectBackup(file, onProgress) {
  const form = new FormData()
  form.append('file', file)
  return http({
    url: '/api/backup/inspect',
    method: 'post',
    data: form,
    timeout: 3600000,
    silent: true,
    onUploadProgress: (e) => {
      if (onProgress && e.total) onProgress(Math.round((e.loaded / e.total) * 100))
    }
  })
}

/** 用预检过的包正式导入。
 * @param {string} uploadId
 * @param {'merge' | 'replace'} mode merge 合并（两边都保留，重复的以导出包为准）/ replace 覆盖（数据库以导出包为准）
 * @returns {Promise<ApiResult & { taskId: string }>} */
export function startBackupImport(uploadId, mode) {
  return http({ url: '/api/backup/import', method: 'post', data: { uploadId, mode }, silent: true })
}

/** 预检后取消：删掉服务器上暂存的包。
 * @param {string} uploadId */
export function cancelBackupUpload(uploadId) {
  return http({ url: '/api/backup/upload', method: 'delete', params: { id: uploadId }, silent: true })
}
