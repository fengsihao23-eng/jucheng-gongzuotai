<template>
  <div class="jc-page patrol">
    <header class="patrol-header">
      <div>
        <router-link class="parent-link" to="/technical-orders">技术部工单</router-link>
        <h1>一键报警无人值守</h1>
        <p>教育安全督导平台<span v-if="latest"> · 最近成功 {{ time(latest) }}</span><span v-if="summary?.collector?.paired"> · {{ summary.collector.connected ? '采集电脑已连接' : '采集电脑等待连接' }}</span></p>
        <p v-if="summary?.school_scope" class="school-scope" :title="summary.school_scope.file_name">仅统计一键报警平台中台账判定为“已安装”且有有效 IP 的点位 · {{ formatCount(summary.school_scope.installed) }} 行</p>
      </div>
      <div class="actions">
        <el-button v-if="summary?.can_manage" :icon="Monitor" @click="collectorOpen = true">采集端</el-button>
        <el-button v-if="summary?.can_manage" :icon="UserFilled" @click="openPeople">参与人员</el-button>
        <el-button :icon="Refresh" :loading="loading" aria-label="刷新巡检数据" @click="refresh()">刷新</el-button>
        <el-button type="primary" :icon="Download" :disabled="!latest" :loading="downloading" @click="download">下载 Excel</el-button>
      </div>
    </header>

    <el-alert v-if="error" :title="error" type="error" show-icon :closable="false" />
    <el-alert v-else-if="summary && healthMessage" :title="healthMessage" type="warning" show-icon :closable="false" />
    <template v-if="summary">
      <section class="metrics" aria-label="巡检汇总">
        <button v-for="metric in metricCards" :key="metric.kind" type="button" :class="['metric', metric.kind]"
                :aria-pressed="focus === metric.kind" @click="browseDetails(metric.kind)">
          <span class="metric-label"><el-icon><component :is="metric.icon" /></el-icon>{{ metric.title }}</span>
          <span class="metric-value">{{ formatCount(metric.value) }} <small v-if="metric.value != null">{{ metric.unit }}</small></span>
          <span v-if="metric.note" class="metric-foot">{{ metric.note }}</span>
        </button>
      </section>

      <div class="charts">
        <section class="jc-card graphic" aria-labelledby="patrol-composition-title">
          <h2 id="patrol-composition-title">设备在线分布</h2>
          <div class="legend"><span><i class="ok" />在线</span><span><i class="red" />离线</span></div>
          <div v-for="row in deviceRows" :key="row.kind" class="distribution">
            <strong>{{ row.label }}</strong>
            <div class="stack" aria-hidden="true">
              <i class="ok" :style="{ width: width(row.online, row.detected) }" />
              <i class="red" :style="{ width: width(row.offline, row.detected) }" />
            </div>
            <div class="distribution-detail"><span>在线 {{ formatCount(row.online) }}</span><span>离线 {{ formatCount(row.offline) }}</span></div>
          </div>
        </section>
        <section class="jc-card graphic" aria-labelledby="patrol-workflow-title">
          <h2 id="patrol-workflow-title">处理状态统计</h2>
          <div v-if="!workflowStats.length" class="empty-content">等待巡检数据</div>
          <div v-for="row in workflowStats" :key="row.key" class="workflow-stat">
            <div class="workflow-stat-head"><span>{{ row.label }}</span><b>{{ formatCount(row.value) }}</b></div>
            <div class="stack workflow-stat-bar" role="img" :aria-label="row.label + ' ' + formatCount(row.value) + ' 条'">
              <i :class="row.color" :style="{ width: width(row.value, workflowPeak) }" />
            </div>
          </div>
        </section>
      </div>

      <section ref="detailsPanel" class="jc-card details" aria-labelledby="patrol-detail-title">
        <div class="details-header">
          <div class="details-heading">
            <h2 id="patrol-detail-title">{{ historyView ? '历史事件' : '巡检明细' }}</h2>
            <span>{{ formatCount(records.total) }} {{ historyView ? '条' : '个点位' }}<span v-if="!historyView && summary.pending"> · {{ formatCount(summary.pending) }} 条待复核</span></span>
          </div>
          <el-popover placement="bottom-end" :width="390" trigger="click" popper-class="patrol-rules-popover">
            <template #reference>
              <el-button class="rules-button" link aria-label="查看巡检口径说明">口径说明</el-button>
            </template>
            <div class="rules-content">
              <strong>巡检口径</strong>
              <p>只统计「阳江市教育局一键报警平台」返回的设备，并要求台账“结果判定”为“已安装”且设备有有效 IP。撤校、未安装、欠费拆机、重复、无 IP 的设备不纳入。</p>
              <p>“摄像头”沿用视频监控点口径，包含该接口返回的摄像头和录像机。“录像机”和“报警盒”分别统计编码设备接口中对应的设备。在线分布只计算已明确在线或离线的设备。</p>
              <p>监控点和录像机以最近一次成功巡检返回的资源编码为准。在线状态为 0 记为离线，后续返回 1 记为已恢复。查询失败时保留上一次成功结果。</p>
              <p>巡检明细按点位显示当前待处理的离线和未录制记录。离线数量只计三类设备中明确离线的台数。缺少平台数据时显示“—”。</p>
              <p>首次发现时间取海康返回的状态变更时间。同一点位多台设备离线时取最早的有效值，缺失时显示“—”。持续时间直接取平台的状态持续时长。仅未录制时显示摄像头的在线状态变更时间和时长。</p>
              <p>每个点位统一处理，设备筛选不拆分工单。恢复后自动归档，同一时间恢复的同一处点位计一次。人工恢复可由操作人或管理员撤回，平台确认恢复后锁定。上方设备数量仍按平台实际状态统计。</p>
            </div>
          </el-popover>
        </div>
        <div class="detail-controls">
          <el-tag v-if="focus" closable @close="browseDetails('')">{{ focusTitle }}</el-tag>
          <el-select v-model="deviceTypeFilter" placeholder="全部设备类型" aria-label="设备类型" @change="changeDeviceFilter">
            <el-option label="全部设备类型" value="" /><el-option label="摄像头" value="camera" />
            <el-option label="录像机" value="recorder" /><el-option label="报警盒" value="alarm_box" />
          </el-select>
          <el-select v-model="workflowFilter" placeholder="全部处理状态" aria-label="处理状态" @change="changeWorkflowFilter">
            <el-option label="全部处理状态" value="" />
            <el-option v-for="option in workflowOptions" :key="option.status" :label="option.label" :value="option.status" />
          </el-select>
          <el-input v-model.trim="keyword" clearable maxlength="100" placeholder="搜索学校、区域、IP 或编号"
                    aria-label="搜索巡检明细" @keyup.enter="resetPage" @clear="resetPage">
            <template #append><el-button :icon="Search" aria-label="执行搜索" @click="resetPage" /></template>
          </el-input>
        </div>
        <div v-if="!historyView && selectedRows.length" class="batch-controls">
          <span>已选 {{ selectedRows.length }} 个点位</span>
          <el-select v-model="batchStatus" aria-label="批量处理状态" placeholder="批量处理状态">
            <el-option v-for="option in batchOptions" :key="option.status" :label="option.label" :value="option.status" />
          </el-select>
          <el-button type="primary" :loading="batchBusy" :disabled="!batchStatus || workflowRequests.size > 0" @click="applyBatchStatus">应用到选中</el-button>
        </div>
        <div v-if="detailError" class="detail-error" role="alert">{{ detailError }}</div>
        <p v-if="records.duration_notice" class="duration-notice">{{ records.duration_notice }}</p>
        <el-table v-if="!historyView" key="active" :class="{ dense: tableWidth < 1400 }" v-loading="recordsLoading" :data="records.items" :empty-text="latest ? '该条件下没有记录' : '等待巡检数据'"
                  @selection-change="selectedRows = $event">
          <el-table-column type="selection" width="34" :selectable="canSelectRow" />
          <el-table-column v-if="columns.compact" label="点位明细">
            <template #default="{ row }">
              <div class="compact-site">
                <strong>{{ row.region }} · {{ row.school_name }}</strong>
                <div class="site-source">平台名称　{{ row.platform_name }}</div>
                <div class="site-devices">
                  <div v-for="d in devices" :key="d.key">
                    <span>{{ d.label }}</span>
                    <span>{{ row[d.key + '_ip'] }}</span>
                    <span :class="['status', stateClass[row[d.key + '_status']]]">{{ row[d.key + '_status'] }}</span>
                  </div>
                </div>
                <div>离线数量 {{ row.offline_count }}　录制状态 {{ row.recording_status }}</div>
                <div>首次发现时间　{{ fullTime(row.found_at) }}</div>
                <div class="site-duration">持续时间 <span class="platform-duration">{{ row.duration }}</span></div>
                <HikvisionWorkflow :row="row" :pairs="workflowPairs" :busy="isBusy(row)" @choose="chooseWorkflow" />
              </div>
            </template>
          </el-table-column>
          <template v-else>
            <el-table-column prop="region" label="所在区域" :width="columns.region" />
            <el-table-column prop="school_name" min-width="80">
              <template #header>学校名称<wbr>（底表）</template>
            </el-table-column>
            <el-table-column prop="platform_name" min-width="80">
              <template #header>学校名称<wbr>（平台）</template>
            </el-table-column>
            <el-table-column v-for="d in devices" :key="d.key + '_ip'" :label="d.label + (columns.paired ? 'IP / 状态' : 'IP')" :width="columns.ip">
              <template #default="{ row }">
                <span class="site-ip">{{ row[d.key + '_ip'] }}</span>
                <span v-if="columns.paired" :class="['status', stateClass[row[d.key + '_status']]]">{{ row[d.key + '_status'] }}</span>
              </template>
            </el-table-column>
            <template v-if="!columns.paired">
              <el-table-column v-for="d in devices" :key="d.key" :width="columns.state" align="center">
                <template #header>{{ d.label }}<wbr>状态</template>
                <template #default="{ row }">
                  <span :class="['status', stateClass[row[d.key + '_status']]]">{{ row[d.key + '_status'] }}</span>
                </template>
              </el-table-column>
            </template>
            <el-table-column label="离线数量" :width="columns.count" align="center">
              <template #default="{ row }"><b :class="{ 'offline-count': row.offline_count }">{{ row.offline_count }}</b></template>
            </el-table-column>
            <el-table-column label="录制状态" :width="columns.record" align="center">
              <template #default="{ row }">
                <span :class="['status', stateClass[row.recording_status]]">{{ row.recording_status }}</span>
              </template>
            </el-table-column>
            <el-table-column label="首次发现时间" :width="columns.time">
              <template #default="{ row }"><span class="site-time">{{ fullTime(row.found_at) }}</span></template>
            </el-table-column>
            <el-table-column label="持续时间" :width="columns.duration">
              <template #default="{ row }">
                <span class="platform-duration" :title="row.duration_at ? '平台时长采集于 ' + time(row.duration_at) : ''">{{ row.duration }}</span>
              </template>
            </el-table-column>
          </template>
          <el-table-column v-if="!columns.compact" label="处理状态" :width="columns.action" align="center">
            <template #default="{ row }">
              <HikvisionWorkflow :row="row" :pairs="workflowPairs" :busy="isBusy(row)" @choose="chooseWorkflow" />
            </template>
          </el-table-column>
        </el-table>
        <el-table v-else key="history" v-loading="recordsLoading" :data="records.items" class="history-table"
                  empty-text="暂无已恢复的历史事件">
          <el-table-column v-if="tableWidth < 900" label="已恢复事件">
            <template #default="{ row }">
              <div class="compact-site">
                <strong>{{ row.region }} · {{ row.school_name }}</strong>
                <div class="site-source">{{ row.platform_name }}</div>
                <span class="platform-duration">{{ row.affected }}</span>
                <div>首次发现　{{ fullTime(row.found_at) }}</div>
                <div>{{ row.recovery_source }}　{{ fullTime(row.recovered_at) }}</div>
                <HikvisionWorkflow :row="row" :pairs="workflowPairs" :busy="isBusy(row)"
                                   @process="processRow = $event" @undo="undoRecovery" />
              </div>
            </template>
          </el-table-column>
          <template v-else>
            <el-table-column prop="region" label="所在区域" width="82" />
            <el-table-column label="学校名称" min-width="145">
              <template #default="{ row }">
                {{ row.school_name }}
                <div v-if="row.school_name !== row.platform_name" class="site-source">{{ row.platform_name }}</div>
              </template>
            </el-table-column>
            <el-table-column label="涉及设备" min-width="174">
              <template #default="{ row }"><span class="platform-duration">{{ row.affected }}</span></template>
            </el-table-column>
            <el-table-column label="首次发现时间" min-width="120">
              <template #default="{ row }">{{ fullTime(row.found_at) }}</template>
            </el-table-column>
            <el-table-column label="恢复时间" min-width="120">
              <template #default="{ row }">{{ fullTime(row.recovered_at) }}</template>
            </el-table-column>
            <el-table-column label="恢复方式" width="90">
              <template #default="{ row }"><span class="status recovered">{{ row.recovery_source }}</span></template>
            </el-table-column>
            <el-table-column label="处理状态" :width="tableWidth >= 1200 ? 414 : 152" align="center">
              <template #default="{ row }">
                <HikvisionWorkflow :row="row" :pairs="workflowPairs" :busy="isBusy(row)"
                                   @process="processRow = $event" @undo="undoRecovery" />
              </template>
            </el-table-column>
          </template>
        </el-table>
        <div v-if="records.total > pageSize" class="page-controls">
          <el-pagination v-model:current-page="page" :page-size="pageSize" :total="records.total" :pager-count="5"
                         layout="prev, pager, next" @current-change="loadRecords" />
        </div>
      </section>
    </template>

    <HikvisionClaimCard v-if="claimCards.length" :cards="claimCards" @close="claimCards = []" />
    <el-dialog title="处理记录" :model-value="!!processRow" width="min(440px, calc(100vw - 28px))"
               append-to-body @close="processRow = null">
      <template v-if="processRow">
        <strong>{{ processRow.school_name }}</strong>
        <el-timeline class="site-timeline">
          <el-timeline-item v-for="(step, i) in processRow.process" :key="i" :timestamp="fullTime(step.at)" placement="top">
            {{ step.action }} · {{ step.actor }}
          </el-timeline-item>
        </el-timeline>
      </template>
    </el-dialog>
    <el-dialog v-model="peopleOpen" title="巡检参与人员" width="min(620px, calc(100vw - 28px))" append-to-body>
      <div class="participants" v-loading="peopleLoading">
        <p>新增离线时，参与人员会在企业微信「聚成工作台」收到提醒。</p>
        <div class="person-search">
          <el-select v-model="selectedPerson" filterable remote reserve-keyword :remote-method="searchPeople"
                     :loading="searching" placeholder="按姓名查找可添加的员工" aria-label="查找巡检参与人" @visible-change="showOptions">
            <el-option v-for="person in options" :key="person.id" :value="person.id"
                       :label="person.department ? person.name + '（' + person.department + '）' : person.name" />
          </el-select>
          <el-button type="primary" :icon="Plus" :disabled="!selectedPerson" :loading="saving" @click="addPerson">添加</el-button>
        </div>
        <p v-if="!people.members.length" class="muted">尚未添加参与人员</p>
        <ul v-else class="people-list">
          <li v-for="person in people.members" :key="person.id">
            <span class="person-mark" aria-hidden="true">{{ person.name.slice(0, 1) }}</span>
            <span class="person-label"><strong>{{ person.name }}</strong><small>{{ person.eligible ? person.department : '已失去工作台权限或通讯录绑定' }}</small></span>
            <el-button link type="danger" :disabled="saving" @click="removePerson(person)">移除</el-button>
          </li>
        </ul>
        <template v-if="people.deliveries.length">
          <h3>最近企微投递</h3>
          <ul class="delivery-list">
            <li v-for="delivery in people.deliveries" :key="delivery.id">
              <strong>{{ delivery.recipient }}</strong><span>{{ delivery.status }}</span><span>{{ time(delivery.sent_at) }}</span>
            </li>
          </ul>
        </template>
      </div>
    </el-dialog>
    <el-dialog v-model="collectorOpen" title="Windows 巡检电脑接入" width="min(560px, calc(100vw - 28px))" append-to-body>
      <div class="collector-settings">
        <div class="collector-state">
          <span :class="['status', summary?.collector?.connected ? 'recovered' : 'unverified']">
            {{ summary?.collector?.connected ? '已连接' : summary?.collector?.paired ? '等待电脑上线' : '等待安装' }}
          </span>
          <strong>{{ summary?.collector?.computer || '尚未绑定巡检电脑' }}</strong>
          <small v-if="summary?.collector?.last_seen">最近上传 {{ time(summary.collector.last_seen) }}</small>
        </div>
        <p>在能访问海康平台的 Windows 电脑打开一键安装程序。安装时填写平台账号和密码及接入码。</p>
        <div v-if="pairingCode" class="pairing">
          <el-input :model-value="pairingCode" readonly aria-label="Windows 采集端接入码" />
          <el-button @click="copyPairing">复制接入码</el-button>
        </div>
        <p v-if="pairingCode" class="muted">接入码仅限一台电脑，14 天内有效。请发送给巡检电脑的使用人员。</p>
        <div class="actions">
          <el-button type="primary" :loading="pairingBusy" @click="createPairing">生成接入码</el-button>
          <el-button v-if="summary?.collector?.paired || summary?.collector?.pairing_expires_at"
                     type="danger" plain :disabled="pairingBusy" @click="revokeCollector">撤销采集端接入</el-button>
        </div>
      </div>
    </el-dialog>
  </div>
