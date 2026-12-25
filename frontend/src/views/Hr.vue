<!-- 人事中心（PRD 7.5）：概览 / 考勤核对 / 到期预警 / 文书中心 / 招聘 / 人力分析 / 员工答疑 -->
<template>
  <div class="jc-page">
    <PageHeader eyebrow="人事管理" title="人事中心" :desc="'数据范围 · ' + scope">
      <el-button v-if="allowed('qa')" @click="qaOpen = true">员工答疑</el-button>
    </PageHeader>
    <p v-if="!tabs.length" class="jc-muted">当前账号暂无可用的人事分区。</p>
    <el-tabs v-else v-model="tab" class="hr-tabs" @tab-change="onTab">
      <el-tab-pane label="概览" v-if="allowed('overview')" name="overview" lazy><HrOverview @go="(t) => (tab = t)" /></el-tab-pane>
      <el-tab-pane label="员工档案" v-if="allowed('employees')" name="employees" lazy><HrEmployees /></el-tab-pane>
      <el-tab-pane v-if="allowed('vehicles')" label="车辆管理" name="vehicles" lazy>
        <HrVehicles v-if="tab === 'vehicles'" />
      </el-tab-pane>
      <el-tab-pane label="考勤核对" v-if="allowed('attendance')" name="attendance" lazy><HrAttendance /></el-tab-pane>
      <el-tab-pane label="到期预警" v-if="allowed('alerts')" name="alerts" lazy><HrAlerts /></el-tab-pane>
      <el-tab-pane label="文书中心" v-if="allowed('docs')" name="docs" lazy><HrDocs /></el-tab-pane>
      <el-tab-pane label="招聘" v-if="allowed('recruit')" name="recruit" lazy><HrRecruit /></el-tab-pane>
      <el-tab-pane label="人力分析" v-if="allowed('analysis')" name="analysis" lazy><HrAnalysis /></el-tab-pane>
      <el-tab-pane label="员工答疑" v-if="allowed('qa')" name="qa" lazy>
        <Panel title="员工自助答疑" sub="考勤、年假、社保、请假规则；结合员工本人数据回答，并给出制度出处">
          <HrQaDialog inline />
        </Panel>
      </el-tab-pane>
    </el-tabs>
    <HrQaDialog v-if="allowed('qa')" v-model="qaOpen" />
  </div>
</template>

<script setup>
import { computed, ref, watch } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import HrQaDialog from '@/components/HrQaDialog.vue'
import { useAuth } from '@/store/auth'
import HrVehicles from './hr/HrVehicles.vue'
import HrEmployees from './hr/HrEmployees.vue'
import HrOverview from './hr/HrOverview.vue'
import HrAttendance from './hr/HrAttendance.vue'
import HrAlerts from './hr/HrAlerts.vue'
import HrDocs from './hr/HrDocs.vue'
import HrRecruit from './hr/HrRecruit.vue'
import HrAnalysis from './hr/HrAnalysis.vue'

const route = useRoute(), router = useRouter(), auth = useAuth()
const scope = computed(() => ({ all: '全公司', dept: '本部门', self: '本人' })[auth.profile?.data_scope] || '当前授权范围')
const allowed = key => auth.hasSection('hr', key) && (key !== 'recruit' || auth.profile?.data_scope === 'all')
const tabs = computed(() => ['overview', 'employees', 'vehicles', 'attendance', 'alerts', 'docs', 'recruit', 'analysis', 'qa'].filter(allowed))
const tab = ref('')
const qaOpen = ref(false)
function onTab(t) {
  if (!allowed(t) || route.query.tab === t) return
  const query = { ...route.query, tab: t }
  if (t !== 'vehicles') delete query.vehicle
  if (t !== 'docs') {
    delete query.doc
    delete query.user
  }
  router.replace({ query })
}
watch([() => route.query.tab, tabs], ([value, list]) => {
  tab.value = list.includes(value) ? value : list[0] || ''
}, { immediate: true })
</script>

<style scoped>
.hr-tabs :deep(.el-tabs__header) { margin-bottom: 18px; }
</style>
