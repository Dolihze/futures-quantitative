// K 线按品种交易时段渲染的公共工具（深度行情 / 策略回测 / 交易复盘三个 K 线图共用）。
//
// 后端在 K 线接口里返回：
//   bars[i].session   这根 K 线所属时段的下标（对应 sessions.sessions[session]）
//   sessions          { product, productName, known, hasNight, sessions: [{ key, name, start, end, nightTail }] }
// 横轴仍是类目轴（时段外、休市的时间不留空白）；这里负责：
//   1. 找出「时段切换」的位置（夜盘 / 早盘 / 午盘 / 小节休息 / 跨交易日），画竖向分隔线 + 时段名；
//   2. 生成横轴标签：每个时段的第一根带时段名（多日时还带日期），其余只有 HH:mm。
// 没有 session 字段（日线、旧数据、接口失败）时全部返回空 / 原样，图表退回没有时段信息的样子。

const hour = (t) => Number(t.slice(11, 13))

// 夜盘跨零点（23:xx -> 00:xx）日历日变了，但仍是同一个夜盘时段，不算分界
function overnight(prev, cur) {
  return prev.session === cur.session && hour(prev.time) >= 20 && hour(cur.time) <= 3
}

function isBreak(prev, cur) {
  if (prev.session !== cur.session) return true
  if (prev.time.slice(0, 10) === cur.time.slice(0, 10)) return false
  return !overnight(prev, cur)   // 同一时段、日历日不同：连续两天的同一时段（如两天的早盘一）
}

// 交易日：优先用后端给的 bar.day（深度行情有）；回测 / 复盘的 K 线没有这个字段，按和后端相同的口径推算：
// 20:00 及之后（夜盘）算下一个自然日，落在周六 / 周日的顺延到周一
function tradingDayOf(time) {
  const [y, m, d] = time.slice(0, 10).split('-').map(Number)
  const dt = new Date(Date.UTC(y, m - 1, d))
  if (hour(time) >= 20) dt.setUTCDate(dt.getUTCDate() + 1)
  const dow = dt.getUTCDay()   // 周日 0、周六 6
  if (dow === 6) dt.setUTCDate(dt.getUTCDate() + 2)
  else if (dow === 0) dt.setUTCDate(dt.getUTCDate() + 1)
  return dt.toISOString().slice(0, 10)
}
const dayOf = (b) => b.day || tradingDayOf(b.time)

// 时段切换点 [{ index, name, major }]。
// major：只有跨交易日的分界才画实线并标时段名；同一交易日内的分界（夜盘 -> 早盘、午休、小节休息）
// 一律只画淡虚线，时段名已经在横轴标签里了。单日视图因此不会出现孤零零的实线 + 竖排时段名。
export function sessionBreaks(bars, desc) {
  const defs = desc?.sessions || []
  if (!bars?.length || !defs.length || bars[0].session == null || bars[0].time.length <= 10) return []
  const out = []
  for (let i = 0; i < bars.length; i++) {
    const cur = bars[i]
    const def = defs[cur.session]
    if (!def) continue
    const prev = bars[i - 1]
    if (prev && !isBreak(prev, cur)) continue
    const major = !prev || dayOf(cur) !== dayOf(prev)
    out.push({ index: i, name: def.name, major })
  }
  return out
}

// 横轴标签：时段第一根「MM-DD\n时段名 HH:mm」，其余 HH:mm。multiDay=false（只看一个交易日）时不带日期。
// 最左边第一根（序号 0）不带时段名（如“夜盘”），只留时间；多日时保留日期。
// 日线（time 只有日期）原样返回日期。time 是开始时间还是结束时间只影响显示的数字，这里不做判断。
export function axisLabels(bars, desc, { multiDay = true } = {}) {
  const breaks = new Map(sessionBreaks(bars, desc).map((b) => [b.index, b]))
  return bars.map((b, i) => {
    const t = b.time
    if (t.length <= 10) return t
    const hm = t.slice(11, 16)
    const br = breaks.get(i)
    if (!br) return hm
    if (i === 0) return multiDay ? `${t.slice(5, 10)}\n${hm}` : hm
    return multiDay ? `${t.slice(5, 10)}\n${br.name} ${hm}` : `${br.name}\n${hm}`
  })
}

// ECharts markLine 数据：分界线画在两根 K 线之间（序号 - 0.5），不压在 K 线上。
// 大分界实线并在线顶标时段名，小分界只画淡虚线。c 是 chartColors() 的结果。
export function sessionMarkLines(bars, desc, c) {
  return sessionBreaks(bars, desc)
    .filter((b) => b.index > 0)
    .map((b) => ({
      xAxis: b.index - 0.5,
      lineStyle: { color: b.major ? c.divider : c.splitLineSoft, type: b.major ? 'solid' : 'dashed', width: 1 },
      label: { show: b.major, formatter: b.name, position: 'insideEndTop', color: c.text, fontSize: 11 }
    }))
}

// 图表旁的时段说明：「螺纹钢 夜盘 21:00-23:00 · 早盘一 09:00-10:15 · …」
export function sessionSummary(desc) {
  if (!desc?.sessions?.length) return ''
  const name = desc.productName ? `${desc.productName} ` : ''
  const parts = desc.sessions.map((s) => `${s.name} ${s.start}-${s.nightTail ? '次日' : ''}${s.end}`)
  return `${name}${parts.join(' · ')}${desc.known === false ? '（该品种未收录，按默认时段显示）' : ''}`
}
