import { ref, computed, watch } from 'vue'

/** 每页条数可选项，与策略回测首页一致 */
export const PAGE_SIZES = [20, 50, 100]

/**
 * 前端切片分页（与策略回测首页相同的交互）：每页 20 / 50 / 100 条，默认 20。
 * 切换每页条数回到第一页；数据变少导致当前页越界时收回到最后一页。
 * @param {import('vue').Ref<any[]> | import('vue').ComputedRef<any[]>} list 完整列表
 */
export function usePager(list) {
  const page = ref(1)
  const pageSize = ref(PAGE_SIZES[0])
  const paged = computed(() => {
    const start = (page.value - 1) * pageSize.value
    return list.value.slice(start, start + pageSize.value)
  })
  watch(pageSize, () => { page.value = 1 })
  watch(() => list.value.length, (len) => {
    const maxPage = Math.max(1, Math.ceil(len / pageSize.value))
    if (page.value > maxPage) page.value = maxPage
  })
  return { page, pageSize, paged, PAGE_SIZES }
}
