<!-- U17 + U20 · 小聚 AI 治理观测台（管理员）+ 我的主动数字员工早报/周检订阅（全员） -->
<template>
  <div class="jc-page gov-page">
    <PageHeader
      eyebrow="小聚智能引擎"
      :title="isAdmin ? '小聚治理与主动早报' : '我的主动数字员工订阅'"
      :desc="isAdmin ? '观测小聚运行效能、模型成本与 SHA-256 审计链完整度，并配置主动早报与风险巡检。' : '配置每日经营早报、周度风险巡检与异常告警，仅在你的账号权限范围内汇总数据。'"
    >
      <el-button v-if="assistant.available" @click="assistant.open()">进入全屏小聚</el-button>
      <el-button v-if="isAdmin && tab === 'overview'" :icon="Refresh" :loading="loadingOverview" @click="loadOverview">刷新观测</el-button>
    </PageHeader>

    <el-tabs v-model="tab" class="gov-tabs">
      <!-- ================= Tab 1: 运行与成本观测（管理员可见） ================= -->
      <el-tab-pane v-if="isAdmin" label="运行与成本观测" name="overview">
        <div class="ov-toolbar">
          <el-segmented v-model="days" :options="DAY_OPTIONS" @change="loadOverview" />
          <span v-if="overview?.generated_at" class="jc-muted jc-small">数据截至 {{ datetime(overview.generated_at) }}</span>
        </div>

        <el-alert
          v-if="overviewNotice"
          type="info"
          :closable="false"
          show-icon
          class="mb-16"
          :title="overviewNotice"
        />

        <!-- 核心 KPI 带 -->
        <div v-loading="loadingOverview" class="jc-grid c3 mb-16">
          <Kpi
            label="总任务数"
            :value="thousands(kpi.totalTasks)"
            unit="次"
            :hint="`近 ${days} 天 · 活跃用户 ${kpi.activeUsers} 人`"
          />
          <Kpi
            label="任务成功率"
            :value="kpi.successRateText"
            :progress="kpi.successRate"
            :hint="`成功 ${thousands(kpi.succeededTasks)} / 失败 ${thousands(kpi.failedTasks)}`"
          />
          <Kpi
            label="平均响应耗时"
            :value="kpi.avgLatencyText"
            :hint="`P95 ${kpi.p95LatencyText}`"
          />
          <Kpi
            label="快路径命中率"
            :value="kpi.fastPathText"
            :progress="kpi.fastPathRate"
            hint="低延迟直达业务查询占比"
          />
          <Kpi
            label="确认单采纳 / 修改率"
            :value="kpi.confirmAcceptText"
            :hint="`修改后再确认 ${kpi.confirmEditText} · 拒绝 ${kpi.confirmRejectText}`"
          />
          <Kpi
            label="估算模型费用"
            :value="kpi.costText"
            :hint="`累计 Token ${kpi.tokensText}`"
          />
        </div>

        <!-- 每日趋势 + 报错归因分布 -->
        <div class="jc-grid c3 mb-16">
          <Panel title="每日任务量与成功率趋势" :sub="`近 ${days} 天`" class="jc-span-2" :loading="loadingOverview">
            <Chart :option="trendOption" height="270px" :empty="!dailyTrend.length" empty-text="该时段暂无运行记录" />
          </Panel>
          <Panel title="报错归因分布" :sub="errorTotal ? `共 ${errorTotal} 次异常` : '无异常记录'" :loading="loadingOverview">
            <Chart :option="errorOption" height="190px" :empty="!errorReasons.length" empty-text="近周期无报错记录" />
            <div v-if="errorReasons.length" class="err-list">
              <div v-for="e in errorReasons.slice(0, 5)" :key="e.reason" class="err-row">
                <span class="jc-ellipsis" :title="e.reason">{{ e.reason }}</span>
                <b class="jc-num">{{ e.count }}</b>
              </div>
            </div>
          </Panel>
        </div>

        <!-- 各模型性能对比表 -->
        <Panel title="各模型性能与成本对比" sub="按调用量排序" :padding="false" :loading="loadingOverview" class="mb-16">
          <el-table :data="modelRows" empty-text="暂无模型调用统计">
            <el-table-column label="模型" min-width="190">
              <template #default="{ row }">
                <b>{{ row.name || row.model }}</b>
                <div v-if="row.name && row.model && row.name !== row.model" class="jc-mono jc-muted jc-small">{{ row.model }}</div>
              </template>
            </el-table-column>
            <el-table-column label="任务数" width="100" align="right">
              <template #default="{ row }"><span class="jc-num">{{ thousands(row.calls) }}</span></template>
            </el-table-column>
            <el-table-column label="成功率" width="110" align="right">
              <template #default="{ row }">
                <StatusPill :text="fmtPct(row.success_rate)" :tone="row.success_rate >= 0.9 ? 'up' : row.success_rate >= 0.75 ? 'warn' : 'down'" />
              </template>
            </el-table-column>
            <el-table-column label="平均耗时" width="110" align="right">
              <template #default="{ row }"><span class="jc-num">{{ fmtLatency(row.avg_latency_ms) }}</span></template>
            </el-table-column>
            <el-table-column label="累计 Token" width="130" align="right">
              <template #default="{ row }"><span class="jc-num">{{ fmtTokens(row.total_tokens) }}</span></template>
            </el-table-column>
            <el-table-column label="估算费用" width="115" align="right">
              <template #default="{ row }"><span class="jc-num">¥{{ Number(row.cost_cny || 0).toFixed(2) }}</span></template>
            </el-table-column>
          </el-table>
        </Panel>

        <!-- 高频业务能力 TOP 20 + 部门活跃排行 -->
        <div class="jc-grid c2">
          <Panel title="高频业务能力 TOP 20" :sub="`展示前 ${topCapabilities.length} 项`" :padding="false" :loading="loadingOverview">
            <el-table :data="topCapabilities" max-height="420" empty-text="暂无业务能力调用记录">
              <el-table-column label="#" width="48" align="center">
                <template #default="{ $index }"><span class="jc-num jc-muted">{{ $index + 1 }}</span></template>
              </el-table-column>
              <el-table-column label="业务能力" min-width="170">
                <template #default="{ row }">
                  <div class="jc-ellipsis" :title="row.label || row.operation_id"><b>{{ row.label || row.operation_id }}</b></div>
                  <div v-if="row.operation_id" class="jc-mono jc-muted jc-small">{{ row.operation_id }}</div>
                </template>
              </el-table-column>
              <el-table-column label="调用次数" width="130">
                <template #default="{ row }">
                  <div class="rank-bar-cell">
                    <span class="jc-num">{{ thousands(row.calls) }}</span>
                    <div class="rank-bar"><i :style="{ width: Math.max(6, Math.round((row.calls / maxCapCalls) * 100)) + '%' }" /></div>
                  </div>
                </template>
              </el-table-column>
              <el-table-column label="成功率" width="84" align="right">
                <template #default="{ row }"><span class="jc-num">{{ fmtPct(row.success_rate) }}</span></template>
              </el-table-column>
            </el-table>
          </Panel>

          <Panel title="部门活跃排行" :sub="`近 ${days} 天使用分布`" :padding="false" :loading="loadingOverview">
            <el-table :data="deptRows" max-height="420" empty-text="暂无部门活跃数据">
              <el-table-column label="#" width="48" align="center">
                <template #default="{ $index }"><span class="jc-num jc-muted">{{ $index + 1 }}</span></template>
              </el-table-column>
              <el-table-column label="部门" min-width="140" prop="department" />
              <el-table-column label="活跃人数" width="90" align="right">
                <template #default="{ row }"><span class="jc-num">{{ row.active_users }}</span></template>
              </el-table-column>
              <el-table-column label="任务数" width="120">
                <template #default="{ row }">
                  <div class="rank-bar-cell">
                    <span class="jc-num">{{ thousands(row.tasks) }}</span>
                    <div class="rank-bar up"><i :style="{ width: Math.max(6, Math.round((row.tasks / maxDeptTasks) * 100)) + '%' }" /></div>
                  </div>
                </template>
              </el-table-column>
              <el-table-column label="人均" width="76" align="right">
                <template #default="{ row }"><span class="jc-num">{{ row.active_users ? (row.tasks / row.active_users).toFixed(1) : '—' }}</span></template>
              </el-table-column>
            </el-table>
          </Panel>
        </div>
      </el-tab-pane>

      <!-- ================= Tab 2: SHA-256 审计链验真（管理员可见） ================= -->
      <el-tab-pane v-if="isAdmin" label="SHA-256 审计链验真" name="audit">
        <Panel title="防篡改审计哈希链状态" sub="逐条校验小聚敏感操作与业务确认单的 SHA-256 链式签名完整性">
          <template #extra>
            <el-button type="primary" :icon="DocumentChecked" :loading="verifying" @click="verifyAuditChain">
              一键全量验真
            </el-button>
          </template>

          <el-alert
            v-if="auditNotice"
            type="info"
            :closable="false"
            show-icon
            class="mb-16"
            :title="auditNotice"
          />

          <div class="jc-grid c3 mb-16">
            <div class="audit-stat-box">
              <span class="as-lbl">完整性状态</span>
              <div class="as-val">
                <StatusPill
                  v-if="auditState"
                  :text="auditState.valid ? '链式哈希完整可信' : '检测到链断或篡改异常'"
                  :tone="auditState.valid ? 'up' : 'down'"
                  dot
                />
                <StatusPill v-else text="待触发全量验真" tone="info" dot />
              </div>
              <small v-if="auditState?.verified_at" class="jc-muted">验真时间：{{ datetime(auditState.verified_at) }}</small>
            </div>
            <div class="audit-stat-box">
              <span class="as-lbl">审计链长度</span>
              <div class="as-val jc-num"><strong>{{ thousands(auditState?.chain_length ?? 0) }}</strong> 条记录</div>
              <small v-if="auditState?.duration_ms != null" class="jc-muted">本次校验耗时 {{ auditState.duration_ms }} ms</small>
            </div>
            <div class="audit-stat-box">
              <span class="as-lbl">异常断裂节点</span>
              <div class="as-val jc-num" :class="auditState?.broken_entries?.length ? 'jc-down' : 'jc-up'">
                <strong>{{ auditState?.broken_entries?.length ?? 0 }}</strong> 处
              </div>
              <small class="jc-muted">基于 SHA-256 前置哈希串联校验</small>
            </div>
          </div>

          <div class="hash-card">
            <div class="hash-row">
              <span class="hash-lbl">最新区块哈希指纹（Head SHA-256）</span>
              <div class="hash-val-wrap">
                <code class="hash-code">{{ auditState?.latest_hash || '尚未读取，请点击右上角「一键全量验真」' }}</code>
                <el-button v-if="auditState?.latest_hash" size="small" text @click="copyText(auditState.latest_hash)">复制</el-button>
              </div>
            </div>
            <div v-if="auditState?.genesis_hash" class="hash-row">
              <span class="hash-lbl">创世节点指纹（Genesis SHA-256）</span>
              <code class="hash-code muted">{{ auditState.genesis_hash }}</code>
            </div>
          </div>

          <div v-if="auditState?.broken_entries?.length" class="mt-16">
            <el-alert type="error" :closable="false" show-icon class="mb-8" title="发现以下审计链哈希不匹配节点，请立即核查数据库操作日志！" />
            <el-table :data="auditState.broken_entries">
              <el-table-column label="记录 ID" width="110" prop="id" />
              <el-table-column label="原因" min-width="180" prop="reason" />
              <el-table-column label="预期哈希" min-width="220">
                <template #default="{ row }"><code class="jc-mono">{{ row.expected_hash || '—' }}</code></template>
              </el-table-column>
              <el-table-column label="实际哈希" min-width="220">
                <template #default="{ row }"><code class="jc-mono jc-down">{{ row.actual_hash || '—' }}</code></template>
              </el-table-column>
            </el-table>
          </div>
        </Panel>
      </el-tab-pane>

      <!-- ================= Tab 3: 我的主动数字员工订阅（全员可用） ================= -->
      <el-tab-pane label="我的主动数字员工订阅" name="proactive">
        <el-alert
          v-if="subNotice"
          type="info"
          :closable="false"
          show-icon
          class="mb-16"
          :title="subNotice"
        />

        <div class="jc-grid c2 mb-16" v-loading="loadingSub">
          <!-- 左侧：订阅策略配置 -->
          <Panel title="推送策略与周期配置" sub="严格按你本人账号的数据与业务权限汇总，绝不越权读取">
            <template #extra>
              <el-button type="primary" size="small" :loading="savingSub" @click="saveSubscription">保存配置</el-button>
            </template>

            <div class="sub-stack">
              <!-- 每日早报 -->
              <div class="sub-block">
                <div class="sub-row">
                  <div>
                    <b>每日经营早报</b>
                    <small>工作日定时汇总待办事项、回款动态与重点项目变化</small>
                  </div>
                  <el-switch v-model="subForm.daily_brief_enabled" />
                </div>
                <div v-if="subForm.daily_brief_enabled" class="sub-opts">
                  <span>推送时段（每小时 05 分派发）</span>
                  <el-select v-model="subForm.daily_brief_hour" size="small" style="width: 116px">
                    <el-option v-for="h in HOUR_SLOTS" :key="h" :value="h" :label="`${String(h).padStart(2, '0')}:05`" />
                  </el-select>
                </div>
              </div>

              <!-- 周度风险巡检 -->
              <div class="sub-block">
                <div class="sub-row">
                  <div>
                    <b>周度风险巡检</b>
                    <small>自动扫描项目延期、高额逾期回款与长期未闭环工单（08:30 派发）</small>
                  </div>
                  <el-switch v-model="subForm.weekly_risk_enabled" />
                </div>
                <div v-if="subForm.weekly_risk_enabled" class="sub-opts">
                  <span>巡检周几</span>
                  <el-select v-model="subForm.weekly_risk_weekday" size="small" style="width: 108px">
                    <el-option v-for="w in WEEKDAYS" :key="w.value" :value="w.value" :label="w.label" />
                  </el-select>
                </div>
              </div>

              <!-- 实时异常告警 -->
              <div class="sub-block">
                <div class="sub-row">
                  <div>
                    <b>实时异常告警</b>
                    <small>关注范围内的逾期、延期或巡检离线触发阈值时及时提醒</small>
                  </div>
                  <el-switch v-model="subForm.anomaly_alert_enabled" />
                </div>
              </div>

              <!-- 推送渠道 -->
              <div class="sub-block">
                <div class="sub-row">
                  <div>
                    <b>推送渠道</b>
                    <small>选择接收早报与风险巡检的消息触达通道</small>
                  </div>
                </div>
                <div class="sub-opts">
                  <el-checkbox v-model="subForm.channel_workbench">工作台消息通知</el-checkbox>
                  <el-checkbox v-model="subForm.channel_wecom">企业微信消息</el-checkbox>
                </div>
              </div>
            </div>
          </Panel>

          <!-- 右侧：立即试跑预览 -->
          <Panel title="立即试跑预览" sub="按当前账号权限实时生成一份预览报告，不发送群消息">
            <template #extra>
              <el-select v-model="triggerKind" size="small" style="width: 132px">
                <el-option value="daily" label="每日经营早报" />
                <el-option value="weekly" label="周度风险巡检" />
              </el-select>
              <el-button type="primary" size="small" :icon="Bell" :loading="triggering" @click="runPreview">
                立即试跑预览一次
              </el-button>
            </template>

            <div v-if="triggering" class="preview-loading" role="status">
              <el-icon class="is-loading" :size="22"><Loading /></el-icon>
              <span>小聚正在按你的账号权限汇总数据并生成预览报告…</span>
            </div>

            <div v-else-if="previewReport" class="preview-result">
              <div class="pr-meta">
                <StatusPill :text="previewReport.kindLabel" tone="brand" />
                <span v-if="previewReport.generated_at" class="jc-muted jc-small">{{ datetime(previewReport.generated_at) }}</span>
                <span class="jc-spacer" />
                <el-button size="small" text @click="copyText(previewReport.content)">复制全文</el-button>
                <el-button v-if="assistant.available" size="small" type="primary" plain @click="continueInXiaoju">
                  带入小聚追问
                </el-button>
              </div>
              <div class="pr-body">
                <ReplyContent :text="previewReport.content" />
              </div>
            </div>

            <div v-else class="preview-empty">
              <p>点击右上角「立即试跑预览一次」，立即查看当前账号权限范围内的早报或周度风险巡检效果。</p>
              <small>预览结果仅对你本人可见，不会向他人或群聊推送。</small>
            </div>
          </Panel>
        </div>
      </el-tab-pane>
    </el-tabs>
  </div>