</template>

<script setup>
import { computed, onMounted, onUnmounted, reactive, ref, watch } from 'vue'
import { Bell, Camera, Download, Files, Monitor, Plus, Refresh, Search, UserFilled, VideoCamera } from '@element-plus/icons-vue'
import { ElMessage, ElMessageBox } from 'element-plus'
import { api } from '@/api/client'
import HikvisionWorkflow from './HikvisionWorkflow.vue'
import HikvisionClaimCard from './HikvisionClaimCard.vue'

const url = '/technical-orders/hikvision'
const devices = [{ key: 'camera', label: '摄像头' }, { key: 'recorder', label: '录像机' }, { key: 'alarm_box', label: '报警盒' }]
const stateClass = { '在线': 'recovered', '离线': 'offline', '录制中': 'recovered', '未录制': 'unrecorded' }
const workflowPairs = [
  { field: 'ordered', options: [{ label: '已下单', value: true, status: 'ordered' }, { label: '未下单', value: false, status: 'un_ordered' }] },
  { field: 'claimed', options: [{ label: '已接单', value: true, status: 'claimed' }, { label: '未接单', value: false, status: 'unclaimed' }] },
  { field: 'recovered', options: [{ label: '已恢复', value: true, status: 'recovered' }, { label: '未恢复', value: false, status: 'unrecovered' }] },
]
const workflowOptions = workflowPairs.flatMap(pair => pair.options)
const batchOptions = workflowOptions.filter(option => option.status !== 'unrecovered')
const pageSize = 20
const format = new Intl.NumberFormat('zh-CN')
const clockOptions = { timeZone: 'Asia/Shanghai', month: '2-digit', day: '2-digit', hour: '2-digit', minute: '2-digit', hourCycle: 'h23' }
const clock = new Intl.DateTimeFormat('zh-CN', clockOptions)
const formatCount = number => number == null ? '—' : format.format(number)
const fullClock = new Intl.DateTimeFormat('zh-CN', { ...clockOptions, year: 'numeric', second: '2-digit' })
const fullTime = stamp => stamp ? fullClock.format(new Date(stamp)) : '—'
const time = stamp => stamp ? clock.format(new Date(stamp)) : '—'
const width = (value, total) => (total ? 100 * (value || 0) / total : 0) + '%'

