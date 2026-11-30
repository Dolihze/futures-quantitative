<template>
  <div class="login-container">
    <!-- 浮动光点 -->
    <div class="glow-dot"></div>
    <div class="glow-dot"></div>
    <div class="glow-dot"></div>
    <div class="glow-dot"></div>
    <div class="glow-dot"></div>

    <!-- 右上角：调试模式（只有一个扳手图标，悬停提示“调试模式”）；主题切换需登录后在用户菜单中操作 -->
    <div class="theme-corner">
      <el-tooltip content="调试模式" placement="bottom" :show-after="200">
        <button type="button" class="debug-btn" aria-label="调试模式" @click="handleDebugLogin">
          <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round">
            <path d="M14.7 6.3a1 1 0 0 0 0 1.4l1.6 1.6a1 1 0 0 0 1.4 0l3.77-3.77a6 6 0 0 1-7.94 7.94l-6.91 6.91a2.12 2.12 0 0 1-3-3l6.91-6.91a6 6 0 0 1 7.94-7.94l-3.76 3.76z"/>
          </svg>
        </button>
      </el-tooltip>
    </div>

    <div class="login-wrapper">
      <!-- Logo -->
      <div class="logo-area">
        <div class="logo-icon">
          <svg viewBox="0 0 24 24" xmlns="http://www.w3.org/2000/svg">
            <path d="M3 20h18M3 20l4-8 4 4 4-10 4 6" stroke="white" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" fill="none"/>
          </svg>
        </div>
        <div class="logo-title">期货量化交易系统</div>
        <div class="logo-subtitle">Futures Quantitative Trading</div>
      </div>

      <!-- 登录卡片 -->
      <div class="login-card">
        <div class="card-header">
          <h2>账户登录</h2>
        </div>

        <!-- 错误提示 -->
        <div v-if="errorMsg" class="error-msg show">
          <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round">
            <circle cx="12" cy="12" r="10"/>
            <line x1="12" y1="8" x2="12" y2="12"/>
            <line x1="12" y1="16" x2="12.01" y2="16"/>
          </svg>
          <span>{{ errorMsg }}</span>
        </div>

        <el-form
          ref="loginFormRef"
          :model="loginForm"
          :rules="loginRules"
          autocomplete="off"
          @submit.prevent="handleLogin"
        >
          <!-- 期货公司 -->
          <el-form-item label="期货公司" prop="broker">
            <div class="input-wrapper">
              <svg class="input-icon" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round">
                <path d="M3 21h18"/>
                <path d="M5 21V7l7-4 7 4v14"/>
                <path d="M9 21v-6h6v6"/>
              </svg>
              <el-select
                v-model="loginForm.broker"
                placeholder="请选择期货公司"
                filterable
                class="custom-broker-select"
                popper-class="broker-select-popper"
              >
                <!-- 不展示分组标题，平铺所有选项（分组数据仍保留在 brokerGroups 中） -->
                <el-option
                  v-for="item in brokerOptions"
                  :key="item.value"
                  :label="item.name"
                  :value="item.value"
                >
                  <div class="broker-option">
                    <span>{{ item.name }}</span>
                    <span v-if="item.tag" :class="['option-tag', item.tagType || '']">{{ item.tag }}</span>
                  </div>
                </el-option>
              </el-select>
            </div>
          </el-form-item>

          <!-- 账号 -->
          <el-form-item label="交易账号" prop="username">
            <div class="input-wrapper">
              <svg class="input-icon" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round">
                <path d="M20 21v-2a4 4 0 0 0-4-4H8a4 4 0 0 0-4 4v2"/>
                <circle cx="12" cy="7" r="4"/>
              </svg>
              <!-- 聚焦 / 点击时列出当前期货公司下登录过的账号；选中后自动带出对应密码；
                   也可以直接手输新账号。每项右侧的 × 删除该账号保存的密码 -->
              <el-autocomplete
                v-model="loginForm.username"
                :fetch-suggestions="queryAccounts"
                :trigger-on-focus="true"
                :debounce="0"
                :fit-input-width="true"
                 ref="accountInputRef"
                 value-key="username"
                 placeholder="请输入交易账号"
                class="custom-input account-autocomplete"
                 popper-class="account-select-popper"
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
            </div>
          </el-form-item>

          <!-- 密码 -->
          <el-form-item label="交易密码" prop="password">
            <div class="input-wrapper">
              <svg class="input-icon" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round">
                <rect x="3" y="11" width="18" height="11" rx="2" ry="2"/>
                <path d="M7 11V7a5 5 0 0 1 10 0v4"/>
              </svg>
              <el-input
                v-model="loginForm.password"
                type="password"
                placeholder="请输入交易密码"
                show-password
                class="custom-input"
                @keyup.enter="handleLogin"
              />
            </div>
          </el-form-item>

          <!-- 记住密码 & 忘记密码 -->
          <div class="form-options">
            <label class="checkbox-wrapper">
              <el-checkbox v-model="rememberAccount">记住账号</el-checkbox>
            </label>
            <a href="#" class="forgot-link">忘记密码？</a>
          </div>

          <!-- 登录按钮 -->
          <el-form-item>
            <el-button
              type="primary"
              :loading="loading"
              @click="handleLogin"
              class="login-btn"
            >
              <span v-if="!loading">安 全 登 录</span>
            </el-button>
          </el-form-item>
        </el-form>
      </div>

      <div class="footer-info">
        <p>本系统仅供合法期货交易使用 · 未经授权禁止访问</p>
      </div>
    </div>
  </div>
