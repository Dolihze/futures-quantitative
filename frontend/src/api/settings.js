/**
 * 用户设置接口：自选合约、交易确认 / 止损保护设置等，存在后端数据库（不再依赖浏览器 localStorage）。
 * silent：由调用方自己决定失败时怎么降级，避免每次保存失败都弹全局提示。
 * @typedef {import('./types').ApiResult} ApiResult
 */
import { http } from '@/utils/request'

export const SETTING_DEPTH_WATCHLIST = 'depth.watchlist'
export const SETTING_TRADING = 'trading.settings'
export const SETTING_BACKTEST_FAVORITES = 'backtest.favorites'

// 读取一个设置。从未保存过：exists=false、value=null（调用方据此决定是否迁移旧版 localStorage 里的值）
/**
 * @param {string} key
 * @returns {Promise<ApiResult & { exists: boolean, value: any }>}
 */
export function getSetting(key) {
  return http({ url: `/api/settings/${encodeURIComponent(key)}`, method: 'get', silent: true })
}

// 保存（覆盖）一个设置。后端会校验形状并返回清洗后的值
/**
 * @param {string} key
 * @param {any} value
 * @returns {Promise<ApiResult & { exists: boolean, value: any }>}
 */
export function putSetting(key, value) {
  return http({ url: `/api/settings/${encodeURIComponent(key)}`, method: 'put', data: { value }, silent: true })
}
