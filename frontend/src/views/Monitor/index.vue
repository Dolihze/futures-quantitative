<template>
  <div class="monitor-container">
    <!-- 顶部导航栏 -->
    <nav class="navbar">
      <div class="nav-left">
        <router-link to="/" class="back-btn">
          <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round">
            <polyline points="15 18 9 12 15 6"/>
          </svg>
          返回首页
        </router-link>
      </div>
      <div class="nav-right">
        <UserMenu />
      </div>
    </nav>

    <div class="main-container">
      <!-- 左侧：账号与跟单配置 -->
      <aside class="sidebar">
        <!-- 步骤 1：被监控账号 -->
        <section class="control-panel">
          <h3>监控账号</h3>

          <template v-if="!monitorOn">
            <el-form class="inline-label-form" label-position="left" label-width="72px" size="small"
                     @submit.prevent>
              <el-form-item label="期货公司">
                <el-select v-model="form.broker" placeholder="请选择期货公司" filterable style="width: 100%"
                           popper-class="monitor-broker-popper" :fit-input-width="true" :offset="7">
                  <el-option v-for="b in brokerOptions" :key="b.value" :label="b.name" :value="b.value" />
                </el-select>
              </el-form-item>
              <el-form-item label="交易账号">
                <!-- 聚焦 / 点击时列出当前期货公司下保存过的账号；选中后自动带出对应密码；
                     也可以直接手输新账号。每项右侧的 × 删除该账号保存的密码（与登录页一致） -->
                <el-autocomplete
                  ref="accountInputRef"
                  v-model="form.username"
                  :fetch-suggestions="queryAccounts"
                  :trigger-on-focus="true"
                  :debounce="0"
                  :fit-input-width="true"
                  :offset="7"
                  value-key="username"
                  placeholder="被监控的交易账号"
                  autocomplete="off"
                  style="width: 100%"
                  popper-class="monitor-account-popper"
                  @focus="onAccountFocus"
                  @input="onAccountInput"
                  @click="onAccountClick"
                  @select="handleAccountSelect"
                >
                  <template #default="{ item }">
                    <div class="account-option">
                      <span class="account-name">{{ item.username }}</span>
                      <el-icon
                        class="account-remove"
                        title="删除该账号保存的密码"
                        @click.stop.prevent="removeAccount(item)"
                        @mousedown.stop.prevent
                      >
                        <Close />
                      </el-icon>
                    </div>
                  </template>
                </el-autocomplete>
              </el-form-item>
              <el-form-item label="交易密码">
                <el-input v-model="form.password" type="password" show-password placeholder="交易密码"
                          autocomplete="new-password" @keyup.enter="handleMonitorLogin" />
              </el-form-item>
              <el-form-item class="remember-row">
                <el-checkbox v-model="rememberAccount">记住账号密码</el-checkbox>
              </el-form-item>
              <el-button type="primary" :loading="loggingIn" style="width: 100%" @click="handleMonitorLogin">
                登录并开始监控
              </el-button>
            </el-form>
          </template>

          <!-- 登录后：行高、行距与登录前的表单一致，面板高度不随登录状态变化 -->
          <div v-else class="account-info">
            <div class="kv"><span>账号</span><b>{{ account?.username }}</b></div>
            <div class="kv"><span>权益</span><b>{{ money(account?.account?.balance) }}</b></div>
            <div class="kv"><span>可用</span><b>{{ money(account?.account?.available) }}</b></div>
            <div class="kv"><span>持仓</span><b>{{ account?.positions?.length || 0 }} 个</b></div>
            <el-button size="small" style="width: 100%" :disabled="running"
                       @click="handleMonitorLogout">
              断开监控账号
            </el-button>
          </div>
        </section>

        <!-- 步骤 2：策略开关。每个策略一行：名称 + 齿轮（打开该策略自己的配置弹窗）+ 开关。
             以后新增策略：在 STRATEGY_DEFS 登记，并在下方配置弹窗里加一个对应的 <template v-if> 表单即可 -->
        <section class="control-panel strategy-panel">
          <h3>策略开关</h3>
          <div v-for="s in STRATEGY_DEFS" :key="s.id" class="strategy-item">
            <div class="strategy-head">
              <span class="strategy-name" :title="s.label">{{ s.label }}</span>
              <div class="strategy-actions">
                <el-tag v-if="running && cfg.strategies[s.id].enabled" size="small" type="success" effect="plain">运行中</el-tag>
                <el-button class="gear-btn" text circle size="small" :title="`${s.label}配置`" @click="openConfig(s.id)">
                  <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round">
                    <circle cx="12" cy="12" r="3" />
                    <path d="M19.4 15a1.65 1.65 0 0 0 .33 1.82l.06.06a2 2 0 1 1-2.83 2.83l-.06-.06a1.65 1.65 0 0 0-1.82-.33 1.65 1.65 0 0 0-1 1.51V21a2 2 0 1 1-4 0v-.09a1.65 1.65 0 0 0-1-1.51 1.65 1.65 0 0 0-1.82.33l-.06.06a2 2 0 1 1-2.83-2.83l.06-.06a1.65 1.65 0 0 0 .33-1.82 1.65 1.65 0 0 0-1.51-1H3a2 2 0 1 1 0-4h.09a1.65 1.65 0 0 0 1.51-1 1.65 1.65 0 0 0-.33-1.82l-.06-.06a2 2 0 1 1 2.83-2.83l.06.06a1.65 1.65 0 0 0 1.82.33h0a1.65 1.65 0 0 0 1-1.51V3a2 2 0 1 1 4 0v.09a1.65 1.65 0 0 0 1 1.51h0a1.65 1.65 0 0 0 1.82-.33l.06-.06a2 2 0 1 1 2.83 2.83l-.06.06a1.65 1.65 0 0 0-.33 1.82v0a1.65 1.65 0 0 0 1.51 1H21a2 2 0 1 1 0 4h-.09a1.65 1.65 0 0 0-1.51 1z" />
                  </svg>
                </el-button>
                <el-switch v-model="cfg.strategies[s.id].enabled" size="small" :disabled="running" />
              </div>
            </div>
            <p class="hint">{{ s.desc }}</p>
          </div>
          <p v-if="!anyStrategyOn" class="hint warn-text">至少开启一个策略才能启动跟单。</p>
        </section>

        <!-- 策略配置弹窗：每个策略只显示、只修改自己的那份配置（互不共用，包括品种白名单）。
             运行中只能查看：改配置会影响已在管理的仓位，需先停止跟单 -->
        <el-dialog v-model="configVisible" :title="`${currentDef?.label || ''}配置`" width="420px"
                   append-to-body align-center class="strategy-dialog" destroy-on-close>
          <el-alert v-if="running" type="info" :closable="false" show-icon class="dialog-alert"
                    title="跟单运行中，配置只读。停止跟单后可修改。" />

          <!-- 反向跟单 -->
          <el-form v-if="configId === 'reverse'" label-position="top" size="small" @submit.prevent>
            <el-form-item label="手数模式" class="inline-field">
              <el-select v-model="cfg.strategies.reverse.size_mode" :disabled="running">
                <el-option label="固定倍数" value="multiple" />
                <el-option label="固定手数" value="fixed" />
              </el-select>
            </el-form-item>
            <el-form-item v-if="cfg.strategies.reverse.size_mode !== 'fixed'" label="倍数" class="inline-field">
              <el-input-number v-model="cfg.strategies.reverse.multiplier" :min="0.01" :max="100" :step="0.1" :precision="2"
                               controls-position="right" align="left" :disabled="running" />
            </el-form-item>
            <el-form-item v-else label="每笔固定手数" class="inline-field">
              <el-input-number v-model="cfg.strategies.reverse.fixed_volume" :min="1" :max="10000" :step="1" :precision="0"
                               controls-position="right" align="left" :disabled="running" />
            </el-form-item>
            <el-form-item label="开仓偏移（跳）" class="inline-field">
              <el-input-number v-model="cfg.strategies.reverse.price_offset_ticks" :min="0" :max="100" :step="1" :precision="0"
                               controls-position="right" align="left" :disabled="running" />
            </el-form-item>
            <el-form-item label="开仓时限（秒）" class="inline-field">
              <el-input-number v-model="cfg.strategies.reverse.follow_timeout" :min="30" :max="300" :step="10" :precision="0"
                               controls-position="right" align="left" :disabled="running" />
            </el-form-item>
            <el-form-item label="品种白名单">
              <el-select v-model="cfg.strategies.reverse.symbol_whitelist" multiple filterable allow-create default-first-option
                         :disabled="running" placeholder="不选 = 全部品种" style="width: 100%"
                         popper-class="monitor-broker-popper">
                <el-option v-for="p in FUTURES_PRODUCTS" :key="p.value" :value="p.value"
                           :label="`${p.label}（${p.value}）`" />
              </el-select>
            </el-form-item>
          </el-form>

          <!-- 反网格策略跟单 -->
          <el-form v-else-if="configId === 'anti_grid'" label-position="top" size="small" @submit.prevent>
            <el-form-item label="每批手数（首单 / 每次加仓）" class="inline-field">
              <el-input-number v-model="cfg.strategies.anti_grid.volume" :min="1" :max="10000" :step="1" :precision="0"
                               controls-position="right" align="left" :disabled="running" />
            </el-form-item>
            <el-form-item label="加仓间隔（跳）" class="inline-field">
              <el-input-number v-model="cfg.strategies.anti_grid.step_ticks" :min="1" :max="1000" :step="1" :precision="0"
                               controls-position="right" align="left" :disabled="running" />
            </el-form-item>
            <el-form-item label="止损（跳，持仓均价不利方向）" class="inline-field">
              <el-input-number v-model="cfg.strategies.anti_grid.stop_ticks" :min="1" :max="1000" :step="1" :precision="0"
                               controls-position="right" align="left" :disabled="running" />
            </el-form-item>
            <el-form-item label="品种白名单">
              <el-select v-model="cfg.strategies.anti_grid.symbol_whitelist" multiple filterable allow-create default-first-option
                         :disabled="running" placeholder="不选 = 全部品种" style="width: 100%"
                         popper-class="monitor-broker-popper">
                <el-option v-for="p in FUTURES_PRODUCTS" :key="p.value" :value="p.value"
                           :label="`${p.label}（${p.value}）`" />
              </el-select>
            </el-form-item>
            <p class="hint">未止损则在 11:30、15:00 和该品种的夜盘收盘时点（多数 23:00，有色 01:00，贵金属 / 原油 02:30，无夜盘品种没有这一项）全部平仓。</p>
          </el-form>

          <template #footer>
            <el-button size="small" type="primary" @click="configVisible = false">完成</el-button>
          </template>
        </el-dialog>

        <!-- 历史跟单记录：数据库里永久保留的全部记录，分页 + 筛选 + 手动清理 -->
        <RecordHistoryDialog v-model="historyVisible" :on-purged="refresh" />

        <!-- 步骤 3：启动 -->
        <section class="control-panel start-panel">
          <h3>启动</h3>

          <p v-if="restoredRounds.length" class="hint warn-text">
            已接管上次遗留的反网格持仓：{{ restoredRounds.map((r) => `${r.symbol}${r.side}${r.volume}手`).join('、') }}
            （只做止损 / 收盘平仓，不再加仓）。
          </p>

          <template v-if="!running">
            <el-button type="success" size="large" style="width: 100%"
                       :disabled="!monitorOn || !anyStrategyOn || !startReady" :loading="busy" @click="handleStart">
              启动跟单
            </el-button>
            <p v-if="!monitorOn" class="hint">请先登录被监控账号。</p>
            <p v-else-if="!startReady" class="hint warn-text">{{ status?.start_block_reason || '账号数据加载中，请稍候…' }}</p>
          </template>
          <template v-else>
            <el-button v-if="status?.paused_reason" type="warning" size="large" style="width: 100%; margin-top: 10px"
                       :loading="busy" @click="handleResume">
              我已确认，恢复跟单
            </el-button>
            <el-button type="danger" size="large" style="width: 100%; margin-top: 10px"
                       :loading="busy" @click="handleStop">
              停止跟单
            </el-button>
          </template>
        </section>
      </aside>

      <!-- 右侧：状态 / 持仓 / 跟单记录 / 日志 -->
      <div class="content">
        <el-alert v-if="status?.paused_reason" type="error" :closable="false" show-icon class="alert"
                  :title="`跟单已自动暂停：${status.paused_reason}`"
                  description="暂停期间的成交不会补跟。请核对两个账号的持仓后，点击左侧「恢复跟单」。" />

        <!-- 概览 -->
        <div class="stats">
          <div class="stat">
            <div class="stat-label">被监控账号权益</div>
            <div class="stat-value">{{ money(status?.src_balance) }}</div>
          </div>
          <div class="stat">
            <div class="stat-label">我的权益</div>
            <div class="stat-value">{{ money(status?.my_balance) }}</div>
          </div>
          <div class="stat">
            <div class="stat-label">本次跟单次数</div>
            <div class="stat-value">{{ status?.follow_count || 0 }}</div>
          </div>
          <div class="stat">
            <div class="stat-label">运行 / 连接状态</div>
            <div class="stat-value small">
              <span :class="['run-text', runClass]">{{ runText }}</span>
              <span :class="['dot', status?.monitor_connected ? 'ok' : 'bad']"></span>监控
              <span :class="['dot', status?.trade_connected ? 'ok' : 'bad']" style="margin-left: 10px"></span>交易
            </div>
          </div>
        </div>

        <!-- 持仓 | 跟单记录：并排一行，各占一半宽度；都是每页 5 条、分页条始终显示、表格高度相同 -->
        <div class="table-row">
          <section class="card">
            <div class="card-head">被监控账号当前持仓</div>
            <el-table :data="pagedPositions" size="small" empty-text="暂无持仓" class="fixed-rows"
                      :height="tableHeight(PAGE_SIZE)">
              <!-- 每一列都只设 min-width：多出来的宽度按这些数值的比例分给各列，不会让某一列独占 -->
              <el-table-column prop="symbol" label="合约" min-width="66" show-overflow-tooltip />
              <el-table-column label="方向" min-width="48">
                <template #default="{ row }">
                  <span :class="row.direction === '多' ? 'up' : 'down'">{{ row.direction }}</span>
                </template>
              </el-table-column>
              <el-table-column prop="volume" label="持仓量" min-width="60" />
              <el-table-column label="开仓均价" min-width="82">
                <template #default="{ row }">{{ num(row.price) }}</template>
              </el-table-column>
              <el-table-column label="盈利价差" min-width="82">
                <template #default="{ row }">
                  <span :class="priceDiffClass(row)">{{ fmtPriceDiff(row) }}</span>
                </template>
              </el-table-column>
              <el-table-column label="持仓盈亏" min-width="88">
                <template #default="{ row }">
                  <span :class="row.pnl >= 0 ? 'up' : 'down'">{{ num(row.pnl) }}</span>
                </template>
              </el-table-column>
            </el-table>
            <div class="pager">
              <el-pagination v-model:current-page="positionPage" :page-size="PAGE_SIZE" :total="positions.length"
                             layout="slot, prev, pager, next" size="small" background>
                <span class="pager-total">共 {{ positions.length }} 条</span>
              </el-pagination>
            </div>
          </section>

          <section class="card">
            <div class="card-head logs-head">
              <span>跟单记录</span>
              <el-button size="small" @click="historyVisible = true">历史记录</el-button>
            </div>
            <el-table :data="pagedRecords" size="small" empty-text="暂无跟单记录" class="fixed-rows"
                      :height="tableHeight(PAGE_SIZE)">
              <el-table-column prop="time" label="时间" width="64" />
              <el-table-column prop="symbol" label="合约" width="68" show-overflow-tooltip />
              <el-table-column label="对方操作" min-width="84" show-overflow-tooltip>
                <template #default="{ row }">
                  <!-- 反网格的收盘 / 止损 / 恢复作废等记录不是由对方成交触发的，没有对方操作可显示 -->
                  <template v-if="row.src_action && row.src_action !== '-'">{{ row.src_action }} {{ row.src_volume }}手 @{{ row.src_price }}</template>
                  <template v-else>-</template>
                </template>
              </el-table-column>
              <el-table-column label="我的操作" min-width="96" show-overflow-tooltip>
                <template #default="{ row }">
                  <template v-if="row.action">{{ actionText[row.action] }} {{ row.volume }}手<template v-if="row.price"> @{{ row.price }}</template></template>
                  <template v-else>-</template>
                </template>
              </el-table-column>
              <el-table-column label="状态" width="78">
                <template #default="{ row }">
                  <el-tag size="small" :type="statusType(row.status)">{{ row.status }}</el-tag>
                </template>
              </el-table-column>
              <el-table-column prop="message" label="说明" min-width="70" show-overflow-tooltip />
            </el-table>
            <div class="pager">
              <el-pagination v-model:current-page="recordPage" :page-size="PAGE_SIZE" :total="records.length"
                             layout="slot, prev, pager, next" size="small" background>
                <span class="pager-total">共 {{ records.length }} 条</span>
              </el-pagination>
            </div>
          </section>
        </div>

        <!-- 运行日志：不分页，占满右侧剩下的全部高度，超出时容器内纵向滚动 -->
        <section class="card logs-card">
          <div class="card-head logs-head">
            <span>运行日志</span>
            <el-button size="small" :disabled="!logs.length" :loading="exportingLogs" @click="handleExportLogs">
              导出 Excel
            </el-button>
          </div>
          <div class="logs">
            <div v-if="!logs.length" class="empty">暂无日志</div>
            <div v-for="(l, i) in logs" :key="i" :class="['log-line', l.level]">
              <span class="log-time">{{ l.date ? `${l.date} ${l.time}` : l.time }}</span>{{ l.msg }}
            </div>
          </div>
        </section>
      </div>
    </div>
  </div>