</template>

<script setup>
import { computed, onMounted, reactive, ref, watch } from 'vue'
import { ElMessage } from 'element-plus'
import { Bell, DocumentChecked, Loading, Refresh } from '@element-plus/icons-vue'
import api from '@/api/client'
import { useAuth } from '@/store/auth'
import { useAssistant } from '@/store/assistant'
import { baseGrid } from '@/utils/chart'
import { datetime, thousands } from '@/utils/format'
import ReplyContent from '@/views/xiaoju/ReplyContent.vue'

const auth = useAuth()
const assistant = useAssistant()
const isAdmin = computed(() => Boolean(auth.profile?.is_admin))

const DAY_OPTIONS = [
  { label: '近 7 天', value: 7 },
  { label: '近 14 天', value: 14 },
  { label: '近 30 天', value: 30 },
]
const HOUR_SLOTS = [7, 8, 9, 10, 11, 14, 17, 18, 20]
const ERROR_LABELS = {
  timeout: '响应超时',
  rate_limit: '触发限流',
  permission: '权限受限',
  validation: '参数校验',
  model_error: '模型异常',
  cancelled: '用户取消',
}
const WEEKDAYS = [
  { value: 1, label: '每周一' },
  { value: 2, label: '每周二' },
  { value: 3, label: '每周三' },
  { value: 4, label: '每周四' },
  { value: 5, label: '每周五' },
  { value: 6, label: '每周六' },
  { value: 7, label: '每周日' },
]

