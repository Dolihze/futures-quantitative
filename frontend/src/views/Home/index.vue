<template>
  <div class="home-container">
    <!-- 顶部导航 -->
    <nav class="navbar">
      <div class="nav-left">
        <div class="nav-logo">
          <svg viewBox="0 0 24 24" xmlns="http://www.w3.org/2000/svg">
            <path d="M3 20h18M3 20l4-8 4 4 4-10 4 6" stroke="white" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" fill="none"/>
          </svg>
        </div>
        <span class="nav-title">缘码期货量化交易系统</span>
      </div>
      <div class="nav-right">
        <UserMenu />
      </div>
    </nav>

    <!-- 主内容 -->
    <div class="main-content">
      <div class="welcome-section">
        <h1>欢迎回来，{{ userStore.username || '交易员' }}</h1>
        <p>选择您需要的功能模块，开始今天的交易</p>
      </div>

      <!-- 功能卡片 -->
      <div class="feature-grid">
        <!-- 量化监控卡片 -->
        <router-link to="/monitor" class="feature-card">
          <div class="feature-icon monitor">
            <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round">
              <rect x="2" y="3" width="20" height="14" rx="2" ry="2"/>
              <line x1="8" y1="21" x2="16" y2="21"/>
              <line x1="12" y1="17" x2="12" y2="21"/>
              <polyline points="6 11 9 8 12 11 16 7"/>
            </svg>
          </div>
          <div class="feature-title">量化监控</div>
          <div class="feature-description">
            实时监控策略运行状态、持仓与信号，及时掌握账户风险与盈亏变化
          </div>
          <div class="feature-arrow">
            <span>进入监控</span>
            <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round">
              <polyline points="9 18 15 12 9 6"/>
            </svg>
          </div>
        </router-link>

        <!-- 交易卡片 -->
        <router-link to="/trading" class="feature-card">
          <div class="feature-icon trading">
            <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round">
              <polyline points="22 7 13.5 15.5 8.5 10.5 2 17"/>
              <polyline points="16 7 22 7 22 13"/>
            </svg>
          </div>
          <div class="feature-title">下单交易</div>
          <div class="feature-description">
            实时行情数据，支持买多、卖空、平仓、反手等操作，快捷下单功能
          </div>
          <div class="feature-arrow">
            <span>进入交易</span>
            <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round">
              <polyline points="9 18 15 12 9 6"/>
            </svg>
          </div>
        </router-link>

        <!-- 交易复盘卡片 -->
        <router-link to="/review" class="feature-card">
          <div class="feature-icon review">
            <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round">
              <path d="M14 2H6a2 2 0 0 0-2 2v16a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V8z"/>
              <polyline points="14 2 14 8 20 8"/>
              <polyline points="8 17 11 13 13 15 16 11"/>
            </svg>
          </div>
          <div class="feature-title">交易复盘</div>
          <div class="feature-description">
            导入交易记录 Excel，绘制账户盈亏曲线，支持按时间范围和交易品种筛选
          </div>
          <div class="feature-arrow">
            <span>进入复盘</span>
            <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round">
              <polyline points="9 18 15 12 9 6"/>
            </svg>
          </div>
        </router-link>

        <!-- 深度行情卡片 -->
        <router-link to="/depth" class="feature-card">
          <div class="feature-icon depth">
            <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round">
              <line x1="6" y1="4" x2="6" y2="20"/>
              <rect x="4" y="8" width="4" height="7" rx="1"/>
              <line x1="13" y1="3" x2="13" y2="18"/>
              <rect x="11" y="6" width="4" height="8" rx="1"/>
              <line x1="19" y1="9" x2="19" y2="21"/>
              <rect x="17" y="12" width="4" height="6" rx="1"/>
            </svg>
          </div>
          <div class="feature-title">深度行情</div>
          <div class="feature-description">
            基于已导入的历史 tick，渲染多周期 K 线与足迹图，逐笔还原历史盘口并回放
          </div>
          <div class="feature-arrow">
            <span>进入深度行情</span>
            <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round">
              <polyline points="9 18 15 12 9 6"/>
            </svg>
          </div>
        </router-link>

        <!-- 策略回测卡片 -->
        <router-link to="/backtest" class="feature-card" @click="handleBacktestClick">
          <div class="feature-icon backtest">
            <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round">
              <path d="M21 16V8a2 2 0 0 0-1-1.73l-7-4a2 2 0 0 0-2 0l-7 4A2 2 0 0 0 3 8v8a2 2 0 0 0 1 1.73l7 4a2 2 0 0 0 2 0l7-4A2 2 0 0 0 21 16z"/>
              <polyline points="3.27 6.96 12 12.01 20.73 6.96"/>
              <line x1="12" y1="22.08" x2="12" y2="12"/>
            </svg>
          </div>
          <div class="feature-title">策略回测</div>
          <div class="feature-description">
            多策略历史回测，胜率与盈亏比总览，K线买卖点与盈利曲线详情
          </div>
          <div class="feature-arrow">
            <span>进入回测</span>
            <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round">
              <polyline points="9 18 15 12 9 6"/>
            </svg>
          </div>
        </router-link>

        <!-- 数据库管理卡片 -->
        <router-link to="/database" class="feature-card">
          <div class="feature-icon database">
            <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round">
              <ellipse cx="12" cy="5" rx="9" ry="3"/>
              <path d="M21 12c0 1.66-4 3-9 3s-9-1.34-9-3"/>
              <path d="M3 5v14c0 1.66 4 3 9 3s9-1.34 9-3V5"/>
            </svg>
          </div>
          <div class="feature-title">数据库管理</div>
          <div class="feature-description">
            导入与管理历史 tick 数据：按合约归档、查看交易日与数据范围，删除不再使用的数据
          </div>
          <div class="feature-arrow">
            <span>进入数据库管理</span>
            <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round">
              <polyline points="9 18 15 12 9 6"/>
            </svg>
          </div>
        </router-link>
      </div>
    </div>

    <!-- 加载遮罩层 -->
    <div v-if="loading" class="loading-overlay">
      <div class="spinner"></div>
      <div class="loading-text">正在加载...</div>
    </div>
  </div>
</template>

<script setup>
import { ref } from 'vue'
import { useRouter } from 'vue-router'
import { useUserStore } from '@/stores/user'

const router = useRouter()
const userStore = useUserStore()
const loading = ref(false)

// 回测卡片点击处理（显示加载遮罩）
const handleBacktestClick = (e) => {
  e.preventDefault()
  loading.value = true
  // 延迟跳转，确保遮罩层能显示出来
  setTimeout(() => {
    router.push('/backtest')
  }, 100)
}
</script>

<style scoped>
@import '@/styles/Home.css';
</style>
