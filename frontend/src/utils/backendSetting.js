/**
 * 把一个「用户设置」同步到后端数据库，并兼容旧版只存在 localStorage 的数据。
 *
 * 为什么不直接只用后端：页面要同步拿到初始值（不能让界面空等一次网络请求），而后端在启动初期、
 * 或出故障时可能暂时不可用。所以策略是：
 *   1. 先用 localStorage 里的值同步初始化（调用方自己读，传入 initial）；
 *   2. 异步问后端：
 *        - 后端已有值  -> 以后端为准（这才是权威数据，清理 WebView 数据也不会丢）；
 *        - 后端没有    -> 把当前本地值上传，完成一次性迁移；
 *        - 请求失败    -> 谁都不覆盖，继续用本地值（绝不能用默认值去冲掉后端已保存的设置）；
 *   3. 同步完成之前不往后端写，避免页面刚打开的默认值覆盖用户已保存的设置；
 *   4. 之后每次修改：先写 localStorage（后端不可用时的降级），再防抖写后端。
 *
 * 用法：
 *   const sync = createBackendSetting({
 *     key: 'depth.watchlist',
 *     readLocal: () => ...,               // 同步读本地旧值，没有返回 undefined
 *     writeLocal: (v) => ...,             // 同步写本地
 *     apply: (v) => { ... },              // 后端值到达时，用它更新页面状态（v 已是后端校验清洗过的）
 *     snapshot: () => ...,                // 取当前页面状态（要上传 / 保存的值）
 *     onSaveError: (e) => ...,            // 可选：后端拒绝（如校验失败）或写失败
 *   })
 *   await sync.start()                    // 页面挂载时调用一次
 *   sync.save()                           // 页面状态变化时调用
 *   sync.dispose()                        // 页面卸载时调用：立刻把还没发出的修改发出去
 */
import { getSetting, putSetting } from '@/api/settings'

const SAVE_DEBOUNCE_MS = 400

/**
 * @template T
 * @param {{
 *   key: string,
 *   readLocal: () => T | undefined,
 *   writeLocal: (value: T) => void,
 *   apply: (value: T) => void,
 *   snapshot: () => T,
 *   onSaveError?: (error: any) => void,
 * }} options
 */
export function createBackendSetting({ key, readLocal, writeLocal, apply, snapshot, onSaveError }) {
  let synced = false          // 已和后端对过账：此后的修改才允许写后端
  let timer = null
  let disposed = false

  const push = async () => {
    timer = null
    if (!synced) return
    try {
      const res = await putSetting(key, snapshot())
      if (!res?.success) onSaveError?.(res)
    } catch (e) {
      onSaveError?.(e)
    }
  }

  return {
    /** 是否已完成与后端的对账（测试 / 调试用） */
    get synced() {
      return synced
    },

    /** 页面挂载时调用一次：与后端对账。任何失败都只是继续用本地值，不抛出。 */
    async start() {
      try {
        const res = await getSetting(key)
        if (disposed) return
        if (!res?.success) return                  // 后端异常：不对账，不写后端
        if (res.exists) {
          apply(res.value)                         // 后端有：以后端为准
          writeLocal(res.value)                    // 本地副本跟上，后端不可用时降级读到的也是最新的
        } else if (readLocal() !== undefined) {
          // 后端没有、本地有旧值：一次性迁移上去（失败不影响使用，下次打开还会再试）
          const put = await putSetting(key, snapshot())
          if (!put?.success) return
        }
        // 后端没有、本地也没有：保持默认，不写入（没改过设置就没必要占一条记录）
        synced = true
      } catch (e) {
        // 后端暂时不可达：继续用本地值，synced 保持 false，不会用默认值覆盖后端
      }
    },

    /** 页面状态变化时调用：写本地并防抖写后端。 */
    save() {
      try {
        writeLocal(snapshot())
      } catch (e) {
        // 本地存储不可用：忽略
      }
      if (!synced) return
      if (timer) clearTimeout(timer)
      timer = setTimeout(push, SAVE_DEBOUNCE_MS)
    },

    /** 页面被 KeepAlive 缓存（离开但不销毁）：还没发出的修改立刻发出，但保持可用，重新进入后继续同步。 */
    flush() {
      if (timer) {
        clearTimeout(timer)
        push()
      }
    },

    /** 页面卸载：还没发出的修改立刻发出，避免快速切页导致丢失。 */
    dispose() {
      disposed = true
      if (timer) {
        clearTimeout(timer)
        push()
      }
    },
  }
}