const tab = ref(isAdmin.value ? 'overview' : 'proactive')
watch(isAdmin, (admin) => {
  if (!admin && tab.value !== 'proactive') tab.value = 'proactive'
})

// ---------------- Tab 1: 运行与成本观测 ----------------
const days = ref(14)
const loadingOverview = ref(false)
const overviewNotice = ref('')
const overview = ref(null)

function fmtPct(v) {
  if (v === null || v === undefined || Number.isNaN(Number(v))) return '—'
  const n = Number(v)
  const pct = n <= 1 ? n * 100 : n
  return pct.toFixed(1) + '%'
}
function fmtLatency(ms) {
  const n = Number(ms)
  if (!Number.isFinite(n) || n <= 0) return '—'
  return n >= 1000 ? (n / 1000).toFixed(2) + ' s' : Math.round(n) + ' ms'
}
function fmtTokens(n) {
  const v = Number(n || 0)
  if (v >= 1e6) return (v / 1e6).toFixed(2) + 'M'
  if (v >= 1e3) return (v / 1e3).toFixed(1) + 'K'
  return String(Math.round(v))
}

const kpi = computed(() => {
  const s = overview.value?.summary || overview.value?.kpi || overview.value || {}
  const total = Number(s.total_tasks ?? s.tasks_total ?? 0)
  const succeeded = Number(s.succeeded_tasks ?? s.tasks_succeeded ?? 0)
  const failed = Number(s.failed_tasks ?? s.tasks_failed ?? Math.max(0, total - succeeded))
  const rawSucc = s.effective_success_rate != null
    ? Number(s.effective_success_rate)
    : (s.success_rate != null ? Number(s.success_rate) : (total ? succeeded / total : 0))
  const successRate = rawSucc > 1 ? rawSucc / 100 : rawSucc
  const rawFast = Number(s.fastpath_rate ?? s.fast_path_rate ?? s.fastpath_hit_rate ?? 0)
  const fastPathRate = rawFast > 1 ? rawFast / 100 : rawFast
  const totalTokens = Number(s.total_tokens ?? ((s.input_tokens || 0) + (s.output_tokens || 0)))
  const cost = Number(s.est_cost_cny ?? s.estimated_cost_cny ?? s.cost_cny ?? s.estimated_cost ?? 0)
  return {
    totalTasks: total,
    succeededTasks: succeeded,
    failedTasks: failed,
    activeUsers: Number(s.active_users ?? 0),
    successRate,
    successRateText: total ? fmtPct(successRate) : '—',
    avgLatencyText: fmtLatency(s.avg_latency_ms),
    p95LatencyText: fmtLatency(s.p95_latency_ms),
    fastPathRate,
    fastPathText: total ? fmtPct(fastPathRate) : '—',
    confirmAcceptText: s.confirm_accept_rate != null ? fmtPct(s.confirm_accept_rate) : '—',
    confirmEditText: s.confirm_edit_rate != null ? fmtPct(s.confirm_edit_rate) : '—',
    confirmRejectText: s.confirm_reject_rate != null ? fmtPct(s.confirm_reject_rate) : '—',
    costText: '¥' + cost.toFixed(2),
    tokensText: fmtTokens(totalTokens),
  }
})