const summary = ref(null)
const records = ref({ items: [], total: 0 })
const focus = ref('')
const historyView = computed(() => focus.value === 'history')
const processRow = ref(null)
const claimCards = ref([])
const workflowFilter = ref('')
const deviceTypeFilter = ref('')
const keyword = ref('')
const page = ref(1)
const detailsPanel = ref(null)
const tableWidth = ref(0)
watch(detailsPanel, (panel, _, onCleanup) => {
  if (!panel) return
  const resize = () => { tableWidth.value = panel.clientWidth }
  resize()
  const observer = new ResizeObserver(resize)
  observer.observe(panel)
  onCleanup(() => observer.disconnect())
})
const columns = computed(() => {
  // Scale the short fields first. The two school names share every remaining pixel.
  const action = tableWidth.value >= 1530 ? 406 : 152
  const width = tableWidth.value - action + 68
  const paired = width < 1210
  const fraction = Math.max(0, Math.min(1, (width - (paired ? 990 : 1210)) / (paired ? 350 : 390)))
  const fit = (min, max) => Math.round(min + fraction * (max - min))
  return {
    compact: width < 990, paired, region: fit(58, 80), ip: fit(105, 118),
    state: fit(70, 84), count: fit(60, 74), record: fit(58, 80),
    time: fit(92, 114), duration: fit(139, 162), action,
  }
})
const loading = ref(false)
const recordsLoading = ref(false)
const downloading = ref(false)
const error = ref('')
const detailError = ref('')
const workflowRequests = reactive(new Set())
const selectedRows = ref([])
const batchStatus = ref('')
const batchBusy = ref(false)
let detailAbort
let summaryAbort
let timer

