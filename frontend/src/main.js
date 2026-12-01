import { createApp } from 'vue'
import { createPinia } from 'pinia'
import ElementPlus, { ElMessageBox } from 'element-plus'
import zhCn from 'element-plus/es/locale/lang/zh-cn'
import 'element-plus/dist/index.css'
import 'element-plus/theme-chalk/dark/css-vars.css'
import './styles/theme.css'
import './styles/base.css'
import * as ElementPlusIconsVue from '@element-plus/icons-vue'
import App from './App.vue'
import router from './router'
import { useThemeStore, THEMES } from './stores/theme'
import { setBackendBase } from './utils/request'
import { resolveBackendBase, waitBackendReady } from './utils/backend'
import { showSplash, hideSplash, failSplash } from './utils/splash'

// ElMessageBox 没有全局配置项：给 alert / confirm / prompt 统一默认加上 draggable，标题栏可拖动。
// 调用处显式传 draggable: false 仍可单独关闭。
for (const type of ['alert', 'confirm', 'prompt']) {
  const raw = ElMessageBox[type]
  ElMessageBox[type] = (message, title, options, appContext) => {
    if (title && typeof title === 'object') return raw(message, { draggable: true, ...title }, options, appContext)
    return raw(message, title, { draggable: true, ...options }, appContext)
  }
}

function mount() {
  const app = createApp(App)
  const pinia = createPinia()

  // 注册所有 Element Plus 图标
  for (const [key, component] of Object.entries(ElementPlusIconsVue)) {
    app.component(key, component)
  }

  app.use(pinia)
  app.use(router)
  app.use(ElementPlus, { size: 'default', zIndex: 3000, locale: zhCn })

  // 初始化主题（读取本地偏好并应用到 <html>）
  useThemeStore()

  app.mount('#app')
}

const SPLASH_MIN_MS = 600   // 启动画面最短展示时间

// 启动画面出现在 Pinia 之前：先按本地偏好把主题写到 <html>，启动画面才会用对颜色（不闪默认主题）
function applyStoredThemeEarly() {
  try {
    const v = localStorage.getItem('app-theme')
    const theme = THEMES.some((t) => t.value === v) ? v : 'gray'
    document.documentElement.setAttribute('data-theme', theme)
    document.documentElement.classList.toggle('dark', theme !== 'light')
  } catch (e) {
    // 读取失败就用 CSS 里的默认主题
  }
}

async function bootstrap() {
  applyStoredThemeEarly()
  // Tauri 打包后后端端口是运行时随机选的：先取地址，再等后端就绪，避免首屏请求 ECONNREFUSED
  showSplash()
  const shownAt = Date.now()
  setBackendBase(await resolveBackendBase())
  const ready = await waitBackendReady()
  if (!ready) {
    failSplash('后端服务启动超时，请重新加载或查看日志')
    return
  }
  // 后端很快就绪时（如已在运行）画面会一闪而过：至少展示一小会儿，动画才看得清
  const rest = SPLASH_MIN_MS - (Date.now() - shownAt)
  if (rest > 0) await new Promise((r) => setTimeout(r, rest))
  mount()
  hideSplash()
}

bootstrap()