const dailyTrend = computed(() => {
  const list = overview.value?.daily_trend || overview.value?.trend || []
  return Array.isArray(list) ? list : []
})
const trendOption = computed(() => ({
  grid: baseGrid({ top: 34, right: 36 }),
  tooltip: { trigger: 'axis' },
  legend: { top: 0, right: 8 },
  xAxis: { type: 'category', data: dailyTrend.value.map(d => String(d.date || '').slice(5)) },
  yAxis: [
    { type: 'value', name: '任务数', minInterval: 1 },
    { type: 'value', name: '成功率%', min: 0, max: 100, axisLabel: { formatter: '{value}%' } },
  ],
  series: [
    { name: '任务数', type: 'bar', barMaxWidth: 22, data: dailyTrend.value.map(d => Number(d.tasks ?? d.total ?? d.calls ?? 0)) },
    {
      name: '成功率',
      type: 'line',
      yAxisIndex: 1,
      smooth: false,
      data: dailyTrend.value.map(d => {
        const cnt = Number(d.tasks ?? d.total ?? d.calls ?? 0)
        const rawRate = d.success_rate != null ? Number(d.success_rate) : (cnt ? Number(d.succeeded || 0) / cnt : 0)
        return Number((rawRate <= 1 ? rawRate * 100 : rawRate).toFixed(1))
      }),
    },
  ],
}))

