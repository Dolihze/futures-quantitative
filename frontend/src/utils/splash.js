/**
 * 启动画面：后端 sidecar 就绪前显示，就绪后淡出。
 *
 * 为什么用原生 DOM 而不是 Vue 组件：它要在 Vue / Element Plus 挂载之前（等后端期间）就能显示，
 * 所以只用 DOM + CSS，样式见 styles/Splash.css。
 */
import '../styles/Splash.css'

const APP_TITLE = '缘码期货量化交易系统'

/** @type {HTMLElement | null} */
let el = null

function build() {
  const node = document.createElement('div')
  node.className = 'splash'
  node.setAttribute('role', 'status')
  node.setAttribute('aria-live', 'polite')
  node.innerHTML = `
    <div class="splash-candles" aria-hidden="true">
      <i class="splash-candle"></i><i class="splash-candle"></i><i class="splash-candle"></i>
      <i class="splash-candle"></i><i class="splash-candle"></i>
    </div>
    <div class="splash-title">${APP_TITLE}</div>
    <div class="splash-text">
      <span class="splash-message">正在启动后端服务</span><span class="splash-dots" aria-hidden="true"><span>.</span><span>.</span><span>.</span></span>
    </div>
    <div class="splash-bar" aria-hidden="true"></div>
  `
  return node
}

/** 显示启动画面（重复调用只会复用同一个）。 */
export function showSplash() {
  if (el) return
  el = build()
  document.body.appendChild(el)
}

/**
 * 启动失败：停掉动画，换成错误文案，并给一个重试按钮（重新加载页面即可重新等待后端）。
 * @param {string} message
 */
export function failSplash(message) {
  if (!el) showSplash()
  const node = /** @type {HTMLElement} */ (el)
  node.classList.add('is-error')
  const text = node.querySelector('.splash-text')
  if (text) text.textContent = message
  if (!node.querySelector('.splash-retry')) {
    const btn = document.createElement('button')
    btn.type = 'button'
    btn.className = 'splash-retry'
    btn.textContent = '重新加载'
    btn.addEventListener('click', () => window.location.reload())
    node.appendChild(btn)
  }
}

/** 淡出并移除启动画面。 */
export function hideSplash() {
  const node = el
  if (!node) return
  el = null
  node.classList.add('is-leaving')
  const remove = () => node.remove()
  node.addEventListener('transitionend', remove, { once: true })
  window.setTimeout(remove, 600)   // 兜底：transitionend 没触发（如标签页在后台）也要清掉
}
