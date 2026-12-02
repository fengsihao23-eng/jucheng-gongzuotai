<template>
  <el-table-column label="最新跟进时间" width="140">
    <template #default="{ row }"><span class="jc-num">{{ datetime(row.latest_feedback?.created_at) }}</span></template>
  </el-table-column>
  <el-table-column :label="contentLabel" min-width="172" :show-overflow-tooltip="preview && overflowTooltip">
    <template #default="{ row }">
      <span :class="{ 'latest-followup-text jc-ellipsis': !preview }">
        {{ row.latest_feedback?.content || (sourceProgress && row.progress ? `原表 · ${row.progress}` : '—') }}
      </span>
    </template>
  </el-table-column>
</template>

<script setup>
import { datetime } from '@/utils/format'

defineProps({ contentLabel: { type: String, default: '最新跟进情况' }, sourceProgress: Boolean,
  preview: { type: Boolean, default: true } })
const overflowTooltip = {
  popperClass: 'latest-followup-tooltip',
  effect: 'light',
  hideAfter: 150,
  enterable: true,
  showArrow: false,
  popperOptions: { modifiers: [{ name: 'preventOverflow', options: { padding: 12 } }] },
}
</script>

<style>
.latest-followup-text { display: block; }
.latest-followup-tooltip {
  max-width: min(520px, calc(100vw - 24px));
  max-height: min(42dvh, 360px);
  overflow-y: auto;
  white-space: pre-wrap;
  overflow-wrap: anywhere;
}
</style>
