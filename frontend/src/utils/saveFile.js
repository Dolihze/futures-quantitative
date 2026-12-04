import { isTauri } from '@/utils/backend'

/**
 * 把 Blob 保存成本地文件。
 *  - 桌面端（Tauri）：WebView2 的 <a download> 会静默存进系统「下载」文件夹，用户找不到，
 *    所以改用原生「另存为」对话框，再让 Rust 的 save_file 命令写盘。
 *  - 浏览器（vite dev）：走 <a download>。
 * @param {Blob} blob
 * @param {string} filename 默认文件名
 * @param {{ name: string, extensions: string[] }} filter 另存为对话框的类型过滤
 * @returns {Promise<string | null>} 桌面端返回保存路径；浏览器返回文件名；用户取消返回 null
 */
export async function saveBlobAs(blob, filename, filter) {
  if (isTauri()) {
    const { core } = /** @type {NonNullable<Window['__TAURI__']>} */ (window.__TAURI__)
    const path = await core.invoke('plugin:dialog|save', {
      options: { defaultPath: filename, filters: [filter] }
    })
    if (!path) return null
    const data = Array.from(new Uint8Array(await blob.arrayBuffer()))
    await core.invoke('save_file', { path, data })
    return path
  }

  const url = URL.createObjectURL(blob)
  const a = document.createElement('a')
  a.href = url
  a.download = filename
  document.body.appendChild(a)
  a.click()
  a.remove()
  setTimeout(() => URL.revokeObjectURL(url), 10000)
  return filename
}

/**
 * 把后端的一个下载地址直接保存成本地文件，用于体积很大的文件（如带行情的导出包，可达数 GB）。
 *  - 桌面端（Tauri）：弹出原生「另存为」，由 Rust 直接从本机后端流式下载写盘，不经过 JS 内存。
 *    （saveBlobAs 要把整个 Blob 转成数组再走 IPC，文件一大就会报 Invalid array length）
 *  - 浏览器（vite dev）：走 <a download>，由浏览器自己流式下载。
 * @param {string} urlPath 后端相对地址，如 /api/backup/download?id=xxx
 * @param {string} filename 默认文件名
 * @param {{ name: string, extensions: string[] }} filter 另存为对话框的类型过滤
 * @returns {Promise<string | null>} 桌面端返回保存路径；浏览器返回文件名；用户取消返回 null
 */
export async function saveUrlAs(urlPath, filename, filter) {
  if (isTauri()) {
    const { core } = /** @type {NonNullable<Window['__TAURI__']>} */ (window.__TAURI__)
    const path = await core.invoke('plugin:dialog|save', {
      options: { defaultPath: filename, filters: [filter] }
    })
    if (!path) return null
    await core.invoke('download_to_file', { urlPath, path })
    return path
  }

  const a = document.createElement('a')
  a.href = urlPath
  a.download = filename
  document.body.appendChild(a)
  a.click()
  a.remove()
  return filename
}

/** 形如 20261201_213045 的本地时间戳，用于导出文件名 */
export function timestampForFilename(d = new Date()) {
  const p = (n) => String(n).padStart(2, '0')
  return `${d.getFullYear()}${p(d.getMonth() + 1)}${p(d.getDate())}_${p(d.getHours())}${p(d.getMinutes())}${p(d.getSeconds())}`
}
