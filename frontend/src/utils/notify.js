import { ElNotification } from 'element-plus'

/**
 * 全局统一的提示：右上角通知卡片（ElNotification），用来取代顶部横幅式的 ElMessage。
 * 接口与 ElMessage 保持一致：notify.error / warning / success / info(message)，
 * 调用处只需把 `import { ElMessage } from 'element-plus'` 换成 `import { notify } from '@/utils/notify'`。
 *
 * 约定：
 *  - 标题按类型自动生成（失败 / 警告 / 成功 / 提示），正文就是原来的提示文字（含后端返回的 message）。
 *  - 失败和警告停留更久（后端诊断信息可能很长），成功和提示 3 秒。
 *  - 同一类型、同一内容的通知同时只保留一条（连续点击、轮询重试不会堆出一摞重复的卡片）。
 *  - 正文可选中复制，方便把报错贴给别人。
 */

const TITLES = { error: '失败', warning: '警告', success: '成功', info: '提示' }
const DURATIONS = { error: 8000, warning: 6000, success: 3000, info: 3000 }

/** 当前还在显示的通知：key -> 通知句柄，用于去重 */
const alive = new Map()

/**
 * @param {'error' | 'warning' | 'success' | 'info'} type
 * @param {string} message
 * @param {{ title?: string, duration?: number }} [options]
 */
function show(type, message, options = {}) {
  const text = String(message ?? '')
  const key = `${type}|${options.title ?? ''}|${text}`
  alive.get(key)?.close()

  const handle = ElNotification({
    title: options.title ?? TITLES[type],
    message: text,
    type,
    position: 'top-right',
    duration: options.duration ?? DURATIONS[type],
    customClass: 'app-notification',
    onClose: () => {
      if (alive.get(key) === handle) alive.delete(key)
    }
  })
  alive.set(key, handle)
  return handle
}

export const notify = {
  /** @param {string} message @param {{ title?: string, duration?: number }} [options] */
  error: (message, options) => show('error', message, options),
  /** @param {string} message @param {{ title?: string, duration?: number }} [options] */
  warning: (message, options) => show('warning', message, options),
  /** @param {string} message @param {{ title?: string, duration?: number }} [options] */
  success: (message, options) => show('success', message, options),
  /** @param {string} message @param {{ title?: string, duration?: number }} [options] */
  info: (message, options) => show('info', message, options)
}