const feeds = computed(() => summary.value?.feeds || {})
const latest = computed(() => Object.values(feeds.value).map(feed => feed.last_success).filter(Boolean)
  .sort((a, b) => new Date(b) - new Date(a))[0])
const healthMessage = computed(() => {
  if (!summary.value?.school_scope) return '等待学校台账同步，暂未纳入巡检设备。'
  const states = Object.values(feeds.value)
  if (states.some(feed => feed.state === 'archive') && !states.some(feed => feed.state === 'ok')) return '巡检电脑待接入，当前展示最后一次成功巡检的历史快照。'
  if (states.some(feed => feed.state === 'failed')) return '部分巡检查询失败。页面保留最近一次成功记录。'
  if (states.some(feed => feed.state === 'waiting')) return '正在等待服务器的首次巡检数据。'
  if (states.some(feed => feed.state !== 'ok')) return '部分巡检结果等待更新，数字以上次成功时间为准。'
  return ''
})
const workflowStats = computed(() => {
  const counts = summary.value?.workflow_status_counts || {}
  return [
    { key: 'ordered', label: '已下单', value: counts.ordered || 0, color: 'indigo' },
    { key: 'un_ordered', label: '未下单', value: counts.un_ordered || 0, color: 'unknown' },
    { key: 'claimed', label: '已接单', value: counts.claimed || 0, color: 'ok' },
    { key: 'unclaimed', label: '未接单', value: counts.unclaimed || 0, color: 'red' },
    { key: 'recovered', label: '已恢复', value: counts.recovered || 0, color: 'ok' },
    { key: 'unrecovered', label: '未恢复', value: counts.unrecovered || 0, color: 'amber' },
  ]
})
const workflowPeak = computed(() => Math.max(1, ...workflowStats.value.map(row => row.value)))
function deviceRow(kind, label, icon, counts) {
  const { total, offline, unknown = 0 } = counts || {}
  const online = total == null || offline == null ? null : Math.max(0, total - offline - unknown)
  return { kind, label, icon, online, offline, detected: online == null ? 0 : online + offline }
}
const deviceRows = computed(() => {
  // The camera feed already includes all video points. Only the encoder feed needs splitting.
  const { camera, encoder } = feeds.value
  const parts = encoder?.total == null ? null : summary.value?.encoder_subtypes
  return [
    deviceRow('camera', '摄像头', VideoCamera, camera),
    deviceRow('recorder', '录像机', Camera, parts?.recorder),
    deviceRow('alarm_box', '报警盒', Bell, parts?.alarm_box),
  ]
})
const metricCards = computed(() => [
  ...deviceRows.value.map(({ kind, label, icon, offline }) => ({ kind, title: label + '离线', value: offline, icon, unit: '个' })),
  { kind: 'unrecorded', title: '未录制', value: feeds.value.unrecorded?.total, icon: Bell, unit: '个' },
  { kind: 'history', title: '历史事件累计', value: summary.value?.history_count, note: '仅已恢复事件', icon: Files, unit: '次' },
])
const focusTitle = computed(() => metricCards.value.find(card => card.kind === focus.value)?.title)
function filters() {
  const category = !focus.value ? 'all' : ['history', 'unrecorded'].includes(focus.value) ? focus.value : 'current'
  return { category, claim: workflowFilter.value || undefined, device_type: deviceTypeFilter.value || undefined,
    keyword: keyword.value }
}

