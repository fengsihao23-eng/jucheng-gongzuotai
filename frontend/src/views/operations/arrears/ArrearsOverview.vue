<template>
  <div>
    <div class="jc-ar-head">
      <div>
        <div class="jc-ar-crumb">运营项目 › 项目总览 › 一键报警 › 欠款维护</div>
        <h1 class="jc-ar-title">欠款维护</h1>
        <p class="jc-ar-subtitle">三大欠费模块以卡片形式展示金额，下钻明细；催收进度入口在下方独立卡片区</p>
      </div>
    </div>

    <ArrearsActions page="A" />

    <div class="jc-ar-info-bar">
      <div class="jc-ar-info-left"><span class="jc-ar-info-dot"></span>欠费台账 · <b>只读快照</b></div>
      <div>
        当前期次 {{ activePeriod || '—' }} · 目录内 {{ state.source.files.length }} 期 · 每 2 小时自动检查 · 最近刷新 {{ syncedAt }}
        <button v-if="state.source.canManage" type="button" class="jc-ar-link" @click="state.source.open = true">目录与期次管理</button>
      </div>
    </div>

    <div v-if="state.source.lastError" class="jc-ar-error-bar">
      <span>{{ state.source.lastError }}</span>
      <el-button v-if="state.source.canManage" size="small" :loading="state.source.busy" @click="ctx.refreshLedger()">重新刷新</el-button>
    </div>

    <section class="jc-ar-module">
      <h2 class="jc-ar-section-title">欠费概况</h2>
      <div v-loading="state.overview.loading">
        <div v-if="cards.length" class="jc-ar-kpi-grid">
          <div v-for="card in cards" :key="card.key" class="jc-ar-kpi-card" role="button" tabindex="0"
               :aria-label="`${card.title}，查看明细`" @click="goCard(card)" @keyup.enter="goCard(card)">
            <div class="jc-ar-kpi-title">{{ card.title }}</div>
            <div class="jc-ar-kpi-value">{{ amountText(card.amount) }}<span class="jc-ar-kpi-unit">元</span></div>
            <div class="jc-ar-kpi-foot">{{ card.foot }}</div>
            <div class="jc-ar-kpi-links">
              <a class="jc-ar-kpi-link" href="javascript:void(0)" @click.stop.prevent="goCard(card)">查看明细 ›</a>
            </div>
          </div>
        </div>
        <el-empty v-else-if="!state.overview.loading" description="暂无符合条件的记录" :image-size="80" />
      </div>
    </section>

    <section class="jc-ar-module">
      <h2 class="jc-ar-section-title">催收进度</h2>
      <div class="jc-ar-entry-grid">
        <div v-for="entry in entries" :key="entry.op" class="jc-ar-entry-card" role="button" tabindex="0"
             :aria-label="entry.title" @click="goEntry(entry.op)" @keyup.enter="goEntry(entry.op)">
          <span class="jc-ar-entry-tag">{{ entry.tag }}</span>
          <div class="jc-ar-entry-title">{{ entry.title }}</div>
          <div class="jc-ar-entry-desc">{{ entry.desc }}</div>
          <div class="jc-ar-entry-link">进入催收进度 ›</div>
        </div>
      </div>
    </section>

    <ArrearsSourceDialog v-model="state.source.open" />
  </div>
</template>

<script setup>
import { computed, inject } from 'vue'
import { datetime } from '@/utils/format'
import { amountText } from './useArrears'
import ArrearsActions from './ArrearsActions.vue'
import ArrearsSourceDialog from './ArrearsSourceDialog.vue'

const emit = defineEmits(['navigate'])
const ctx = inject('arrearsWorkspace')
const { state } = ctx

const cards = computed(() => {
  const payload = state.overview.data
  if (!payload) return []
  const counts = payload.counts || {}
  return [
    {
      key: 'total', title: '总欠费', amount: payload.total, page: 'B', op: 'all',
      foot: `共 ${counts.total ?? 0} 条欠费记录 · 按「应补缴金额」列统计 · 电信 ${amountText(payload.telecom)} / 移动 ${amountText(payload.mobile)}`,
    },
    {
      key: 'telecom', title: '电信欠费', amount: payload.telecom, page: 'C', op: 'telecom',
      foot: `${counts.telecom ?? 0} 条欠费记录 · 欠款维护台账`,
    },
    {
      key: 'mobile', title: '移动欠费', amount: payload.mobile, page: 'D', op: 'mobile',
      foot: `${counts.mobile ?? 0} 条欠费记录 · 欠款维护台账`,
    },
  ]
})

const entries = [
  { op: 'telecom', tag: '电信运营商', title: '电信催收进度', desc: '查看并管理电信催收任务' },
  { op: 'mobile', tag: '移动运营商', title: '移动催收进度', desc: '查看并管理移动催收任务' },
]

const syncedAt = computed(() => state.source.syncedAt ? datetime(state.source.syncedAt) : '—')
const activePeriod = computed(() => state.source.activePeriod || state.overview.data?.period || '')

function goCard(card) {
  emit('navigate', { page: card.page, op: card.op })
}

function goEntry(op) {
  emit('navigate', { page: 'E', op })
}
</script>