const errorReasons = computed(() => {
  const raw = overview.value?.error_reasons || overview.value?.error_breakdown || overview.value?.errors || []
  const labelOf = (key) => ERROR_LABELS[String(key || '').toLowerCase()] || key || '未知异常'
  if (Array.isArray(raw)) {
    return raw.map(item => ({
      reason: labelOf(item.reason || item.category || item.error_type || item.name),
      count: Number(item.count ?? item.value ?? 0),
    })).filter(i => i.count > 0)
  }
  return Object.entries(raw || {}).map(([reason, count]) => ({ reason: labelOf(reason), count: Number(count || 0) })).filter(i => i.count > 0)
})
const errorTotal = computed(() => errorReasons.value.reduce((acc, i) => acc + i.count, 0))
const errorOption = computed(() => ({
  color: ['#a63d32', '#a8741a', '#4a6382', '#7d8aa6', '#b0894f', '#5d7f73'],
  tooltip: { trigger: 'item', formatter: '{b}: {c} ({d}%)' },
  series: [{
    type: 'pie',
    radius: ['46%', '72%'],
    center: ['50%', '50%'],
    label: { show: false },
    data: errorReasons.value.map(e => ({ name: e.reason, value: e.count })),
  }],
}))

const modelRows = computed(() => {
  const list = overview.value?.models || overview.value?.by_model || []
  return Array.isArray(list) ? list.map(m => {
    const rawRate = m.effective_success_rate ?? m.success_rate
    return {
      model: m.model || m.model_id || '',
      name: m.name || m.model_name || m.model || '',
      calls: Number(m.calls ?? m.tasks ?? m.count ?? 0),
      success_rate: rawRate != null ? (Number(rawRate) > 1 ? Number(rawRate) / 100 : Number(rawRate)) : 1,
      avg_latency_ms: Number(m.avg_latency_ms ?? m.latency_ms ?? 0),
      total_tokens: Number(m.total_tokens ?? ((m.input_tokens || 0) + (m.output_tokens || 0))),
      cost_cny: Number(m.est_cost_cny ?? m.cost_cny ?? m.estimated_cost_cny ?? m.cost ?? 0),
    }
  }) : []
})