async function loadRecords() {
  detailAbort?.abort()
  const task = detailAbort = new AbortController()
  recordsLoading.value = true
  detailError.value = ''
  try {
    const data = await api.get(url + '/schools', { ...filters(),
      page: page.value, size: pageSize }, { signal: task.signal, silent: true })
    if (task.signal.aborted) return
    if (!data.items.length && page.value > 1) {
      page.value = Math.max(1, Math.ceil(data.total / pageSize))
      return loadRecords()
    }
    records.value = data
    selectedRows.value = []
  } catch (e) {
    if (!task.signal.aborted && !e.staleSession) detailError.value = e.message
  } finally {
    if (detailAbort === task) recordsLoading.value = false
  }
}
function isBusy(row) {
  return batchBusy.value || loading.value || recordsLoading.value || workflowRequests.has(row.id)
}
function faultNumber(n) {
  const digits = '零一二三四五六七八九'
  if (n < 10) return digits[n]
  return (n < 20 ? '' : digits[Math.floor(n / 10)]) + '十' + (n % 10 ? digits[n % 10] : '')
}
function showOrderCard(sites) {
  const faults = sites.map((row, index) => [
    '故障' + faultNumber(index + 1) + '：',
    '所在区域：' + row.region,
    '学校名称：' + row.school_name,
    ...devices.map(d => d.label + 'IP：' + row[d.key + '_ip'] + '　状态：' + row[d.key + '_status']),
    '持续时间：',
    ...devices.map(d => d.label + ' ' + (row.device_durations?.[d.key] || '—')),
  ].join('\n'))
  claimCards.value = [{
    ordered: true, count: sites.length, cached: sites.some(row => row.duration_cached),
    school_name: sites.length === 1 ? sites[0].school_name : '共 ' + sites.length + ' 条故障',
    text: faults.join('\n\n'),
  }]
}
function makeClaimCard(row, result) {
  const lines = [
    '一键报警 · 已接单',
    '所在区域　' + row.region,
    '学校名称　' + row.school_name,
    row.platform_name !== row.school_name && '平台名称　' + row.platform_name,
    ...devices.map(d => [d.label, row[d.key + '_ip'], row[d.key + '_status']].join('　')),
    '离线数量　' + row.offline_count + ' 台',
    '录制状态　' + row.recording_status,
    '首次发现　' + fullTime(row.found_at),
    '持续时间' + (row.duration.includes('\n') ? '\n' : '　') + row.duration,
    '接单人　' + result.operator,
    '接单时间　' + fullTime(result.at),
  ]
  return { school_name: row.school_name, text: lines.filter(Boolean).join('\n'), cached: row.duration_cached }
}
function canSelectRow(row) {
  return !!row.workflow?.can_change
}
async function updateSites(sites, status, expectedRecoveryAt) {
  const ids = [...new Set(sites.flatMap(row => row.workflow.incident_ids))]
  if (!ids.length || sites.some(row => workflowRequests.has(row.id))) return
  sites.forEach(row => workflowRequests.add(row.id))
  try {
    const result = await api.patch(url + '/records/workflow/batch', {
      incident_ids: ids, status, expected_recovery_at: expectedRecoveryAt,
    })
    if (status === 'ordered') {
      showOrderCard(sites)
    } else if (status === 'claimed' && result.updated) {
      const updated = new Set(result.updated_ids)
      claimCards.value = sites.filter(row => row.workflow.incident_ids.some(id => updated.has(id)))
        .map(row => makeClaimCard(row, result))
    } else if (status === 'recovered') {
      ElMessage.success('已归入历史事件，可在历史中撤回人工恢复')
    } else if (status === 'unrecovered') {
      ElMessage.success('已撤回恢复，事件已返回巡检明细')
    } else if (sites.length > 1) ElMessage.success('批量状态已更新')
  } catch { /* API errors are shown by the client. */ }
  finally {
    sites.forEach(row => workflowRequests.delete(row.id))
    await refresh()
  }
}
function chooseWorkflow(row, status) {
  if (status === 'ordered' && row.workflow.ordered) return showOrderCard([row])
  if (status === 'claimed' && row.workflow.claimed) {
    claimCards.value = [makeClaimCard(row, { operator: row.workflow.claimed_by || '—', at: row.workflow.claimed_at })]
    return
  }
  return updateSites([row], status)
}
async function undoRecovery(row) {
  if (!row.workflow.can_undo || isBusy(row)) return
  try {
    await ElMessageBox.confirm('撤回“' + row.school_name + '”的人工恢复并返回巡检明细？', '撤回恢复', {
      confirmButtonText: '撤回恢复', cancelButtonText: '取消', type: 'warning',
    })
  } catch { return }
  await updateSites([row], 'unrecovered', row.recovered_at)
}
async function applyBatchStatus() {
  const sites = [...selectedRows.value]
  const option = workflowOptions.find(o => o.status === batchStatus.value)
  if (!sites.length || !option || batchBusy.value || workflowRequests.size) return
  batchBusy.value = true
  try {
    await ElMessageBox.confirm(`将选中的 ${sites.length} 个点位统一设置为“${option.label}”，是否继续？`,
      '批量处理状态', { type: 'warning' })
    await updateSites(sites, option.status)
  } catch { /* Cancel leaves the selection unchanged. */ }
  finally { batchBusy.value = false }
}
function changeDeviceFilter() {
  if (!historyView.value) focus.value = ''
  resetPage()
}
function changeWorkflowFilter() {
  if (workflowFilter.value === 'recovered') focus.value = 'history'
  if (workflowFilter.value === 'unrecovered') focus.value = ''
  resetPage()
}
function resetPage() {
  page.value = 1
  selectedRows.value = []
  batchStatus.value = ''
  records.value = { items: [], total: 0 }
  return loadRecords()
}
function browseDetails(kind) {
  focus.value = kind === focus.value ? '' : kind
  deviceTypeFilter.value = devices.some(d => d.key === focus.value) ? focus.value : ''
  workflowFilter.value = ''
  keyword.value = ''
  resetPage()
  detailsPanel.value?.scrollIntoView({ behavior: 'smooth', block: 'start' })
}
async function refresh() {
  summaryAbort?.abort()
  const task = summaryAbort = new AbortController()
  loading.value = true
  error.value = ''
  try {
    const next = await api.get(url, undefined, { signal: task.signal, silent: true })
    if (task.signal.aborted) return
    summary.value = next
    await loadRecords()
  } catch (e) {
    if (task.signal.aborted || e.staleSession) return
    if (e.code === 40301) summary.value = null
    error.value = e.message
  } finally {
    if (summaryAbort === task) loading.value = false
  }
}
async function download() {
  downloading.value = true
  try { await api.download(url + '/report.xlsx', filters()) } catch { /* API reports the download error */ }
  finally { downloading.value = false }
}