</template>

<script setup>
import { ref, reactive, computed, watch, onMounted } from 'vue'
import { useRouter } from 'vue-router'
import { ElMessage } from 'element-plus'
import { Close } from '@element-plus/icons-vue'
import { getBrokers, login, getSavedCredentials, deleteSavedCredential } from '@/api'
import { useUserStore } from '@/stores/user'

const router = useRouter()
const userStore = useUserStore()

const loginFormRef = ref(null)
const loading = ref(false)
const errorMsg = ref('')
const rememberAccount = ref(true)

const loginForm = reactive({
  broker: '',
  username: '',
  password: ''
})

const loginRules = reactive({
  broker: [
    { required: true, message: '请选择期货公司', trigger: 'change' }
  ],
  username: [
    { required: true, message: '请输入交易账号', trigger: 'blur' },
    { min: 3, message: '账号长度至少3位', trigger: 'blur' }
  ],
  password: [
    { required: true, message: '请输入交易密码', trigger: 'blur' },
    { min: 6, message: '密码长度至少6位', trigger: 'blur' }
  ]
})

const brokerGroups = ref([])

// 平铺后的下拉选项（不显示分组标题）
const brokerOptions = computed(() => brokerGroups.value.flatMap((group) => group.items))

// 当前对外开放的期货公司（value 对应 data/brokers.json）。
// 全量数据仍由接口返回、不做删除；以后要开放更多公司，往这里追加 value 即可，
// 设为 null 则展示全部。
// simnow / simnow_724：SimNow 仿真的第一套（交易时段）和 7x24 环境（公开参数，用于联调验证登录流程，
// 拿到真实参数后可移除）。
// ctp_eval / ctp_sim：客户经理提供的 CTP 评测系统（穿透测试）和仿真系统，用于测试整个系统。
const ENABLED_BROKERS = ['citic', 'guoyuan', 'simnow', 'simnow_724', 'ctp_eval', 'ctp_sim']

const filterBrokerGroups = (groups) => {
  if (!ENABLED_BROKERS) return groups
  return groups
    .map((group) => ({
      ...group,
      items: group.items.filter((item) => ENABLED_BROKERS.includes(item.value))
    }))
    .filter((group) => group.items.length > 0)
}

// 加载期货公司列表
onMounted(async () => {
  try {
    const data = await getBrokers()
    brokerGroups.value = filterBrokerGroups(data)
  } catch (error) {
    console.error('加载期货公司列表失败:', error)
    errorMsg.value = '期货公司数据加载失败，请刷新重试'
    return
  }

  await restoreSavedCredentials()
})

// 「记住账号」保存的全部账号（最近登录的在前），每项 { broker, username, password }。
// 密码由后端用 Windows DPAPI 加密保存在本机，这里拿到的是解密后的明文（仅本机回环接口）
const savedAccounts = ref([])

// 当前期货公司下登录过的账号
const accountsOfBroker = (broker) => savedAccounts.value.filter((a) => a.broker === broker)

