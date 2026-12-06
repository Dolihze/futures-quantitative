/**
 * 龙虎榜（席位持仓排名）历史数据：导入 CSV、台账、删除。
 * 全部 silent：失败由调用方在界面里自己展示，不弹全局提示。
 */
import { http } from '@/utils/request'

/**
 * 上传一份龙虎榜 CSV。整份校验通过才入库；已导入过 / 数据重叠时 409 + exists，overwrite=true 覆盖。
 * @param {File} file
 * @param {boolean} [overwrite]
 * @param {(percent: number) => void} [onProgress] 上传进度 0-100
 * @returns {Promise<import('./types').LhbSeatImportResult>}
 */
export function uploadLhbSeatFile(file, overwrite = false, onProgress) {
  const form = new FormData()
  form.append('file', file)
  if (overwrite) form.append('overwrite', '1')
  return http({
    url: '/api/lhb-seat/upload',
    method: 'post',
    data: form,
    timeout: 600000,
    silent: true,
    onUploadProgress: (e) => {
      if (onProgress && e.total) onProgress(Math.round((e.loaded / e.total) * 100))
    }
  })
}

/** 台账：按品种汇总 + 导入记录 + 总行数 / 占用空间 */
/** @returns {Promise<import('./types').LhbSeatSummary>} */
export function getLhbSeatSummary() {
  return http({ url: '/api/lhb-seat/summary', method: 'get', silent: true })
}

/**
 * 某品种名下的合约明细
 * @param {string} product
 * @param {string} [exchange]
 * @returns {Promise<import('./types').LhbSeatContracts>}
 */
export function getLhbSeatContracts(product, exchange) {
  return http({ url: '/api/lhb-seat/contracts', method: 'get', params: { product, ...(exchange ? { exchange } : {}) }, silent: true })
}

/**
 * 深度行情「龙虎榜」：某个交易日的席位持仓排名（同时返回可选的交易日 / 品种）
 * @param {{ date?: string, product?: string }} [params] date 缺省 = 最新交易日；product 缺省 = 全部品种
 * @returns {Promise<import('./types').LhbSeatRanking>}
 */
export function getLhbSeatRanking(params = {}) {
  return http({
    url: '/api/lhb-seat/ranking',
    method: 'get',
    params: {
      ...(params.date ? { date: params.date } : {}),
      ...(params.product ? { product: params.product } : {})
    },
    silent: true
  })
}

/**
 * 删除一个品种的全部龙虎榜数据
 * @param {string} product
 * @param {string} [exchange]
 * @returns {Promise<import('./types').ApiResult & { deleted?: number }>}
 */
export function deleteLhbSeatProduct(product, exchange) {
  return http({ url: '/api/lhb-seat/products', method: 'delete', data: { product, exchange }, silent: true })
}

/**
 * 删除一条导入记录（只删登记，不删数据）
 * @param {string} name
 * @returns {Promise<import('./types').ApiResult & { name?: string }>}
 */
export function deleteLhbSeatFile(name) {
  return http({ url: '/api/lhb-seat/files', method: 'delete', data: { name }, silent: true })
}
