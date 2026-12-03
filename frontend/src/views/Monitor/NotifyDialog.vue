<template>
  <el-dialog v-model="visible" title="异常提醒（短信 / 心跳）" width="520px" append-to-body align-center
             class="notify-dialog" destroy-on-close @open="onOpen">
    <el-alert type="info" :closable="false" show-icon class="nf-alert"
              title="跟单中账号掉线、被自动暂停、处理信号出错、后端退出时发短信。"
              description="断网、程序崩溃、电脑关机时本机发不出短信，请同时配置下方的「外部心跳」：程序定时向外部服务报到，它超时没收到就由它通知你。" />

    <el-form label-position="top" size="small" v-loading="loading" @submit.prevent>
      <el-form-item>
        <el-switch v-model="form.enabled" active-text="开启异常提醒" />
      </el-form-item>

      <h4 class="nf-title">短信</h4>
      <el-form-item label="短信服务商">
        <el-radio-group v-model="form.provider">
          <el-radio value="aliyun">阿里云</el-radio>
          <el-radio value="tencent">腾讯云</el-radio>
        </el-radio-group>
      </el-form-item>
      <el-form-item label="接收手机号（多个用逗号分隔，最多 5 个）">
        <el-input v-model="phonesText" placeholder="13800138000" />
      </el-form-item>
      <el-form-item :label="form.provider === 'aliyun' ? 'AccessKey ID' : 'SecretId'">
        <el-input v-model="form.access_key_id" autocomplete="off" />
      </el-form-item>
      <el-form-item :label="form.provider === 'aliyun' ? 'AccessKey Secret' : 'SecretKey'">
        <el-input v-model="secret" type="password" show-password autocomplete="new-password"
                  :placeholder="secretSet ? '已保存（不修改请留空）' : '尚未设置'" />
        <div v-if="secretSet" class="nf-sub">
          密钥用 Windows 加密保存在本机，不会回显、不参与数据备份导出。
          <el-link type="danger" :underline="false" @click="clearSecret">清除已保存的密钥</el-link>
        </div>
      </el-form-item>

      <template v-if="form.provider === 'aliyun'">
        <el-form-item label="短信签名">
          <el-input v-model="form.aliyun_sign_name" />
        </el-form-item>
        <el-form-item label="模板 Code（模板里只放一个变量 ${msg}）">
          <el-input v-model="form.aliyun_template_code" placeholder="SMS_xxxxxxxxx" />
        </el-form-item>
      </template>
      <template v-else>
        <el-form-item label="短信应用 SdkAppId">
          <el-input v-model="form.tencent_sdk_app_id" />
        </el-form-item>
        <el-form-item label="短信签名（填内容，不是 ID）">
          <el-input v-model="form.tencent_sign_name" />
        </el-form-item>
        <el-form-item label="模板 ID（模板里只放一个变量 {1}）">
          <el-input v-model="form.tencent_template_id" />
        </el-form-item>
      </template>
      <p class="nf-sub">
        国内短信必须使用已审核通过的签名和模板，个人账号通常申请不到，需要企业资质。
        模板正文建议写成：「量化监控提醒：${msg}」，变量只填一段不含链接的短文字。
      </p>

      <h4 class="nf-title">外部心跳（进程死亡 / 断网 / 关机兜底）</h4>
      <el-form-item label="心跳地址（如 Healthchecks.io 的 ping 链接，留空 = 不启用）">
        <el-input v-model="form.heartbeat_url" placeholder="https://hc-ping.com/xxxxxxxx-xxxx-..." />
      </el-form-item>
      <el-form-item label="上报间隔（秒）">
        <el-input-number v-model="form.heartbeat_interval" :min="30" :max="3600" :step="30" :precision="0"
                         controls-position="right" />
      </el-form-item>
      <p class="nf-sub">
        只在「跟单运行中」上报。服务端的超时时间请设置为上报间隔的 2~3 倍，并在服务端配置短信 / 微信通知。
        主动停止跟单后服务端会因失联而告警，属于正常现象，可到服务端暂停该检查。
      </p>
    </el-form>

    <template #footer>
      <el-button size="small" :loading="testing" @click="onTest">保存并发送测试</el-button>
      <el-button size="small" type="primary" :loading="saving" @click="onSave">保存</el-button>
    </template>
  </el-dialog>
</template>

<script setup>
import { computed, reactive, ref } from 'vue'
import { notify } from '@/utils/notify'
import { getNotifyConfig, saveNotifyConfig, testNotify } from '@/api/monitor'

const props = defineProps({ modelValue: { type: Boolean, default: false } })
const emit = defineEmits(['update:modelValue'])
const visible = computed({ get: () => props.modelValue, set: (v) => emit('update:modelValue', v) })

const blank = () => ({
  enabled: false, provider: 'aliyun', phones: [], access_key_id: '',
  aliyun_sign_name: '', aliyun_template_code: '',
  tencent_sdk_app_id: '', tencent_sign_name: '', tencent_template_id: '', tencent_region: 'ap-guangzhou',
  heartbeat_url: '', heartbeat_interval: 60
})
const form = reactive(blank())
const phonesText = ref('')
const secret = ref('')            // 只在用户输入新密钥时才有值；留空 = 不修改
const secretSet = ref(false)
const loading = ref(false)
const saving = ref(false)
const testing = ref(false)

const apply = (data) => {
  Object.assign(form, blank(), data || {})
  phonesText.value = (form.phones || []).join(',')
  secretSet.value = !!data?.secret_set
  secret.value = ''
}

const onOpen = async () => {
  loading.value = true
  try {
    const res = await getNotifyConfig()
    if (res?.success) apply(res.data)
  } catch (e) {
    notify.error('读取提醒配置失败')
  } finally {
    loading.value = false
  }
}

// 返回是否保存成功。secretOverride：undefined = 按输入框处理；'' = 清除
const save = async (secretOverride) => {
  const config = { ...form, phones: phonesText.value }
  delete config.secret_set
  const s = secretOverride !== undefined ? secretOverride : (secret.value.trim() ? secret.value.trim() : undefined)
  try {
    const res = await saveNotifyConfig(config, s)
    if (res?.success) {
      apply(res.data)
      return true
    }
    notify.error(res?.message || '保存失败')
  } catch (e) {
    // 400 校验失败时后端返回 message；request 封装在 silent 模式下会抛出带 response 的错误
    notify.error(e?.response?.data?.message || '保存失败，请检查后端是否运行')
  }
  return false
}

const onSave = async () => {
  saving.value = true
  try {
    if (await save()) notify.success('提醒配置已保存')
  } finally {
    saving.value = false
  }
}

const clearSecret = async () => {
  saving.value = true
  try {
    if (await save('')) notify.success('已清除保存的密钥')
  } finally {
    saving.value = false
  }
}

const onTest = async () => {
  testing.value = true
  try {
    if (!(await save())) return
    const res = await testNotify()
    const hb = res.heartbeat === true ? '心跳地址可达' : res.heartbeat === false ? '心跳地址不可达' : '未配置心跳'
    if (res.success) notify.success(`测试短信已发送；${hb}`)
    else notify.error(`测试短信失败：${res.message}；${hb}`)
  } catch (e) {
    notify.error('测试请求失败')
  } finally {
    testing.value = false
  }
}
</script>

<style scoped>
.nf-alert { margin-bottom: 12px; }
.nf-title { margin: 12px 0 8px; font-size: 13px; color: var(--el-text-color-primary); }
.nf-sub { margin: 4px 0 8px; font-size: 12px; line-height: 1.6; color: var(--el-text-color-secondary); }
</style>