// 把某个已保存账号填进表单（账号 + 对应密码）
const fillAccount = (account) => {
  loginForm.username = account.username
  loginForm.password = account.password || ''
}

// 恢复「记住账号」：选中最近登录的那个账号所在的期货公司，并填上账号和密码
const restoreSavedCredentials = async () => {
  try {
    const saved = await getSavedCredentials()
    if (!saved?.saved) return

    // 兼容旧版后端（只返回最近一个账号的 broker / username / password，没有 accounts）
    savedAccounts.value = saved.accounts
      || (saved.username ? [{ broker: saved.broker, username: saved.username, password: saved.password || '' }] : [])
    // 仅当记住的期货公司仍在可选列表中时才恢复；赋值后 watch(broker) 会填上该公司最近的账号和密码
    const last = savedAccounts.value[0]
    if (last && brokerOptions.value.some((i) => i.value === last.broker)) {
      loginForm.broker = last.broker
    }
  } catch (error) {
    // 读取失败（后端未就绪等）不影响正常手动登录
    console.warn('读取已保存的账号失败:', error)
  }
}

// 切换期货公司：默认填该公司最近登录的账号和密码；该公司没有记录就清空，避免带着别家的账号
watch(() => loginForm.broker, (broker) => {
  const last = accountsOfBroker(broker)[0]
  if (last) {
    fillAccount(last)
  } else {
    loginForm.username = ''
    loginForm.password = ''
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
    accountInputRef.value?.getData?.(loginForm.username)
  }
}
const queryAccounts = (text, cb) => {
  const list = accountsOfBroker(loginForm.broker)
  if (accountJustFocused) {
    accountJustFocused = false
    cb(list)
    return
  }
  const kw = (text || '').trim()
  cb(kw ? list.filter((a) => a.username.includes(kw)) : list)
}

// 选中候选账号：密码切换成该账号对应的密码
const handleAccountSelect = (account) => {
  fillAccount(account)
}

// 删除某个账号保存的密码（× 按钮）。若删的正是输入框当前账号，同时清空密码
const removeAccount = async (account) => {
  try {
    await deleteSavedCredential(account.broker, account.username)
  } catch (error) {
    ElMessage.error('删除失败，请稍后重试')
    return
  }
  savedAccounts.value = savedAccounts.value.filter(
    (a) => !(a.broker === account.broker && a.username === account.username)
  )
  if (loginForm.broker === account.broker && loginForm.username === account.username) {
    loginForm.password = ''
  }
  ElMessage.success('已删除保存的账号')
}

// 处理登录
const handleLogin = async () => {
  if (!loginFormRef.value) return
  
  await loginFormRef.value.validate(async (valid) => {
    if (!valid) return
    
    loading.value = true
    errorMsg.value = ''
    
    try {
      // remember：由后端在登录成功后保存（勾选）或清除（未勾选）凭据
      const result = await login({ ...loginForm, remember: rememberAccount.value })
      
      if (result.success) {
        // 清理旧版本遗留在 localStorage 的账号信息
        localStorage.removeItem('futures_username')
        localStorage.removeItem('futures_broker')

        if (rememberAccount.value && !result.password_saved) {
          ElMessage.warning('已记住账号，但当前系统不支持安全保存密码，下次需重新输入密码')
        }

        // 保存用户信息到 store
        userStore.setUser({
          username: loginForm.username,
          broker: loginForm.broker
        })
        
        ElMessage.success('登录成功')
        router.push('/')
      } else {
        errorMsg.value = result.message || '账号或密码错误'
      }
    } catch (error) {
      errorMsg.value = error.code === 'ECONNABORTED'
        ? '登录超时，请检查网络后重试'
        : '网络连接失败，请检查网络后重试'
    } finally {
      loading.value = false
    }
  })
}

// 调试模式登录
const handleDebugLogin = async () => {
  userStore.setUser({
    username: '管理员',
    broker: 'debug'
  })
  
  ElMessage.success('调试模式登录成功')
  router.push('/')
}
</script>

<style scoped>
@import '@/styles/Login.css';
</style>

<!-- 下拉面板通过 teleport 挂到 body 下，scoped / :deep 命中不了，需以非 scoped 方式引入 -->
<style>
@import '@/styles/LoginPopper.css';
</style>