</template>

<script setup>
import { ref, reactive, computed, watch, nextTick, onMounted, onBeforeUnmount } from 'vue'
import { ElMessageBox } from 'element-plus'
import { Close } from '@element-plus/icons-vue'
import { notify } from '@/utils/notify'
import { getBrokers } from '@/api'
import {
  monitorLogin, monitorLogout, getMonitorAccount, getMonitorStatus, getMonitorRecords,
  getMonitorCredentials, deleteMonitorCredential, startCopy, stopCopy, saveCopyConfig, resumeCopy,
  exportMonitorLogs
} from '@/api/monitor'
import { isTauri } from '@/utils/backend'
import { useUserStore } from '@/stores/user'
import RecordHistoryDialog from './RecordHistoryDialog.vue'
import { FUTURES_PRODUCTS } from '@/constants/futuresProducts'

const userStore = useUserStore()

const actionText = {
  open_long: '买多开仓', open_short: '卖空开仓', close_long: '卖出平多', close_short: '买入平空'
}

// ---- 被监控账号 ----
const brokerGroups = ref([])
// 监控目前只支持中信建投期货和 SimNow 账号（value 与 data/brokers.json 一致），其余期货公司暂不开放
const MONITOR_BROKERS = ['citic', 'simnow', 'simnow_724', 'ctp_eval', 'ctp_sim']
const brokerOptions = computed(() =>
  brokerGroups.value.flatMap(g => g.items).filter(b => MONITOR_BROKERS.includes(b.value))
)
const form = reactive({ broker: '', username: '', password: '' })
const rememberAccount = ref(true)   // 记住账号密码：登录成功后由后端保存（勾选）或清除（未勾选）
const loggingIn = ref(false)
const account = ref(null)
const monitorOn = computed(() => !!status.value?.monitor_connected)
// 监控账号权益 / 合约 / 当日成交、交易账号合约都加载完才允许启动（后端 start 也会再校验一次）
const startReady = computed(() => !!status.value?.start_ready)