const peopleOpen = ref(false)
const collectorOpen = ref(false)
const pairingCode = ref('')
const pairingBusy = ref(false)

async function createPairing() {
  pairingBusy.value = true
  pairingCode.value = ''
  try {
    const data = await api.post(url + '/collector/pairing', {})
    pairingCode.value = data.code
    await refresh()
  } catch { /* API reports the error */ }
  finally { pairingBusy.value = false }
}
async function copyPairing() {
  try {
    await navigator.clipboard.writeText(pairingCode.value)
    ElMessage.success('接入码已复制')
  } catch { ElMessage.warning('请选中接入码手动复制') }
}
async function revokeCollector() {
  try {
    await ElMessageBox.confirm('撤销后该巡检电脑将停止向工作台上传数据，历史巡检数据仍可查看。', '撤销接入', { type: 'warning' })
    pairingBusy.value = true
    await api.del(url + '/collector/pairing')
    pairingCode.value = ''
    await refresh()
  } catch { /* API reports the error */ }
  finally { pairingBusy.value = false }
}
const peopleLoading = ref(false)
const people = ref({ members: [], deliveries: [] })
const options = ref([])
const selectedPerson = ref()
const searching = ref(false)
const saving = ref(false)
let peopleQuery

async function loadPeople() {
  peopleLoading.value = true
  try { people.value = await api.get(url + '/participants') }
  catch { /* API reports the error */ }
  finally { peopleLoading.value = false }
}
function openPeople() {
  peopleOpen.value = true
  loadPeople()
}
async function searchPeople(text) {
  peopleQuery?.abort()
  const task = peopleQuery = new AbortController()
  searching.value = true
  try {
    options.value = await api.get(url + '/participant-options', { keyword: text }, { signal: task.signal })
  } catch { /* API reports the error */ }
  finally { if (peopleQuery === task) searching.value = false }
}
function showOptions(visible) {
  if (visible) searchPeople('')
}
async function addPerson() {
  saving.value = true
  try {
    await api.post(url + '/participants', { user_id: selectedPerson.value })
    selectedPerson.value = undefined
    await loadPeople()
    ElMessage.success('已添加巡检参与人')
  } catch { /* API reports the error */ }
  finally { saving.value = false }
}
async function removePerson(person) {
  try {
    await ElMessageBox.confirm(`移除 ${person.name} 后，后续巡检提醒将停止发送给此人。`, '移除参与人', { type: 'warning' })
    saving.value = true
    await api.del(url + '/participants/' + person.id)
    await loadPeople()
  } catch { /* API reports the error and cancellation has no side effect */ }
  finally { saving.value = false }
}

