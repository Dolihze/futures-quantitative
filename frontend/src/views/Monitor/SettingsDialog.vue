<template>
  <el-dialog v-model="visible" title="设置" width="420px" append-to-body align-center
             class="monitor-settings-dialog" destroy-on-close @open="loadSummary">
    <!-- 设置项列表：每项一行，点击进入该项自己的配置。以后新增设置：在 ITEMS 里登记，并在父组件里接上对应弹窗 -->
    <div class="ms-list">
      <button v-for="item in ITEMS" :key="item.id" type="button" class="ms-item" @click="open(item.id)">
        <div class="ms-main">
          <span class="ms-name">{{ item.label }}</span>
          <span class="ms-desc">{{ item.desc }}</span>
        </div>
        <div class="ms-side">
          <el-tag v-if="tagOf(item.id)" size="small" :type="tagOf(item.id).type" effect="plain">
            {{ tagOf(item.id).text }}
          </el-tag>
          <el-icon class="ms-arrow"><ArrowRight /></el-icon>
        </div>
      </button>
    </div>

    <template #footer>
      <el-button size="small" @click="visible = false">取消</el-button>
      <el-button size="small" type="primary" @click="visible = false">完成</el-button>
    </template>
  </el-dialog>
</template>

<script setup>
import { computed, ref } from 'vue'
import { ArrowRight } from '@element-plus/icons-vue'
import { getNotifyConfig } from '@/api/monitor'

const props = defineProps({ modelValue: { type: Boolean, default: false } })
const emit = defineEmits(['update:modelValue', 'open-item'])
const visible = computed({ get: () => props.modelValue, set: (v) => emit('update:modelValue', v) })

const ITEMS = [
  {
    id: 'notify', label: '异常提醒',
    desc: '账号掉线、跟单暂停、程序退出时发短信；外部心跳兜底断网 / 崩溃 / 关机。'
  }
]

// 异常提醒的当前状态（已开启 / 未开启 / 已开启但配置不全），让用户不用点进去就知道有没有生效
const notifyState = ref(null)
const loadSummary = async () => {
  try {
    const res = await getNotifyConfig()
    notifyState.value = res?.success ? res.data : null
  } catch (e) {
    notifyState.value = null
  }
}

/** @returns {{ text: string, type: 'info' | 'warning' | 'success' } | null} */
const tagOf = (id) => {
  if (id !== 'notify' || !notifyState.value) return null
  const c = notifyState.value
  if (!c.enabled) return { text: '未开启', type: 'info' }
  const smsOk = c.phones?.length && c.access_key_id && c.secret_set
  if (!smsOk && !c.heartbeat_url) return { text: '配置不全', type: 'warning' }
  return { text: '已开启', type: 'success' }
}

// 点击某项：先关掉设置列表，再让父组件打开该项的弹窗（两个弹窗不叠在一起）
const open = (id) => {
  visible.value = false
  emit('open-item', id)
}
</script>

<style scoped>
.ms-list { display: flex; flex-direction: column; gap: 8px; }
.ms-item {
  display: flex; align-items: center; justify-content: space-between; gap: 12px;
  width: 100%; padding: 12px 14px; text-align: left; cursor: pointer;
  background: transparent; color: inherit;
  border: 1px solid var(--el-border-color, var(--border-panel)); border-radius: 8px;
}
.ms-item:hover { border-color: var(--el-color-primary); background: rgba(var(--primary-rgb), 0.06); }
.ms-main { display: flex; flex-direction: column; gap: 4px; min-width: 0; }
.ms-name { font-size: 14px; font-weight: 600; }
.ms-desc { font-size: 12px; line-height: 1.5; color: var(--el-text-color-secondary); }
.ms-side { flex: none; display: flex; align-items: center; gap: 8px; }
.ms-arrow { color: var(--el-text-color-secondary); }
</style>