// ---- 策略配置（结构与后端 copy_trading.DEFAULT_CONFIG 一致：每个策略一份独立配置，互不共用）----
// 新增策略：1) 在 STRATEGY_DEFS 登记；2) 在 defaultStrategies() 给出该策略的默认配置（含 enabled）；
//          3) 在上方配置弹窗里加一个 <el-form v-else-if="configId === '新策略 id'"> 表单。
const STRATEGY_DEFS = [
  {
    id: 'reverse', label: '反向跟单',
    desc: '被监控账号开多，我开空；开空，我开多；对方平仓，我反向平仓。'
  },
  {
    id: 'anti_grid', label: '反网格策略跟单',
    desc: '被监控账号开多，我同方向开多（开空同理）；之后价格相对首单价每朝有利方向走一个加仓间隔加 1 批，持仓均价朝不利方向到止损跳数则全部止损。'
  }
]
const defaultStrategies = () => ({
  reverse: {
    enabled: true, size_mode: 'multiple', multiplier: 1, fixed_volume: 1,
    price_offset_ticks: 2, follow_timeout: 60, symbol_whitelist: []
  },
  anti_grid: {
    enabled: false, volume: 1, step_ticks: 30, stop_ticks: 50, symbol_whitelist: []
  }
})
const cfg = reactive({ strategies: defaultStrategies() })
const anyStrategyOn = computed(() => STRATEGY_DEFS.some(s => cfg.strategies[s.id].enabled))
const enabledStrategyText = computed(() =>
  STRATEGY_DEFS.filter(s => cfg.strategies[s.id].enabled).map(s => s.label).join('、'))

