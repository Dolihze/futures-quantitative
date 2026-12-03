/**
 * 量化监控页里「量化账号」（即交易账号，实际下单的那个）的数据与操作：
 * 顶部四个指标（账户权益 / 可用资金 / 使用率 / 今日盈亏）、当前持仓（含「平仓」）、当前委托（含「撤单」）。
 * 口径与「下单交易」页完全一致（同样的接口、同样的公式、同样的平仓价与确认逻辑），
 * 区别只是这里的数据全部属于量化账号，不是被监控账号。
 *
 * 数据来源：GET /api/account（资金 + 今日盈亏）、GET /api/positions（持仓，含可平手数 / 最新价 / 浮动盈亏）、
 * GET /api/orders（委托）。由页面的 2 秒轮询调用 refresh()；平仓 / 撤单后再主动刷新一次。
 */
import { computed, reactive, ref } from 'vue'
import { ElMessageBox } from 'element-plus'
import { notify } from '@/utils/notify'
import { cancelOrder, getAccount, getOrders, getPositions, getQuote, placeOrder } from '@/api/trading'
import { getSetting, SETTING_TRADING } from '@/api/settings'

const fmtMoney2 = (n) =>
  Number(n || 0).toLocaleString('zh-CN', { minimumFractionDigits: 2, maximumFractionDigits: 2 })

const CLOSE_TEXT = { close_long: '卖出平多', close_short: '买入平空' }

// 价格显示：最多 6 位小数、去掉末尾的 0，吞掉浮点误差；没有价格（市价单等）显示 --（同下单交易页）
const fmtPrice = (v) => (v === null || v === undefined || v === '' ? '--' : String(Number(Number(v).toFixed(6))))

// 合约的显示名：有独立中文名时显示「名称（代码）」，名称缺失或和代码相同时只显示代码（同下单交易页）
const contractLabel = (name, symbol) => {
  const n = String(name ?? '').trim()
  const s = String(symbol ?? '').trim()
  if (!n || n.toLowerCase() === s.toLowerCase()) return s
  return `${n}（${s}）`
}