const topCapabilities = computed(() => {
  const list = overview.value?.top_capabilities || overview.value?.top_operations || overview.value?.capabilities || []
  return Array.isArray(list) ? list.slice(0, 20).map(c => {
    const op = c.operation_id || c.operation || c.code || ''
    return {
      operation_id: op,
      label: c.label || c.title || c.name || op || '未命名能力',
      calls: Number(c.calls ?? c.count ?? 0),
      success_rate: c.success_rate != null ? Number(c.success_rate) : 1,
    }
  }) : []
})
const maxCapCalls = computed(() => Math.max(1, ...topCapabilities.value.map(c => c.calls)))

const deptRows = computed(() => {
  const list = overview.value?.departments || overview.value?.by_department || []
  return Array.isArray(list) ? list.map(d => ({
    department: d.department || d.dept_name || d.name || '未分配部门',
    active_users: Number(d.active_users ?? d.users ?? 0),
    tasks: Number(d.tasks ?? d.calls ?? d.count ?? 0),
  })) : []
})
const maxDeptTasks = computed(() => Math.max(1, ...deptRows.value.map(d => d.tasks)))

async function loadOverview() {
  if (!isAdmin.value) return
  loadingOverview.value = true
  overviewNotice.value = ''
  try {
    overview.value = await api.get('/assistant/governance/overview', { days: days.value }, { silent: true })
  } catch {
    overview.value = null
    overviewNotice.value = '治理观测后端接口暂未启用，待服务端集成后自动呈现全量指标与成本报表。'
  } finally {
    loadingOverview.value = false
  }
}

// ---------------- Tab 2: SHA-256 审计链验真 ----------------
const verifying = ref(false)
const auditNotice = ref('')
const auditState = ref(null)

async function verifyAuditChain() {
  if (!isAdmin.value || verifying.value) return
  verifying.value = true
  auditNotice.value = ''
  try {
    const res = await api.post('/assistant/governance/audit-verify', {}, { silent: true, timeout: 60000 })
    const rawBroken = res?.broken_entries || res?.anomalies || res?.errors
    const brokenEntries = Array.isArray(rawBroken)
      ? rawBroken
      : Array.isArray(res?.broken_ids)
        ? res.broken_ids.map(id => ({ id, reason: '哈希链校验不匹配', expected_hash: '—', actual_hash: '—' }))
        : []
    auditState.value = {
      valid: Boolean(res?.intact ?? res?.valid ?? res?.ok ?? true),
      chain_length: Number(res?.total_chained ?? res?.chain_length ?? res?.total_records ?? res?.verified ?? res?.checked ?? 0),
      latest_hash: res?.last_hash || res?.latest_hash || res?.head_hash || res?.tip_hash || '',
      genesis_hash: res?.genesis_hash || res?.first_hash || '',
      duration_ms: res?.duration_ms ?? null,
      verified_at: res?.verified_at || new Date().toISOString(),
      broken_entries: brokenEntries,
    }
    if (auditState.value.valid) ElMessage.success(`全量验真通过，共校验 ${auditState.value.chain_length} 条记录`)
    else ElMessage.warning('审计链验真发现异常节点，请立即核查明细')
  } catch (err) {
    auditNotice.value = err?.message || 'SHA-256 审计链验真失败，请稍后重试。'
  } finally {
    verifying.value = false
  }
}