// 策略配置弹窗：一次只编辑一个策略
const configVisible = ref(false)
const configId = ref('')
const currentDef = computed(() => STRATEGY_DEFS.find(s => s.id === configId.value))
const openConfig = (id) => {
  configId.value = id
  configVisible.value = true
}

const buildConfig = () => JSON.parse(JSON.stringify({ strategies: cfg.strategies }))
// ---- 运行状态 ----
const status = ref(null)
const records = ref([])
const historyVisible = ref(false)    // 历史跟单记录弹窗
const logs = ref([])
const busy = ref(false)
const running = computed(() => !!status.value?.running)

const runText = computed(() => {
  if (!running.value) return '未运行'
  if (status.value?.paused_reason) return '已暂停'
  return '运行中'
})
const runClass = computed(() => {
  if (!running.value) return 'off'
  if (status.value?.paused_reason) return 'paused'
  return 'live'
})

// ---- 分页（持仓、跟单记录相同；运行日志不分页，容器内滚动）----
// 表格高度固定 = 表头 + 每页条数 x 行高（行高见 Monitor.css 的 .fixed-rows）：
// 不足一页时下方留空、分页条始终显示，数据来去不会让卡片高度跳动
const PAGE_SIZE = 5
const TABLE_ROW_HEIGHT = 36
const tableHeight = (rows) => TABLE_ROW_HEIGHT * (rows + 1)
const positions = computed(() => account.value?.positions || [])
const positionPage = ref(1)
const recordPage = ref(1)
const slicePage = (list, page) => list.slice((page - 1) * PAGE_SIZE, page * PAGE_SIZE)
const pagedPositions = computed(() => slicePage(positions.value, positionPage.value))
const pagedRecords = computed(() => slicePage(records.value, recordPage.value))
// 数据每 2 秒刷新一次，条数会变少（如平仓、重新登录）：当前页超出总页数时回到最后一页
const clampPage = (pageRef, total) => {
  const last = Math.max(1, Math.ceil(total / PAGE_SIZE))
  if (pageRef.value > last) pageRef.value = last
}
watch(() => positions.value.length, (n) => clampPage(positionPage, n))
watch(() => records.value.length, (n) => clampPage(recordPage, n))

