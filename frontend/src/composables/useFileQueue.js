import { computed, shallowRef } from 'vue'

// 只在当前页面保留 File 对象。以对象身份去重，保留同名不同内容的文件。
export function useFileQueue(onCurrent) {
  const files = shallowRef([])
  const current = computed(() => files.value[0] || null)
  function update(items) {
    const previous = current.value
    files.value = items
    if (current.value !== previous) onCurrent?.(current.value)
    return !!current.value
  }
  function add(fileList) {
    return update([...new Set([...files.value, ...Array.from(fileList || [])])])
  }
  function remove(index) {
    return update(files.value.filter((_, i) => i !== index))
  }
  function advance() { return remove(0) }
  function reset() { files.value = [] }
  return { files, current, add, remove, advance, reset }
}