export function useMyAccount() {
  // ---- 四个指标 ----
  // 没拿到资金回报（未连接 / 首次回报未到）时全部显示 --，不显示 0.00 以免误导成「账户为空」
  const info = reactive({ loaded: false, balance: 0, available: 0, profit: 0 })
  const usageRate = computed(() => {
    // 使用率 = (权益 - 可用) / 权益，下限 0；权益 <= 0 时为 0（同下单交易页）
    if (!(info.balance > 0)) return 0
    return (Math.max(info.balance - info.available, 0) / info.balance) * 100
  })
  const stat = computed(() => ({
    balance: info.loaded ? fmtMoney2(info.balance) : '--',
    available: info.loaded ? fmtMoney2(info.available) : '--',
    usageRate: info.loaded ? `${usageRate.value.toFixed(2)}%` : '--',
    profit: info.loaded ? fmtMoney2(info.profit) : '--',
    profitClass: !info.loaded ? '' : info.profit > 0 ? 'up' : info.profit < 0 ? 'down' : ''
  }))

  // ---- 持仓 / 委托 ----
  const positions = ref([])
  const orders = ref([])
  const closing = ref(false)

  // 「下单确认」「撤单确认」开关：和下单交易页共用同一个设置（用户在那边关了确认，这里也不再弹窗）。
  // 只读不写：Monitor 页绝不能把自己手里的默认值写回去覆盖交易页保存的设置。读不到时按「需要确认」处理（更安全）
  const confirmFlags = { order: true, cancel: true }
  let confirmLoaded = false
  const loadConfirm = async () => {
    if (confirmLoaded) return
    try {
      const res = await getSetting(SETTING_TRADING)
      if (res?.success && res.exists) {
        for (const k of Object.keys(confirmFlags)) {
          if (typeof res.value?.confirm?.[k] === 'boolean') confirmFlags[k] = res.value.confirm[k]
        }
      }
      confirmLoaded = !!res?.success
    } catch (e) {
      // 后端暂不可用：保持「需要确认」，下次再读
    }
  }

  const refresh = async () => {
    try {
      const [acc, pos, ord] = await Promise.all([getAccount(), getPositions(), getOrders()])
      const snap = acc?.success ? acc.data : null
      if (snap?.account) {
        info.loaded = true
        info.balance = Number(snap.account.balance) || 0
        info.available = Number(snap.account.available) || 0
        // 今日盈亏 = 平仓盈亏 + 持仓盈亏 - 手续费（后端 today_profit）；没有该字段时退回持仓盈亏合计
        info.profit = Number(snap.today_profit ?? snap.position_profit) || 0
      } else if (!acc?.success) {
        info.loaded = false          // 交易账号断开：不保留旧数字，避免看到过期的权益
      }
      positions.value = pos?.success ? pos.data : []
      orders.value = ord?.success ? ord.data : []
    } catch (e) {
      // 后端暂时不可达：保留上一次数据，下个周期重试
    }
  }

  /**
   * 平仓（同下单交易页）：只平「可平手数」（已扣掉挂单冻结），价格取对手价（平多用买一、平空用卖一），
   * 先弹确认（受交易页「下单确认」开关控制），再走同一个下单接口。平今 / 平昨由后端按今昨仓自动拆分。
   * 跟单运行中不允许手动平仓（手动平仓会让我方仓位与对方脱节）：由页面把「平仓」置灰，调用方负责拦截，
   * 本函数不感知跟单状态。
   */
  const closePosition = async (p) => {
    const volume = Math.floor(Number(p.available) || 0)
    if (volume < 1) {
      notify.warning(`${contractLabel(p.name, p.symbol)} 的持仓都被挂单占用，没有可平手数，请先撤销相关委托`)
      return
    }
    let q = null
    try {
      const res = await getQuote(p.vt_symbol)
      if (res.success) q = res.data
    } catch (e) {
      // 取不到盘口：下面统一提示
    }
    const price = q ? (p.direction === '多' ? q.bid_price : q.ask_price) : null
    if (!price) {
      notify.warning('暂时没有该合约的盘口行情，无法平仓，请稍后再试（非交易时段没有行情）')
      return
    }
    const action = p.direction === '多' ? 'close_long' : 'close_short'

    await loadConfirm()
    if (confirmFlags.order) {
      try {
        await ElMessageBox.confirm(
          `${CLOSE_TEXT[action]}　${contractLabel(p.name, p.symbol)}\n对手价（限价单） ${price}　${volume} 手`,
          '确认平仓',
          { confirmButtonText: '确认平仓', cancelButtonText: '取消', type: 'warning', customStyle: { whiteSpace: 'pre-line' } }
        )
      } catch (e) {
        return   // 用户取消
      }
    }

    closing.value = true
    try {
      const res = await placeOrder({ symbol: p.vt_symbol, action, price, volume })
      if (res.success) notify.success(res.message || '平仓委托已提交')
      else notify.error(res.message || '平仓失败')
      await refresh()
    } catch (e) {
      notify.error('平仓请求失败，请检查后端连接')
    } finally {
      closing.value = false
    }
  }

  /**
   * 撤单（同下单交易页）：确认框受交易页「撤单确认」开关控制。
   * 跟单运行中不允许手动撤单（挂单多半是跟单引擎自己的，手动撤会打乱它的追单 / 超时处理）：
   * 由页面把「撤单」置灰，调用方负责拦截，本函数不感知跟单状态。
   */
  const cancelOne = async (o) => {
    await loadConfirm()
    if (confirmFlags.cancel) {
      try {
        await ElMessageBox.confirm(
          `撤单　${o.symbol}　${o.direction}${o.offset}\n委托价 ${fmtPrice(o.price)}　已成 ${o.traded} / ${o.volume} 手`,
          '确认撤单',
          { confirmButtonText: '确认撤单', cancelButtonText: '取消', type: 'warning', customStyle: { whiteSpace: 'pre-line' } }
        )
      } catch (e) {
        return   // 用户取消
      }
    }
    try {
      const res = await cancelOrder(o.vt_orderid)
      if (res.success) notify.success(res.message || '撤单成功')
      else notify.error(res.message || '撤单失败')
    } catch (e) {
      notify.error('撤单请求失败，请检查后端连接')
    }
    await refresh()
  }

  return { stat, positions, orders, closing, refresh, closePosition, cancelOne }
}