// ---- 导出运行日志为 Excel ----
const exportingLogs = ref(false)
const handleExportLogs = async () => {
  exportingLogs.value = true
  try {
    const d = new Date()
    const p = (n) => String(n).padStart(2, '0')
    const filename = `运行日志_${d.getFullYear()}${p(d.getMonth() + 1)}${p(d.getDate())}_${p(d.getHours())}${p(d.getMinutes())}${p(d.getSeconds())}.xlsx`

    if (isTauri()) {
      // 桌面端：WebView2 的 <a download> 会静默存到系统下载文件夹，所以改用原生「另存为」对话框
      const { core } = window.__TAURI__
      const path = await core.invoke('plugin:dialog|save', {
        options: { defaultPath: filename, filters: [{ name: 'Excel', extensions: ['xlsx'] }] },
      })
      if (!path) return   // 用户取消
      const blob = await exportMonitorLogs()
      const data = Array.from(new Uint8Array(await blob.arrayBuffer()))
      await core.invoke('save_file', { path, data })
      notify.success(`运行日志已导出：${path}`)
      return
    }

    const blob = await exportMonitorLogs()
    const url = URL.createObjectURL(blob)
    const a = document.createElement('a')
    a.href = url
    a.download = filename
    document.body.appendChild(a)
    a.click()
    a.remove()
    setTimeout(() => URL.revokeObjectURL(url), 10000)
    notify.success('运行日志已导出')
  } catch (e) {
    notify.error('导出运行日志失败')
  } finally {
    exportingLogs.value = false
  }
}