// ---------------- Tab 3: 我的主动数字员工订阅 ----------------
const loadingSub = ref(false)
const savingSub = ref(false)
const triggering = ref(false)
const subNotice = ref('')
const triggerKind = ref('daily')
const previewReport = ref(null)
const subForm = reactive({
  daily_brief_enabled: false,
  daily_brief_hour: 8,
  weekly_risk_enabled: false,
  weekly_risk_weekday: 1,
  anomaly_alert_enabled: false,
  channel_workbench: true,
  channel_wecom: false,
})

async function loadSubscription() {
  loadingSub.value = true
  subNotice.value = ''
  try {
    const res = await api.get('/assistant/proactive/subscriptions', null, { silent: true })
    if (res && typeof res === 'object') {
      if (typeof res.daily_brief_enabled === 'boolean') subForm.daily_brief_enabled = res.daily_brief_enabled
      if (res.daily_brief_hour != null) subForm.daily_brief_hour = Number(res.daily_brief_hour)
      if (typeof res.weekly_risk_enabled === 'boolean') subForm.weekly_risk_enabled = res.weekly_risk_enabled
      if (res.weekly_risk_weekday != null) subForm.weekly_risk_weekday = Number(res.weekly_risk_weekday)
      if (typeof res.anomaly_alert_enabled === 'boolean') subForm.anomaly_alert_enabled = res.anomaly_alert_enabled
      if (typeof res.channel_workbench === 'boolean') subForm.channel_workbench = res.channel_workbench
      if (typeof res.channel_wecom === 'boolean') subForm.channel_wecom = res.channel_wecom
    }
  } catch (err) {
    subNotice.value = err?.message || '读取主动早报订阅配置失败，请稍后重试。'
  } finally {
    loadingSub.value = false
  }
}

async function saveSubscription() {
  savingSub.value = true
  try {
    const updated = await api.put('/assistant/proactive/subscriptions', {
      daily_brief_enabled: subForm.daily_brief_enabled,
      daily_brief_hour: Number(subForm.daily_brief_hour),
      weekly_risk_enabled: subForm.weekly_risk_enabled,
      weekly_risk_weekday: Number(subForm.weekly_risk_weekday),
      anomaly_alert_enabled: subForm.anomaly_alert_enabled,
      channel_workbench: subForm.channel_workbench,
      channel_wecom: subForm.channel_wecom,
    }, { silent: true })
    if (updated && typeof updated === 'object') {
      subForm.daily_brief_hour = Number(updated.daily_brief_hour ?? subForm.daily_brief_hour)
      subForm.weekly_risk_weekday = Number(updated.weekly_risk_weekday ?? subForm.weekly_risk_weekday)
    }
    ElMessage.success('主动数字员工订阅配置已保存')
  } catch (err) {
    ElMessage.warning(err?.message || '配置保存失败，请检查参数后重试')
  } finally {
    savingSub.value = false
  }
}

async function runPreview() {
  if (triggering.value) return
  triggering.value = true
  try {
    const res = await api.post('/assistant/proactive/trigger', {
      kind: triggerKind.value,
      deliver: false,
    }, { silent: true, timeout: 60000 })
    const reportObj = res?.report && typeof res.report === 'object' ? res.report : null
    const content = (typeof reportObj?.markdown === 'string' && reportObj.markdown)
      || (typeof res?.markdown === 'string' && res.markdown)
      || (typeof res?.content === 'string' && res.content)
      || (typeof res?.report === 'string' && res.report)
      || (typeof res?.message === 'string' && res.message)
      || ''
    previewReport.value = {
      kind: triggerKind.value,
      kindLabel: reportObj?.title || (triggerKind.value === 'daily' ? '每日经营早报（试跑预览）' : '周度风险巡检（试跑预览）'),
      content: content || '本次试跑已完成，当前权限范围内暂无异常或新增提醒事项。',
      generated_at: reportObj?.generated_at || res?.generated_at || new Date().toISOString(),
    }
  } catch (err) {
    ElMessage.warning(err?.message || '试跑预览失败，请稍后再试')
  } finally {
    triggering.value = false
  }
}

function continueInXiaoju() {
  if (!previewReport.value?.content) return
  assistant.openDraft(`请基于刚生成的${previewReport.value.kindLabel}，帮我进一步拆解最优先处理的 3 件事并给出行动建议：\n\n${previewReport.value.content.slice(0, 3000)}`)
}