onMounted(() => {
  refresh()
  timer = window.setInterval(() => { if (!document.hidden && !batchBusy.value && !workflowRequests.size) refresh() }, 120_000)
})
onUnmounted(() => {
  clearInterval(timer)
  summaryAbort?.abort()
  detailAbort?.abort()
  peopleQuery?.abort()
})
</script>

<style scoped>
.patrol { display: grid; grid-template-columns: minmax(0, 1fr); gap: 20px; max-width: none; }
.patrol-header { display: flex; justify-content: space-between; gap: 16px; align-items: end; }
.parent-link { color: var(--jc-ink-3); font-size: 13px; text-decoration: none; }
.parent-link:hover { color: var(--jc-brand, #213b76); text-decoration: underline; }
.patrol-header h1 { margin: 5px 0 6px; font-size: clamp(27px, 3vw, 38px); letter-spacing: -.025em; }
.patrol-header p, .participants > p { margin: 0; color: var(--jc-ink-3); }
.actions, .detail-controls { display: flex; gap: 8px; flex-wrap: wrap; }
.actions :deep(.el-button + .el-button) { margin-left: 0; }
.metrics { display: grid; grid-template-columns: repeat(5, minmax(0, 1fr)); gap: 14px; }
.metric { text-align: left; display: grid; gap: 13px; padding: 20px; color: #273a59; border: 1px solid #dce3ec;
  border-radius: 13px; background: #fff; cursor: pointer; font: inherit; transition: box-shadow .15s, border-color .15s; }
.metric[aria-pressed="true"] { outline: 2px solid currentColor; outline-offset: -2px; }
.metric:hover { box-shadow: 0 3px 13px #20376117; border-color: #98aac4; }
.metric.camera { color: #a8343e; background: #fff8f7; border-color: #efdad8; }
.metric.encoder { color: #405698; background: #f8f9ff; border-color: #dce2f3; }
.metric.unrecorded { color: #8b560d; background: #fffbf2; border-color: #ebdfc8; }
.metric-label { display: flex; align-items: center; gap: 8px; font-weight: 650; font-size: 14px; }
.metric-label :deep(.el-icon) { font-size: 17px; }
.metric-value { font-size: clamp(31px, 3.4vw, 48px); font-variant-numeric: tabular-nums; font-weight: 740; line-height: 1.05; }
.metric-value small { font-weight: 500; font-size: 13px; }
.metric-foot { font-size: 12px; color: var(--jc-ink-3); }
.charts { display: grid; grid-template-columns: minmax(0, 1fr) minmax(0, 1.15fr); gap: 16px; }
.graphic { min-width: 0; padding: 20px; }
.graphic h2, .details h2 { margin: 0; font-size: 18px; }
.legend { display: flex; gap: 14px; flex-wrap: wrap; align-items: center; margin: 11px 0 17px; color: var(--jc-ink-3); font-size: 12px; }
.legend span { display: inline-flex; gap: 5px; align-items: center; }
.legend i { height: 8px; width: 8px; border-radius: 3px; }
.ok { background: #438775; }.red { background: #c34f57; }.unknown { background: #8698ad; }
.indigo { background: #5369a5; }.amber { background: #be8834; }
.distribution + .distribution { margin-top: 20px; }
.distribution > strong { display: block; margin-bottom: 8px; font-size: 13px; }
.stack { display: flex; height: 13px; background: #eef1f5; border-radius: 20px; overflow: hidden; }
.distribution-detail { display: flex; justify-content: space-between; margin-top: 6px; color: var(--jc-ink-3); font-size: 12px; font-variant-numeric: tabular-nums; }
.workflow-stat + .workflow-stat { margin-top: 14px; }
.workflow-stat-head { display: flex; justify-content: space-between; gap: 12px; margin-bottom: 7px; font-size: 13px; }
.workflow-stat-head b { font-variant-numeric: tabular-nums; }
.workflow-stat-bar { height: 10px; }
.region { display: grid; grid-template-columns: minmax(80px, 1.1fr) minmax(58px, 1fr) 35px; gap: 10px; align-items: center;
  width: 100%; border: 0; border-radius: 5px; background: transparent; color: inherit; padding: 5px 0; cursor: pointer; font: inherit; text-align: left; }
.region:hover { background: #f5f7fb; }
.region .small { height: 8px; }
.region-name { overflow: hidden; text-overflow: ellipsis; white-space: nowrap; font-size: 12px; }
.region b { text-align: right; font-variant-numeric: tabular-nums; font-size: 13px; }
.empty-content { color: var(--jc-ink-3); padding: 16px 0; }
.details { overflow: hidden; min-width: 0; scroll-margin-top: 86px; }
.details-header { display: flex; align-items: center; justify-content: space-between; gap: 12px; padding: 18px 20px 12px; }
.details-heading { display: flex; align-items: center; gap: 12px; min-width: 0; }
.details-heading > span { font-size: 13px; color: var(--jc-ink-3); }
.rules-button { flex: none; color: var(--jc-brand, #29477f); }
.detail-controls { align-items: center; padding: 0 20px 14px; }
.detail-controls > .el-select { width: 128px; }.detail-controls > .el-input { width: min(100%, 250px); }
.batch-controls { display: flex; flex-wrap: wrap; align-items: center; gap: 8px; padding: 0 20px 12px; color: var(--jc-ink-3); font-size: 13px; }
.batch-controls .el-select { width: 140px; }
.detail-tabs { display: flex; gap: 2px; background: #edf1f7; border-radius: 8px; padding: 3px; }
.detail-tabs button { background: transparent; border: 0; border-radius: 5px; padding: 6px 10px; cursor: pointer; color: #46546a; font: inherit; font-size: 13px; white-space: nowrap; }
.detail-tabs [aria-pressed="true"] { background: #253f79; color: #fff; }
.detail-error { padding: 8px 20px; color: #a8343e; }
.details :deep(.el-table .cell) { padding-inline: 6px; overflow-wrap: anywhere; }
.details :deep(.el-table th .cell) { word-break: keep-all; text-wrap: balance; }
.details :deep(.el-table.dense .cell) { padding-inline: 4px; font-size: 12px; }
.details :deep(.el-table.dense .el-button) { font-size: 12px; }
.site-ip { display: block; white-space: nowrap; font-variant-numeric: tabular-nums; }
.site-time { display: block; word-break: keep-all; overflow-wrap: normal; font-variant-numeric: tabular-nums; font-size: 12px; }
.compact-site { display: grid; gap: 4px; line-height: 1.6; container-type: inline-size; }
.site-source { color: var(--jc-ink-3); }
.site-devices { display: grid; gap: 5px; margin-block: 4px; }
.site-devices > div { display: flex; gap: 5px; align-items: center; justify-content: space-between; }
.site-duration { display: flex; flex-wrap: wrap; gap: 0 12px; }
@container (min-width: 410px) {
  .site-devices { grid-template-columns: repeat(3, minmax(0, 1fr)); }
  .site-devices > div { flex-direction: column; align-items: start; gap: 1px; }
}
.details :deep(.el-table th.el-table__cell) { color: #526176; background: #f3f6fa; }
.details .el-table.dense .status { padding-inline: 5px; }
.status { display: inline-flex; padding: 2px 8px; border-radius: 5px; font-size: 12px; }
.status.offline { color: #a12939; background: #fff0ef; }
.status.unverified, .status.unrecorded { color: #875615; background: #fff5df; }
.status.recovered { color: #25634f; background: #e5f3ee; }
.claim-cell { display: flex; align-items: center; gap: 8px; white-space: nowrap; }
.claim-cell :deep(.el-checkbox) { margin-right: 0; }
.claim-cell :deep(.el-checkbox__label) { padding-left: 5px; }
.platform-duration { display: block; white-space: pre-line; font-variant-numeric: tabular-nums; font-size: 12px; line-height: 1.6; }
.duration-notice { margin: 0 20px 12px; color: #875615; font-size: 12px; }
.offline-count { color: #a12939; }
.site-timeline { margin-top: 20px; padding-inline-start: 6px; max-height: 54vh; overflow-y: auto; }
.compact-site :deep(.workflow) { border-top: 1px solid var(--jc-line); margin-top: 4px; padding-top: 6px; }
.page-controls { display: flex; justify-content: end; padding: 10px 17px; }
.participants { display: grid; gap: 14px; }
.person-search { display: flex; gap: 8px; }.person-search .el-select { flex: 1; min-width: 0; }
.people-list, .delivery-list { list-style: none; padding: 0; margin: 0; }
.people-list li, .delivery-list li { display: flex; align-items: center; gap: 10px; padding: 8px 2px; border-bottom: 1px solid #edf0f5; }
.person-mark { width: 34px; height: 34px; display: grid; place-items: center; border-radius: 50%; background: #e9eef8; color: #263f79; font-weight: 650; }
.person-label { flex: 1; display: grid; }.person-label small, .muted, .delivery-list span { color: var(--jc-ink-3); }
.participants h3 { margin: 5px 0 0; font-size: 15px; }.delivery-list li { justify-content: space-between; }
.collector-settings { display: grid; gap: 14px; }.collector-settings p { margin: 0; color: var(--jc-ink-3); line-height: 1.6; }
.collector-state { display: flex; gap: 9px; align-items: center; flex-wrap: wrap; }.collector-state small { color: var(--jc-ink-3); }
.pairing { display: flex; gap: 8px; }.pairing > .el-input { min-width: 0; flex: 1; }
:global(.patrol-rules-popover) { padding: 15px 17px; }
.rules-content { color: var(--jc-ink-2, #45536a); font-size: 13px; line-height: 1.65; }
.rules-content strong { color: var(--jc-ink, #1f2937); font-size: 14px; }
.rules-content p { margin: 8px 0 0; }
@media (max-width: 1180px) { .metric { padding: 15px; } .metrics { grid-template-columns: repeat(3, minmax(0, 1fr)); gap: 10px; } }
@media (max-width: 800px) {
  .charts { grid-template-columns: 1fr; }.metrics { grid-template-columns: repeat(2, minmax(0, 1fr)); }
  .patrol-header { align-items: start; flex-direction: column; }.patrol { gap: 15px; }
}
@media (max-width: 400px) {
  .metric { padding: 12px; gap: 8px; }.metric-label { font-size: 12px; gap: 5px; }
  .graphic, .details-header { padding: 14px; }.detail-controls { padding-inline: 14px; }
}
</style>