// 盈利价差 = 每手赚（亏）了多少个价格点：多头 = 最新价 − 开仓均价，空头 = 开仓均价 − 最新价（与下单交易页一致）。
// 盈利为正、亏损为负；拿不到最新价或开仓均价时显示 --
const priceDiff = (p) => {
  if (!p.last_price || !p.price) return null
  return p.direction === '多' ? p.last_price - p.price : p.price - p.last_price
}
const fmtPriceDiff = (p) => {
  const d = priceDiff(p)
  if (d === null) return '--'
  const s = String(Number(d.toFixed(6)))   // 最多 6 位小数、去掉末尾的 0，吞掉浮点误差（如 760.5600000000001）
  return d > 0 ? '+' + s : s
}
// 颜色：盈利红、亏损绿、持平不变色
const priceDiffClass = (p) => {
  const d = priceDiff(p)
  return d > 0 ? 'up' : d < 0 ? 'down' : ''
}

const money = (v) => (v === null || v === undefined ? '-' : Number(v).toLocaleString('zh-CN', { maximumFractionDigits: 2 }))
const num = (v) => (v === null || v === undefined ? '-' : Number(v).toFixed(2))

const statusType = (s) => ({
  已成交: 'success', 部分成交: 'warning', 已委托: 'primary', 已撤单: 'info',
  已拒绝: 'danger', 失败: 'danger', 已跳过: 'info'
}[s] || 'info')

// ---- 轮询 ----
let timer = null
let polling = false
const refresh = async () => {
  if (polling) return
  polling = true
  try {
    const [st, rc] = await Promise.all([getMonitorStatus(), getMonitorRecords()])
    if (st?.success) {
      status.value = st.data
      if (!configSynced) {      // 首次打开时后端还没起来：拿到状态后再补做配置同步
        syncConfigFromStatus()
        await nextTick()
        configSynced = true
      }
    }
    if (rc?.success) {
      records.value = rc.data.records
      logs.value = rc.data.logs
    }
    if (status.value?.monitor_connected) {
      const acc = await getMonitorAccount()
      account.value = acc?.success ? acc.data : account.value
    } else {
      account.value = null
    }
  } catch (e) {
    // 后端暂时不可达：保留上一次数据，下个周期重试
  } finally {
    polling = false
  }
}

// 页面（重新）打开时，把后端已有的配置同步回表单：运行中 = 实际生效的配置；
// 未运行 = 上次保存在本地的配置（后端启动时已读入），保持和上次关闭软件时一样
let configSynced = false     // 同步完成前不触发自动保存，避免用默认值覆盖已保存的配置
const syncConfigFromStatus = () => {
  const c = status.value?.config?.strategies
  if (!c) return false
  // 逐个策略合并：后端没有的策略 / 字段保留前端默认值，避免旧配置缺字段导致界面出现 undefined
  const defaults = defaultStrategies()
  STRATEGY_DEFS.forEach(({ id }) => {
    cfg.strategies[id] = { ...defaults[id], ...(c[id] || {}) }
  })
  return true
}
// 表单一改就自动保存到本地（防抖）。运行中表单置灰不可改，停止跟单后才能修改
let saveTimer = null
const persistConfig = () => {
  clearTimeout(saveTimer)
  saveTimer = setTimeout(async () => {
    try { await saveCopyConfig(buildConfig()) } catch (e) { /* 保存失败不打扰操作，下次修改会重试 */ }
  }, 500)
}
watch(cfg, () => { if (configSynced) persistConfig() }, { deep: true })