async function copyText(text) {
  try {
    await navigator.clipboard.writeText(String(text || ''))
    ElMessage.success('已复制到剪贴板')
  } catch {
    ElMessage.warning('复制失败，请手动选中复制')
  }
}

watch(tab, (t) => {
  if (t === 'overview' && isAdmin.value && !overview.value) loadOverview()
  if (t === 'audit' && isAdmin.value && !auditState.value) verifyAuditChain()
  if (t === 'proactive') loadSubscription()
})

onMounted(() => {
  if (isAdmin.value) loadOverview()
  loadSubscription()
})
</script>

<style scoped>
.ov-toolbar {
  display: flex;
  align-items: center;
  justify-content: space-between;
  flex-wrap: wrap;
  gap: 10px;
  margin-bottom: 14px;
}
.err-list {
  margin-top: 8px;
  border-top: 1px solid var(--jc-line-2);
  padding-top: 8px;
  display: flex;
  flex-direction: column;
  gap: 6px;
}
.err-row {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 10px;
  font-size: 12.5px;
  color: var(--jc-ink-2);
}
.rank-bar-cell {
  display: flex;
  align-items: center;
  gap: 8px;
}
.rank-bar-cell span { min-width: 34px; text-align: right; font-size: 12.5px; }
.rank-bar {
  flex: 1;
  height: 6px;
  border-radius: 999px;
  background: var(--jc-line-2);
  overflow: hidden;
}
.rank-bar i { display: block; height: 100%; border-radius: 999px; background: var(--jc-brand); }
.rank-bar.up i { background: var(--jc-up); }

/* SHA-256 审计链 */
.audit-stat-box {
  padding: 14px 16px;
  border: 1px solid var(--jc-line);
  border-radius: 10px;
  background: var(--jc-surface-2);
  display: flex;
  flex-direction: column;
  gap: 6px;
}
.as-lbl { font-size: 12px; color: var(--jc-ink-3); }
.as-val { font-size: 14px; color: var(--jc-ink); }
.as-val strong { font-size: 24px; color: var(--jc-brand); margin-right: 4px; }
.as-val.jc-up strong { color: var(--jc-up); }
.as-val.jc-down strong { color: var(--jc-down); }

.hash-card {
  padding: 14px 16px;
  border: 1px solid var(--jc-line);
  border-radius: 10px;
  background: #fbfaf7;
  display: flex;
  flex-direction: column;
  gap: 12px;
}
.hash-row { display: flex; flex-direction: column; gap: 5px; }
.hash-lbl { font-size: 12px; color: var(--jc-ink-3); }
.hash-val-wrap { display: flex; align-items: center; gap: 8px; flex-wrap: wrap; }
.hash-code {
  display: inline-block;
  padding: 6px 10px;
  border-radius: 6px;
  background: var(--jc-surface);
  border: 1px solid var(--jc-line);
  color: var(--jc-brand);
  font-family: ui-monospace, SFMono-Regular, Consolas, monospace;
  font-size: 12px;
  word-break: break-all;
}
.hash-code.muted { color: var(--jc-ink-2); }

/* 主动数字员工订阅 */
.sub-stack { display: flex; flex-direction: column; gap: 12px; }
.sub-block {
  padding: 12px 14px;
  border: 1px solid var(--jc-line);
  border-radius: 10px;
  background: var(--jc-surface-2);
}
.sub-row {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
}
.sub-row b { display: block; font-size: 14px; color: var(--jc-ink); }
.sub-row small { display: block; margin-top: 2px; font-size: 12px; color: var(--jc-ink-3); }
.sub-opts {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 10px;
  margin-top: 10px;
  padding-top: 10px;
  border-top: 1px dashed var(--jc-line);
  font-size: 12.5px;
  color: var(--jc-ink-2);
}

.preview-loading {
  display: flex;
  flex-direction: column;
  align-items: center;
  justify-content: center;
  gap: 10px;
  padding: 60px 16px;
  color: var(--jc-ink-3);
  font-size: 13px;
}
.preview-empty {
  text-align: center;
  padding: 64px 20px;
  color: var(--jc-ink-3);
}
.preview-empty p { margin: 0 0 8px; font-size: 13.5px; color: var(--jc-ink-2); line-height: 1.65; }
.preview-empty small { font-size: 12px; }
.preview-result { display: flex; flex-direction: column; gap: 10px; }
.pr-meta { display: flex; align-items: center; gap: 8px; flex-wrap: wrap; }
.pr-body {
  max-height: 460px;
  overflow-y: auto;
  padding: 14px 16px;
  border: 1px solid var(--jc-line);
  border-radius: 10px;
  background: var(--jc-surface-2);
}
.pr-body :deep(.md) { font-size: 13.5px; line-height: 1.72; }
</style>
