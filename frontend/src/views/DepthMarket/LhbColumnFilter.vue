<template>
  <el-popover
    v-model:visible="visible"
    placement="bottom-start"
    :width="240"
    trigger="click"
    :show-arrow="false"
    popper-class="lhb-filter-popper"
    @before-enter="onOpen"
  >
    <template #reference>
      <!-- 表头筛选图标：有选中项时高亮；点击不触发列排序 -->
      <span class="lhb-filter-trigger" :class="{ active: modelValue.length }" @click.stop>
        <svg viewBox="0 0 1024 1024" width="12" height="12" fill="currentColor">
          <path d="M96 128h832L608 512v320l-192 96V512L96 128z" />
        </svg>
      </span>
    </template>

    <div class="lhb-filter-box">
      <el-input
        ref="searchRef"
        v-model="keyword"
        size="small"
        clearable
        :placeholder="searchPlaceholder"
        class="lhb-filter-search"
      />

      <el-scrollbar max-height="260px" class="lhb-filter-list">
        <div v-if="!hasResult" class="lhb-filter-empty">没有匹配的{{ label }}</div>

        <!-- 有最近记录且没在搜索：「最近使用」+「全部」；搜索时平铺匹配结果。
             最近使用里的项不在「全部」里重复出现，避免同一个值出现两次 -->
        <template v-if="shownRecent.length">
          <div class="lhb-filter-group">最近使用</div>
          <el-checkbox-group v-model="selected" class="lhb-filter-items">
            <el-checkbox v-for="o in shownRecent" :key="`r-${o.value}`" :value="o.value">{{ o.text }}</el-checkbox>
          </el-checkbox-group>
        </template>
        <template v-if="shownOthers.length">
          <div v-if="shownRecent.length" class="lhb-filter-group">全部{{ label }}</div>
          <el-checkbox-group v-model="selected" class="lhb-filter-items">
            <el-checkbox v-for="o in shownOthers" :key="`a-${o.value}`" :value="o.value">{{ o.text }}</el-checkbox>
          </el-checkbox-group>
        </template>
      </el-scrollbar>

      <div class="lhb-filter-footer">
        <a class="lhb-filter-link" :class="{ disabled: !selected.length }" @click="selected = []">重置</a>
        <el-button size="small" type="primary" @click="confirm">确定</el-button>
      </div>
    </div>
  </el-popover>
</template>

<script setup>
import { ref, computed, watch, nextTick } from 'vue'

// 表头列筛选弹层：搜索框（前端模糊匹配）+ 「最近使用 / 全部」两组多选列表。
// Element Plus 自带的列筛选没有搜索框，也放不下分组，所以席位列用这个自定义弹层。
// 「最近使用」的存取由父组件负责（confirm 时通过 @confirm 通知），本组件只负责展示和选择。

const props = defineProps({
  /** 已选中的值（v-model） */
  modelValue: { type: /** @type {import('vue').PropType<string[]>} */ (Array), default: () => [] },
  /** 全部可选项 [{ text, value }] */
  options: { type: /** @type {import('vue').PropType<{ text: string, value: string }[]>} */ (Array), default: () => [] },
  /** 最近使用的值（最新在前） */
  recent: { type: /** @type {import('vue').PropType<string[]>} */ (Array), default: () => [] },
  /** 列名，用于「没有匹配的 xx」「全部 xx」文案 */
  label: { type: String, default: '选项' },
  searchPlaceholder: { type: String, default: '搜索' }
})
const emit = defineEmits(['update:modelValue', 'confirm'])

const visible = ref(false)
const keyword = ref('')
const selected = ref([...props.modelValue])
const searchRef = ref(null)

// 外部（换日期清空筛选等）改了选中值时同步；弹层打开期间以用户当前勾选为准
watch(() => props.modelValue, (v) => { if (!visible.value) selected.value = [...v] })

function onOpen() {
  selected.value = [...props.modelValue]
  keyword.value = ''
  nextTick(() => searchRef.value?.focus?.())
}

// 模糊匹配：忽略大小写和空白，关键字的每个字符按顺序出现在文本里即可（「中信」「zx」之外，「中期」也能匹配「中信建投期货」）
const norm = (s) => String(s).toLowerCase().replace(/\s+/g, '')
function fuzzy(text, kw) {
  const t = norm(text)
  let i = 0
  for (const ch of kw) {
    i = t.indexOf(ch, i)
    if (i < 0) return false
    i++
  }
  return true
}
const kw = computed(() => norm(keyword.value))
const matched = computed(() => (kw.value ? props.options.filter((o) => fuzzy(o.text, kw.value)) : props.options))

// 最近使用只展示当天数据里仍存在的项；搜索时不分组，直接平铺匹配结果
const optionMap = computed(() => new Map(props.options.map((o) => [o.value, o])))
const recentOptions = computed(() => props.recent.map((v) => optionMap.value.get(v)).filter(Boolean))
const shownRecent = computed(() => (kw.value ? [] : recentOptions.value))
const shownOthers = computed(() => {
  if (kw.value) return matched.value
  const recent = new Set(recentOptions.value.map((o) => o.value))
  return props.options.filter((o) => !recent.has(o.value))
})
const hasResult = computed(() => shownRecent.value.length + shownOthers.value.length > 0)

function confirm() {
  emit('update:modelValue', [...selected.value])
  emit('confirm', [...selected.value])
  visible.value = false
}
</script>

<style>
/* el-popover 内容挂在 body 下，scoped 命中不了：非 scoped，类名带 lhb-filter 前缀避免污染其它页面 */
.lhb-filter-trigger {
  display: inline-flex;
  align-items: center;
  margin-left: 4px;
  color: var(--text-muted2);
  cursor: pointer;
  vertical-align: middle;
}

.lhb-filter-trigger:hover,
.lhb-filter-trigger.active {
  color: var(--accent2, #409eff);
}

.lhb-filter-popper.el-popover {
  padding: 8px;
}

.lhb-filter-box {
  display: flex;
  flex-direction: column;
  gap: 8px;
}

.lhb-filter-list {
  border-top: 1px solid var(--border-panel);
}

.lhb-filter-group {
  padding: 6px 4px 2px;
  color: var(--text-muted2);
  font-size: 12px;
}

.lhb-filter-items {
  display: flex;
  flex-direction: column;
}

.lhb-filter-items .el-checkbox {
  height: 28px;
  margin-right: 0;
  padding: 0 4px;
  border-radius: 4px;
}

.lhb-filter-items .el-checkbox:hover {
  background: rgba(var(--primary-rgb), 0.12);
}

.lhb-filter-empty {
  padding: 16px 0;
  text-align: center;
  color: var(--text-muted2);
  font-size: 12px;
}

.lhb-filter-footer {
  display: flex;
  align-items: center;
  justify-content: space-between;
  padding-top: 4px;
  border-top: 1px solid var(--border-panel);
}

.lhb-filter-link {
  color: var(--text-muted2);
  font-size: 12px;
  cursor: pointer;
}

.lhb-filter-link:hover {
  color: var(--accent2, #409eff);
}

.lhb-filter-link.disabled {
  opacity: 0.4;
  pointer-events: none;
}
</style>
