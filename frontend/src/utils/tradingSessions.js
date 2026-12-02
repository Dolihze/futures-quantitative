// K 线按品种交易时段渲染的公共工具（深度行情 K 线 / 足迹图共用）。
//
// 后端在 K 线接口里返回：
//   bars[i].session   这根 K 线所属时段的下标（对应 sessions.sessions[session]）
//   sessions          { product, productName, known, hasNight, sessions: [{ key, name, start, end, nightTail }] }
// 横轴是类目轴（休市时间不留空白）；这里负责：
//   1. 找出时段切换的位置，画竖向分界线；
//   2. 生成横轴标签：时段第一根带时段名，其余只有 HH:mm。
// 没有 session 字段（日线、旧数据、接口失败）时返回空 / 原样。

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

// 交易日：优先用后端给的 bar.day，没有就按后端同样的口径推算：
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
// major = 跨交易日的分界（画实线并标时段名）；同一交易日内的分界（夜盘 -> 早盘、午休、小节休息）只画淡虚线。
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

// 横轴标签：时段第一根「MM-DD\n时段名 HH:mm」，其余 HH:mm；multiDay=false（单个交易日）不带日期。
// 最左边第一根不带时段名，只留时间（多日时保留日期）。日线（time 只有日期）原样返回。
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

// ECharts markLine 数据：分界线画在两根 K 线之间（序号 - 0.5）。
// 跨交易日的实线并在线顶标时段名，其余淡虚线。c 是 chartColors() 的结果。
export function sessionMarkLines(bars, desc, c) {
  return sessionBreaks(bars, desc)
    .filter((b) => b.index > 0)
    .map((b) => ({
      xAxis: b.index - 0.5,
      lineStyle: { color: b.major ? c.divider : c.splitLineSoft, type: b.major ? 'solid' : 'dashed', width: 1 },
      label: { show: b.major, formatter: b.name, position: 'insideEndTop', color: c.text, fontSize: 11 }
    }))
}

// 图表旁的时段说明：「品种名 夜盘 21:00-次日02:30 · 早盘一 09:00-10:15 · …」（夜盘收盘时间随品种而变）
export function sessionSummary(desc) {
  if (!desc?.sessions?.length) return ''
  const name = desc.productName ? `${desc.productName} ` : ''
  const parts = desc.sessions.map((s) => `${s.name} ${s.start}-${s.nightTail ? '次日' : ''}${s.end}`)
  return `${name}${parts.join(' · ')}${desc.known === false ? '（该品种未收录，按默认时段显示）' : ''}`
}