// ---- 「记住账号密码」（与登录页同一套交互） ----
// 保存的全部被监控账号（最近登录的在前），每项 { broker, username, password }
const savedAccounts = ref([])

// 当前期货公司下保存过的账号
const accountsOfBroker = (broker) => savedAccounts.value.filter(a => a.broker === broker)

// 把某个已保存账号填进表单（账号 + 对应密码）
const fillAccount = (account) => {
  form.username = account.username
  form.password = account.password || ''
}

// 恢复「记住账号密码」：选中最近登录的那个账号所在的期货公司，并填上账号和密码。
// 保存的期货公司已不在监控支持的列表里时不预填
const prefillSavedAccount = async () => {
  try {
    const saved = await getMonitorCredentials()
    if (!saved?.saved) return   // 没有保存过：保持默认勾选
    // 兼容旧版后端（只返回最近一个账号，没有 accounts）
    savedAccounts.value = saved.accounts
      || (saved.username ? [{ broker: saved.broker, username: saved.username, password: saved.password || '' }] : [])
    const last = savedAccounts.value[0]
    // 赋值后 watch(form.broker) 会填上该公司最近的账号和密码
    if (last && brokerOptions.value.some(b => b.value === last.broker)) form.broker = last.broker
  } catch (e) {
    // 读取失败不影响手动登录
  }
}

// 切换期货公司：默认填该公司最近登录的账号和密码；该公司没有记录就清空，避免带着别家的账号
watch(() => form.broker, (broker) => {
  const last = accountsOfBroker(broker)[0]
  if (last) {
    fillAccount(last)
  } else {
    form.username = ''
    form.password = ''
  }
})

// 账号输入框的候选：当前期货公司下已保存的账号。
// el-autocomplete 在「聚焦」和「用户输入」时都会调用本函数，且聚焦时传入的是输入框当前值
// （选好期货公司后会自动填入最近的账号，此时按它过滤就只剩自己一项，列表等于没弹）。
// 所以用 accountJustFocused 区分来源：聚焦（没有主动输入）给该公司下全部账号；
// 用户手输时才按输入内容过滤，没有匹配就不弹窗，方便输入新账号。
// 同一次聚焦里只有第一次查询算「聚焦」，用户一旦输入（@input）标志就清掉。
let accountJustFocused = false
const accountInputRef = ref(null)
const onAccountFocus = () => { accountJustFocused = true }
const onAccountInput = () => { accountJustFocused = false }
// 输入框已经处于聚焦状态时再点击（如选完期货公司后焦点还在框里、或选完账号 / 按 Esc 后），
// el-autocomplete 只会把下拉置为激活而不会重新取数，候选已被清空就弹不出来，所以点击时主动取一次
const onAccountClick = () => {
  if (!accountInputRef.value?.suggestions?.length) {
    accountJustFocused = true
    accountInputRef.value?.getData?.(form.username)
  }
}
const queryAccounts = (text, cb) => {
  const list = accountsOfBroker(form.broker)
  if (accountJustFocused) {
    accountJustFocused = false
    cb(list)
    return
  }
  const kw = (text || '').trim()
  cb(kw ? list.filter(a => a.username.includes(kw)) : list)
}

// 选中候选账号：密码切换成该账号对应的密码
const handleAccountSelect = (account) => {
  fillAccount(account)
}

// 删除某个账号保存的密码（× 按钮）。若删的正是输入框当前账号，同时清空密码
const removeAccount = async (account) => {
  try {
    await deleteMonitorCredential(account.broker, account.username)
  } catch (e) {
    notify.error('删除失败，请稍后重试')
    return
  }
  savedAccounts.value = savedAccounts.value.filter(
    a => !(a.broker === account.broker && a.username === account.username)
  )
  if (form.broker === account.broker && form.username === account.username) {
    form.password = ''
  }
  notify.success('已删除保存的账号')
}

onMounted(async () => {
  try {
    const data = await getBrokers()
    brokerGroups.value = data
  } catch (e) {
    notify.error('期货公司列表加载失败')
  }
  await prefillSavedAccount()
  await refresh()           // 首次拿到状态时会同步配置并打开自动保存（见 refresh）
  timer = setInterval(refresh, 2000)
})
onBeforeUnmount(() => {
  timer && clearInterval(timer)
  // 离开页面时立即保存尚未落盘的修改
  if (saveTimer) {
    clearTimeout(saveTimer)
    saveCopyConfig(buildConfig()).catch(() => {})
  }
})

