<template>
  <el-dialog v-model="open" title="接单信息" width="min(422px, calc(100vw - 28px))" append-to-body
             class="patrol-claim-dialog" @closed="$emit('close')">
    <div class="claim-heading">
      <el-tag type="success" effect="light">已接单</el-tag>
      <strong>{{ card.school_name }}</strong>
    </div>
    <textarea ref="content" class="claim-text" readonly :value="card.text" aria-label="可复制的接单信息"
              @focus="$event.target.select()" />
    <template #footer>
      <div class="claim-actions">
        <div v-if="cards.length > 1" class="claim-pager">
          <el-button :icon="ArrowLeft" :disabled="index === 0" aria-label="上一条" @click="index--" />
          <span>{{ index + 1 }} / {{ cards.length }}</span>
          <el-button :icon="ArrowRight" :disabled="index === cards.length - 1" aria-label="下一条" @click="index++" />
        </div>
        <el-button type="primary" :icon="CopyDocument" @click="copy">{{ copied === index ? '已复制' : '复制信息' }}</el-button>
      </div>
    </template>
  </el-dialog>
</template>

<script setup>
import { computed, ref } from 'vue'
import { ArrowLeft, ArrowRight, CopyDocument } from '@element-plus/icons-vue'
import { ElMessage } from 'element-plus'

const props = defineProps({ cards: { type: Array, required: true } })
defineEmits(['close'])
const open = ref(true)
const index = ref(0)
const card = computed(() => props.cards[index.value])
const content = ref(null)
const copied = ref(-1)

async function copy() {
  const position = index.value
  try {
    await navigator.clipboard.writeText(card.value.text)
  } catch {
    if (position !== index.value || !content.value) return
    content.value.focus()
    content.value.select()
    try {
      if (!document.execCommand('copy')) throw new Error()
    } catch {
      ElMessage.info('已选中接单信息，请手动复制')
      return
    }
  }
  copied.value = position
}
</script>

<style scoped>
.claim-heading, .claim-actions, .claim-pager { display: flex; align-items: center; gap: 10px; }
.claim-heading { margin: 0 0 12px; color: var(--jc-ink); }
.claim-text { display: block; width: 100%; resize: vertical; min-height: 110px; height: min(374px, 54vh);
  padding: 12px 14px; line-height: 1.75; border: 1px solid #dbe2ec; border-radius: 8px; background: #f7f9fc;
  font-family: inherit; font-size: 13px; color: #253853; }
.claim-text:focus { outline: 2px solid var(--jc-brand, #29477f); }
.claim-actions { justify-content: end; flex-wrap: wrap; }
.claim-pager { margin-right: auto; font-variant-numeric: tabular-nums; }
.claim-pager :deep(.el-button) { padding: 7px; }
</style>
