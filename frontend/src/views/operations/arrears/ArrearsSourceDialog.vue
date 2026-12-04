<template>
  <el-dialog :model-value="modelValue" title="欠费概况数据来源 · 目录与期次"
             class="jc-arrears-dialog" width="min(660px, calc(100vw - 32px))"
             align-center append-to-body :close-on-click-modal="false"
             @update:model-value="value => emit('update:modelValue', value)">
    <p class="jc-ar-form-note">
      欠费概况与欠费明细读取企业微盘<b>目录</b>下每期上传的 Excel 的「全量」sheet；与催收任务绑定的 Excel<b>完全独立</b>。
      目录里新增文件后，每天 08:30 自动取最新一期，也可在此手动刷新或查看历史期次。系统侧只读，不写回企微。
    </p>

    <el-form label-position="top" @submit.prevent="save">
      <el-form-item label="微盘目录 / 空间关键词">
        <el-input v-model="form.space_keywords" placeholder="如：一键报警项目情况（目录名或空间关键词）"
                  maxlength="100" aria-label="微盘目录" />
      </el-form-item>
      <el-form-item label="文件名关键词">
        <el-input v-model="form.keywords" placeholder="如：一键报警项目情况" maxlength="100"
                  aria-label="文件名关键词" />
      </el-form-item>
      <el-form-item label="启用每日同步">
        <el-switch v-model="form.enabled" aria-label="启用每日同步" />
      </el-form-item>
    </el-form>

    <div class="jc-ar-src-actions">
      <el-button type="primary" :loading="saving" @click="save">保存目录配置</el-button>
      <el-button :loading="source.busy" @click="refresh()">手动刷新（取最新一期）</el-button>
    </div>

    <div class="jc-ar-src-status">
      <span>当前生效：<b>{{ source.activeFileName || '尚未刷新' }}</b></span>
      <span>期次：<b>{{ source.activePeriod || '—' }}</b></span>
      <span>最近刷新：<b>{{ syncedAt }}</b></span>
    </div>
    <p v-if="source.lastError" class="jc-ar-src-error">{{ source.lastError }}</p>

    <h3 class="jc-ar-src-title">目录内已发现的期次（{{ source.files.length }}）</h3>
    <div v-if="source.files.length" class="jc-ar-period-list">
      <div v-for="file in source.files" :key="file.file_id" class="jc-ar-period-row">
        <span class="jc-ar-period-name">{{ file.file_name }}</span>
        <span class="jc-ar-period-tag">{{ file.period }}</span>
        <button type="button" class="jc-ar-link" :disabled="source.busy"
                @click="refresh(file.file_id)">查看此期</button>
      </div>
    </div>
    <el-empty v-else description="尚未发现文件，请先保存目录配置并手动刷新" :image-size="60" />

    <template #footer>
      <el-button @click="emit('update:modelValue', false)">关闭</el-button>
    </template>
  </el-dialog>
</template>

<script setup>
import { computed, inject, reactive, ref, watch } from 'vue'
import { datetime } from '@/utils/format'

const props = defineProps({ modelValue: { type: Boolean, default: false } })
const emit = defineEmits(['update:modelValue'])
const ctx = inject('arrearsWorkspace')
const source = ctx.state.source
const saving = ref(false)
const form = reactive({ space_keywords: '', keywords: '', enabled: true })

watch(() => props.modelValue, value => {
  if (!value) return
  form.space_keywords = source.directory
  form.keywords = source.keywords
  form.enabled = source.enabled
  ctx.loadSource(false)
}, { immediate: true })

const syncedAt = computed(() => source.syncedAt ? datetime(source.syncedAt) : '—')

async function save() {
  if (saving.value) return
  saving.value = true
  try {
    await ctx.saveLedgerSource({
      space_keywords: form.space_keywords.trim(),
      keywords: form.keywords.trim(),
      sheet_name: '全量',
      enabled: form.enabled,
    })
    await ctx.refresh()
  } finally {
    saving.value = false
  }
}

async function refresh(fileId = '') {
  await ctx.refreshLedger(fileId)
  await ctx.refresh()
}
</script>
