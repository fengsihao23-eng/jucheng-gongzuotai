<template>
  <div class="jc-ar-actions">
    <button v-for="action in visibleActions" :key="action.key" type="button" class="jc-ar-btn"
            :class="action.primary ? '' : 'ghost'" :disabled="busy === action.key"
            @click="run(action.key)">
      {{ action.label }}
    </button>
  </div>
</template>

<script setup>
import { computed, inject, ref } from 'vue'

// 父页面沿用历史传参；本组件只消费 page，不继承未声明的 attrs 到根元素。
defineOptions({ inheritAttrs: false })
const props = defineProps({
  page: { type: String, required: true },
})
const emit = defineEmits(['new-task', 'refresh'])
const ctx = inject('arrearsWorkspace')
const busy = ref('')

/** 顶部操作条：本页不提供授权入口，统一走经营业绩页。 */
// A/B/C/D 属于「欠费概况/明细」这条线，数据源是微盘目录 Excel，与催收任务无关。
const ledgerPages = [
  { key: 'source', label: '目录与期次' },
  { key: 'refreshLedger', label: '手动刷新欠费台账' },
  { key: 'refresh', label: '刷新页面' },
]
// B/C/D 由 A 页统计卡片下钻进入：补一个与 E/G/F 同款（key='back' → ctx.back()）的
// 「返回上层」按钮，样式同为 jc-ar-btn ghost，保持模块内所有下钻页返回按钮统一。
const ledgerDetailPages = [
  { key: 'back', label: '返回上级页面' },
  ...ledgerPages,
]

const actions = computed(() => {
  if (props.page === 'A') return ledgerPages
  if (props.page === 'B' || props.page === 'C' || props.page === 'D') return ledgerDetailPages
  if (props.page === 'E') return [
    { key: 'new', label: '＋ 新建催收', primary: true },
    { key: 'back', label: '返回上级页面' },
  ]
  if (props.page === 'G') return [{ key: 'back', label: '返回上级页面' }]
  if (props.page === 'F') return [
    { key: 'back', label: '返回上级页面' },
    { key: 'refresh', label: '刷新数据' },
  ]
  return []
})

const sourceActions = ['new', 'source', 'refreshLedger']
const visibleActions = computed(() => actions.value.filter(action =>
  ctx.state.source.canManage || !sourceActions.includes(action.key)))

async function run(key) {
  if (key === 'new') { emit('new-task'); return }
  if (key === 'back') { ctx.back(); return }
  if (key === 'refresh') { ctx.refresh(); emit('refresh'); return }
  if (key === 'source') { ctx.state.source.open = true; return }
  if (key === 'refreshLedger') { await ctx.refreshLedger(); await ctx.refresh(); return }
}
</script>
