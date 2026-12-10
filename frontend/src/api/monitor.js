/**
 * 量化监控（跟单）接口：登录被监控账号（只读）+ 跟单引擎启停 / 状态 / 记录。
 * 全部 silent：由页面自己展示失败原因，避免全局 toast 与页面提示重复。
 * @typedef {import('./types').ApiResult} ApiResult
 */
import { http } from '@/utils/request'

// 登录被监控账号（CTP 登录最长约 25 秒）
/**
 * @param {import('./types').LoginPayload} data
 * @returns {Promise<import('./types').LoginResult>}
 */
export function monitorLogin(data) {
  return http({ url: '/api/monitor/login', method: 'post', data, timeout: 45000, silent: true })
}

// 读取「记住账号密码」保存的被监控账号，用于表单预填：
// { saved, broker, username, password, accounts: [{ broker, username, password }, ...] }
// accounts 是全部已保存账号（最近登录的在前），页面按期货公司筛选
/** @returns {Promise<import('./types').SavedCredentials>} */
export function getMonitorCredentials() {
  return http({ url: '/api/monitor/credentials', method: 'get', silent: true })
}

// 删除被监控账号「记住账号密码」里某个期货公司下的某个账号（其它账号保留）
/**
 * @param {string} broker
 * @param {string} username
 * @returns {Promise<ApiResult>}
 */
export function deleteMonitorCredential(broker, username) {
  return http({ url: '/api/monitor/credentials', method: 'delete', data: { broker, username }, silent: true })
}

/** @returns {Promise<ApiResult>} */
export function monitorLogout() {
  return http({ url: '/api/monitor/logout', method: 'post', silent: true })
}

// 被监控账号的权益与持仓
/** @returns {Promise<ApiResult & { data?: any }>} */
export function getMonitorAccount() {
  return http({ url: '/api/monitor/account', method: 'get', silent: true })
}

// 跟单引擎状态（运行 / 暂停 / 配置 / 连接 / 权益）
/** @returns {Promise<ApiResult & { data?: any }>} */
export function getMonitorStatus() {
  return http({ url: '/api/monitor/status', method: 'get', silent: true })
}

// 跟单记录 + 运行日志
/** @returns {Promise<ApiResult & { data?: { records: any[], logs: any[] } }>} */
export function getMonitorRecords() {
  return http({ url: '/api/monitor/records', method: 'get', silent: true })
}

// 历史跟单记录（数据库里永久保留的，不只是页面上最近 500 条），分页 + 筛选：
// params: { page, pageSize, start, end, status, keyword }，日期格式 YYYY-MM-DD（含两端）
/**
 * @param {{ page?: number, pageSize?: number, start?: string, end?: string, status?: string, keyword?: string }} params
 * @returns {Promise<ApiResult & { data?: { total: number, records: any[] } }>}
 */
export function getMonitorRecordHistory(params) {
  return http({ url: '/api/monitor/records/history', method: 'get', params, silent: true })
}

// 手动清理历史跟单记录：删除 before（YYYY-MM-DD）之前、不含当天的全部记录
/**
 * @param {string} before
 * @returns {Promise<ApiResult & { data?: { deleted: number } }>}
 */
export function purgeMonitorRecords(before) {
  return http({ url: '/api/monitor/records/purge', method: 'post', data: { before }, silent: true })
}

// 当前交易账号的运行日志有哪些日期可导出（最新在前）：{ success, data: { dates: [{ date, count }] } }
/** @returns {Promise<{ success: boolean, data?: { dates: { date: string, count: number }[] } }>} */
export function getMonitorLogDates() {
  return http({ url: '/api/monitor/logs/dates', method: 'get', silent: true })
}

// 导出运行日志为 Excel：返回 xlsx 二进制（Blob），不是 JSON。
// range（{ start, end }，YYYY-MM-DD，含两端）只导出这段日期；不传导出保留期内的全部日期
/**
 * @param {{ start?: string, end?: string }} [range]
 * @returns {Promise<Blob>}
 */
export function exportMonitorLogs(range) {
  return http({
    url: '/api/monitor/logs/export',
    method: 'get',
    params: range,
    responseType: 'blob',
    silent: true
  })
}

/**
 * @param {Record<string, any>} config
 * @returns {Promise<ApiResult>}
 */
export function startCopy(config) {
  return http({ url: '/api/monitor/start', method: 'post', data: { config }, silent: true })
}

// 停止跟单：不再处理新的对方成交
/** @returns {Promise<ApiResult>} */
export function stopCopy() {
  return http({ url: '/api/monitor/stop', method: 'post', silent: true })
}

/**
 * @param {Record<string, any>} config
 * @returns {Promise<ApiResult>}
 */
export function updateCopyConfig(config) {
  return http({ url: '/api/monitor/config', method: 'post', data: { config }, silent: true })
}

// 只保存配置到本地（不启动跟单），下次打开软件时恢复
/**
 * @param {Record<string, any>} config
 * @returns {Promise<ApiResult>}
 */
export function saveCopyConfig(config) {
  return http({ url: '/api/monitor/config/save', method: 'post', data: { config }, silent: true })
}

// 人工解除断连造成的自动暂停
/** @returns {Promise<ApiResult>} */
export function resumeCopy() {
  return http({ url: '/api/monitor/resume', method: 'post', silent: true })
}

// 异常提醒（短信 + 外部心跳）配置。AccessKey Secret 不会回传，只有 secret_set 表示是否已设置
/** @returns {Promise<ApiResult & { data?: Record<string, any> }>} */
export function getNotifyConfig() {
  return http({ url: '/api/monitor/notify', method: 'get', silent: true })
}

// secret：不传 = 不修改已保存的密钥；传空串 = 清除；其它 = 设置新密钥
/**
 * @param {Record<string, any>} config
 * @param {string} [secret]
 * @returns {Promise<ApiResult & { data?: Record<string, any> }>}
 */
export function saveNotifyConfig(config, secret) {
  const data = secret === undefined ? { config } : { config, secret }
  return http({ url: '/api/monitor/notify', method: 'post', data, silent: true })
}

// 发一条测试短信并测一次心跳地址（读的是已保存的配置，所以要先保存再测）
/** @returns {Promise<ApiResult & { heartbeat?: boolean | null }>} */
export function testNotify() {
  return http({ url: '/api/monitor/notify/test', method: 'post', timeout: 30000, silent: true })
}