// ---- 操作 ----
const handleMonitorLogin = async () => {
  if (!form.broker) return notify.warning('请选择期货公司')
  if (!form.username || !form.password) return notify.warning('请输入被监控账号和密码')
  loggingIn.value = true
  try {
    const res = await monitorLogin({ ...form, remember: rememberAccount.value })
    if (res.success) {
      notify.success('被监控账号登录成功')
      if (rememberAccount.value && !res.password_saved) {
        notify.warning('已记住账号，但当前系统不支持安全保存密码，下次需重新输入密码')
      }
      // 同步本页的「已保存账号」列表，与后端保存 / 删除的结果一致（最近登录的排最前）：
      // 勾选了「记住」且密码确实保存成功时放进列表；没勾选则只移除这个账号，其它账号不动
      const others = savedAccounts.value.filter(
        a => !(a.broker === form.broker && a.username === form.username)
      )
      savedAccounts.value = rememberAccount.value && res.password_saved
        ? [{ broker: form.broker, username: form.username, password: form.password }, ...others]
        : others
      // 勾选了「记住」且密码确实保存成功：保留表单里的密码，退出监控账号后不用重新输入；
      // 没勾选（或密码没能保存）：不把密码留在页面内存里
      if (!rememberAccount.value || !res.password_saved) form.password = ''
      await refresh()
    } else {
      notify.error(res.message || '登录失败')
    }
  } catch (e) {
    notify.error('登录请求失败，请检查后端是否运行')
  } finally {
    loggingIn.value = false
  }
}

const handleMonitorLogout = async () => {
  try {
    await ElMessageBox.confirm(
      '确认断开监控账号？断开后将停止接收对方的成交，重新登录后需等待数据加载完成才能再次启动跟单。',
      '断开监控账号', { type: 'warning', confirmButtonText: '确认断开', cancelButtonText: '取消', confirmButtonClass: 'el-button--danger' })
  } catch { return }
  await monitorLogout()
  account.value = null
  await refresh()
}

const handleStart = async () => {
  try {
    await ElMessageBox.confirm(
      `确认启动跟单？将运行的策略：${enabledStrategyText.value}`,
      '跟单确认', { type: 'warning', confirmButtonText: '确认', cancelButtonText: '取消', confirmButtonClass: 'el-button--danger' })
  } catch { return }

  busy.value = true
  try {
    const res = await startCopy(buildConfig())
    res.success ? notify.success(res.message) : notify.error(res.message)
    await refresh()
  } catch (e) {
    notify.error('启动请求失败')
  } finally {
    busy.value = false
  }
}

// 软件重启后从数据库恢复、已被接管的反网格持仓（仍在持仓中的）
const restoredRounds = computed(() => (status.value?.anti_grid_rounds || []).filter((r) => r.restored && r.volume > 0))

// 停止跟单只是不再开新轮；反网格已有的持仓仍由止损 / 收盘规则（11:30、15:00、该品种夜盘收盘时点）管理，直至平仓
const gridHoldingRounds = () => (status.value?.anti_grid_rounds || []).filter((r) => r.volume > 0)

const handleStop = async () => {
  const held = gridHoldingRounds()
  const tip = held.length
    ? `确认停止跟单？停止后不再开新轮，反网格已有的 ${held.length} 笔持仓（${held.map((r) => `${r.symbol}${r.side}${r.volume}手${r.restored ? '[重启恢复]' : ''}`).join('、')}）`
      + '仍会按止损 / 收盘规则继续管理，直至平仓。'
    : '确认停止跟单？'
  try {
    await ElMessageBox.confirm(
      tip,
      '跟单确认', { type: 'warning', confirmButtonText: '确认', cancelButtonText: '取消', confirmButtonClass: 'el-button--danger' })
  } catch { return }

  busy.value = true
  try {
    await stopCopy()
    notify.success('跟单已停止')
    await refresh()
  } finally {
    busy.value = false
  }
}

const handleResume = async () => {
  try {
    await ElMessageBox.confirm('请确认已核对两个账号的持仓。暂停期间对方的成交不会补跟。', '恢复跟单',
      { type: 'warning', confirmButtonText: '确认恢复', cancelButtonText: '取消' })
  } catch { return }
  busy.value = true
  try {
    const res = await resumeCopy()
    res.success ? notify.success(res.message) : notify.error(res.message)
    await refresh()
  } finally {
    busy.value = false
  }
}

</script>

<style scoped>
@import '@/styles/Monitor.css';
</style>

<!-- 下拉面板通过 teleport 挂到 body 下，scoped / :deep 命中不了，需以非 scoped 方式引入 -->
<style>
@import '@/styles/MonitorPopper.css';
</style>
