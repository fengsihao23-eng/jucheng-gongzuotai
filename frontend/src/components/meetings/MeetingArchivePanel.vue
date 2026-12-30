<template>
  <div class="arch-shell">
    <!-- 一、人工审核闭环卡片 -->
    <section class="rev-card" :class="`st-${meeting.review_status || 'draft'}`">
      <div class="rev-top">
        <div>
          <div class="jc-eyebrow">STEP 5 · 人工审核把关</div>
          <div class="rev-title-row">
            <h3>{{ reviewStatusTitle }}</h3>
            <span class="jc-pill" :class="reviewPillClass">{{ reviewStatusBadge }}</span>
          </div>
          <p class="jc-small jc-muted" style="margin: 4px 0 0">{{ reviewStatusDesc }}</p>
        </div>
        <div class="rev-meta jc-small jc-muted" v-if="meeting.reviewer_name || meeting.reviewed_at">
          <div>最近审核人：<b>{{ meeting.reviewer_name || '-' }}</b></div>
          <div v-if="meeting.reviewed_at">{{ new Date(meeting.reviewed_at).toLocaleString('zh-CN') }}</div>
        </div>
      </div>

      <el-alert
        v-if="meeting.review_status === 'rejected' && meeting.review_note"
        type="error"
        :closable="false"
        :title="`驳回意见：${meeting.review_note}`"
        style="margin-top: 10px"
      />

      <div class="rev-form" v-if="meeting.can_review || meeting.can_edit">
        <el-input
          v-model="reviewNote"
          type="textarea"
          :rows="2"
          placeholder="填写审核意见、修改建议或驳回原因（执行「驳回修改」时必填）"
        />
        <div class="rev-actions">
          <el-button
            v-if="meeting.can_edit && ['draft', 'rejected'].includes(meeting.review_status)"
            :loading="reviewing"
            @click="doReview('submit')"
          >
            提交人工审核
          </el-button>
          <el-button
            v-if="meeting.can_review && ['draft', 'pending_review', 'rejected'].includes(meeting.review_status)"
            type="success"
            :loading="reviewing"
            @click="doReview('approve')"
          >
            审核通过（解锁一键归档）
          </el-button>
          <el-button
            v-if="meeting.can_review && ['pending_review', 'approved'].includes(meeting.review_status)"
            type="danger"
            plain
            :loading="reviewing"
            @click="doReview('reject')"
          >
            驳回修改
          </el-button>
          <el-button
            v-if="meeting.can_edit && ['approved', 'archived'].includes(meeting.review_status)"
            text
            :loading="reviewing"
            @click="doReview('reopen')"
          >
            重新打开编辑
          </el-button>
        </div>
      </div>

      <!-- 审核流转留痕 -->
      <div v-if="meeting.review_logs?.length" class="rev-logs">
        <div class="jc-small jc-muted mb-8">审核与归档留痕（最近 {{ meeting.review_logs.length }} 条）</div>
        <div class="log-list">
          <div v-for="(lg, idx) in [...meeting.review_logs].reverse().slice(0, 6)" :key="idx" class="log-row">
            <span class="log-act">{{ logActionLabel(lg.action) }}</span>
            <span class="log-actor">{{ lg.actor_name || '-' }}</span>
            <span class="log-note">{{ lg.note || '—' }}</span>
            <span class="log-time jc-num jc-muted">{{ lg.at ? new Date(lg.at).toLocaleString('zh-CN') : '' }}</span>
          </div>
        </div>
      </div>
    </section>

    <!-- 二、审核通过后：四模块一键归档工作台 -->
    <section class="dispatch-card" :class="{ locked: !canArchive }">
      <div class="disp-head">
        <div>
          <div class="jc-eyebrow">STEP 6 · 一键归档分发</div>
          <h3>审核通过后，一键归档到任务、项目、知识库、运营模块</h3>
        </div>
        <span v-if="!canArchive" class="jc-pill warn">需先完成「审核通过」才可执行归档</span>
        <span v-else class="jc-pill up">已通过审核，可一键归档</span>
      </div>

      <div class="mod-grid">
        <!-- 1. 任务模块 -->
        <div class="mod-box" :class="{ active: targets.tasks }">
          <label class="mod-toggle">
            <el-checkbox v-model="targets.tasks" :disabled="!canArchive" />
            <div>
              <strong>① 任务模块</strong>
              <div class="jc-small jc-muted">将行动项批量创建为真实运营任务并通知负责人</div>
            </div>
          </label>
          <div v-if="targets.tasks" class="mod-body">
            <label class="m-lbl">目标运营项目</label>
            <el-select v-model="cfg.ops_project_id" filterable placeholder="选择运营项目" style="width: 100%" :disabled="!canArchive">
              <el-option v-for="p in options.ops_projects" :key="p.id" :value="p.id" :label="`${p.name}（${p.category}）`" />
            </el-select>
            <label class="m-lbl" v-if="selectedOpsSchools.length">关联学校（选填）</label>
            <el-select v-if="selectedOpsSchools.length" v-model="cfg.ops_school_id" clearable filterable placeholder="不限学校" style="width: 100%" :disabled="!canArchive">
              <el-option v-for="s in selectedOpsSchools" :key="s.id" :value="s.id" :label="s.name" />
            </el-select>
            <div class="m-two">
              <div>
                <label class="m-lbl">默认责任人</label>
                <el-select v-model="cfg.default_owner_id" clearable filterable placeholder="未匹配时兜底" style="width: 100%" :disabled="!canArchive">
                  <el-option v-for="u in options.users" :key="u.id" :value="u.id" :label="u.name" />
                </el-select>
              </div>
              <div>
                <label class="m-lbl">默认截止日期</label>
                <el-date-picker v-model="cfg.default_due_date" type="date" value-format="YYYY-MM-DD" style="width: 100%" :disabled="!canArchive" />
              </div>
            </div>
            <div class="action-pick" v-if="meeting.action_items?.length">
              <div class="jc-small jc-muted">将归档的行动项（已归档项自动跳过防重）：</div>
              <label v-for="item in meeting.action_items" :key="item.id" class="pick-row">
                <input
                  type="checkbox"
                  :value="item.id"
                  v-model="cfg.action_item_ids"
                  :disabled="!canArchive || !!item.archived_task_id"
                />
                <span class="pick-title">{{ item.title }}</span>
                <span v-if="item.archived_task_id" class="jc-pill up">已建任务 #{{ item.archived_task_id }}</span>
                <span v-else class="jc-small jc-muted">{{ item.owner || '默认' }}</span>
              </label>
            </div>
            <div v-else class="jc-small jc-warn">当前会议暂无行动项，建议先 AI 整理或手动添加行动项。</div>
          </div>
        </div>

        <!-- 2. 项目模块 -->
        <div class="mod-box" :class="{ active: targets.project }">
          <label class="mod-toggle">
            <el-checkbox v-model="targets.project" :disabled="!canArchive" />
            <div>
              <strong>② 项目模块</strong>
              <div class="jc-small jc-muted">写入项目决策进展反馈、里程碑节点，或基于方案新建项目</div>
            </div>
          </label>
          <div v-if="targets.project" class="mod-body">
            <el-radio-group v-model="cfg.project_mode" size="small" :disabled="!canArchive">
              <el-radio-button value="existing">归档到已有项目</el-radio-button>
              <el-radio-button value="create">基于会议新建项目</el-radio-button>
            </el-radio-group>

            <template v-if="cfg.project_mode === 'existing'">
              <label class="m-lbl">选择目标项目</label>
              <el-select v-model="cfg.biz_project_id" filterable placeholder="选择项目台账 / 重点项目" style="width: 100%" :disabled="!canArchive">
                <el-option
                  v-for="bp in options.biz_projects"
                  :key="bp.id"
                  :value="bp.id"
                  :label="`${bp.project_code} · ${bp.name}（${bp.customer_name}）`"
                />
              </el-select>
            </template>
            <template v-else>
              <label class="m-lbl">新项目名称</label>
              <el-input v-model="cfg.new_project_name" :disabled="!canArchive" />
              <div class="m-two">
                <div>
                  <label class="m-lbl">客户名称</label>
                  <el-input v-model="cfg.new_project_customer" placeholder="例如：实验中学" :disabled="!canArchive" />
                </div>
                <div>
                  <label class="m-lbl">业务线</label>
                  <el-select v-model="cfg.new_project_line" style="width: 100%" :disabled="!canArchive">
                    <el-option v-for="b in options.business_lines" :key="b.code" :value="b.code" :label="b.label" />
                  </el-select>
                </div>
              </div>
              <el-checkbox v-model="cfg.new_project_is_key" :disabled="!canArchive">标记为重点跟进项目</el-checkbox>
            </template>
            <el-checkbox v-model="cfg.create_milestones" :disabled="!canArchive">同时将选中行动项写入项目里程碑节点</el-checkbox>
          </div>
        </div>

        <!-- 3. 知识库模块 -->
        <div class="mod-box" :class="{ active: targets.kb }">
          <label class="mod-toggle">
            <el-checkbox v-model="targets.kb" :disabled="!canArchive" />
            <div>
              <strong>③ 知识库模块</strong>
              <div class="jc-small jc-muted">沉淀结构化会议纪要与方案白板摘要，立即建立全文检索索引</div>
            </div>
          </label>
          <div v-if="targets.kb" class="mod-body">
            <div class="m-two">
              <div>
                <label class="m-lbl">知识库一级分类</label>
                <el-select v-model="cfg.kb_category" placeholder="自动推荐" style="width: 100%" :disabled="!canArchive" @change="cfg.kb_subcategory = ''">
                  <el-option v-for="c in options.kb_categories" :key="c.name" :value="c.name" :label="c.name" />
                </el-select>
              </div>
              <div>
                <label class="m-lbl">二级分类（选填）</label>
                <el-select v-model="cfg.kb_subcategory" clearable placeholder="默认" style="width: 100%" :disabled="!canArchive">
                  <el-option v-for="sub in selectedKbSubs" :key="sub.name" :value="sub.name" :label="sub.name" />
                </el-select>
              </div>
            </div>
            <label class="m-lbl">知识库可见范围</label>
            <el-select v-model="cfg.kb_visibility" style="width: 100%" :disabled="!canArchive">
              <el-option label="全公司可检索" value="all" />
              <el-option label="指定部门可检索" value="dept" />
              <el-option label="仅本人可见" value="private" />
            </el-select>
            <el-select v-if="cfg.kb_visibility === 'dept'" v-model="cfg.kb_visible_depts" multiple filterable placeholder="选择部门" style="width: 100%" :disabled="!canArchive">
              <el-option v-for="d in options.departments" :key="d.code" :value="d.code" :label="d.name" />
            </el-select>
          </div>
        </div>

        <!-- 4. 运营模块 -->
        <div class="mod-box" :class="{ active: targets.operations }">
          <label class="mod-toggle">
            <el-checkbox v-model="targets.operations" :disabled="!canArchive" />
            <div>
              <strong>④ 运营模块</strong>
              <div class="jc-small jc-muted">同步写入运营项目进展、问题风险与学校下一步落地计划</div>
            </div>
          </label>
          <div v-if="targets.operations" class="mod-body">
            <label class="m-lbl">目标运营项目</label>
            <el-select v-model="cfg.ops_project_id" filterable placeholder="选择运营项目" style="width: 100%" :disabled="!canArchive">
              <el-option v-for="p in options.ops_projects" :key="p.id" :value="p.id" :label="`${p.name}（${p.category}）`" />
            </el-select>
            <label class="m-lbl" v-if="selectedOpsSchools.length">同步更新学校下一步跟进（选填）</label>
            <el-select v-if="selectedOpsSchools.length" v-model="cfg.ops_school_id" clearable filterable placeholder="仅写项目进展，不改学校" style="width: 100%" :disabled="!canArchive">
              <el-option v-for="s in selectedOpsSchools" :key="s.id" :value="s.id" :label="s.name" />
            </el-select>
          </div>
        </div>
      </div>

      <div class="disp-foot">
        <span class="jc-small jc-muted">已勾选 {{ selectedTargets.length }} 个模块，归档过程采用事务落库与幂等防重。</span>
        <el-button
          type="primary"
          size="large"
          :disabled="!canArchive || !selectedTargets.length"
          :loading="archiving"
          @click="executeArchive"
        >
          一键归档所选模块
        </el-button>
      </div>
    </section>

    <!-- 三、已归档溯源去向清单 -->
    <section v-if="meeting.archive_records?.length" class="trace-card">
      <div class="jc-eyebrow">已归档业务溯源</div>
      <div class="trace-grid">
        <div v-for="(rec, idx) in meeting.archive_records" :key="idx" class="trace-item">
          <div class="trace-top">
            <span class="jc-pill brand">{{ rec.module_label || rec.module }}</span>
            <span class="jc-small jc-muted jc-num">{{ rec.archived_at ? new Date(rec.archived_at).toLocaleString('zh-CN') : '' }}</span>
          </div>
          <div class="trace-title">{{ rec.title }}</div>
          <div class="trace-sub jc-small jc-muted">{{ rec.target_label }}</div>
          <el-button v-if="rec.route" size="small" link type="primary" @click="$emit('open-route', rec.route)">
            打开业务模块查看 ↗
          </el-button>
        </div>
      </div>
    </section>
  </div>
</template>

<script setup>
import { ElMessage } from 'element-plus'
import { computed, onMounted, reactive, ref, watch } from 'vue'
import api from '@/api/client'

const props = defineProps({
  meeting: { type: Object, required: true },
})
const emit = defineEmits(['updated', 'open-route'])

const reviewNote = ref('')
const reviewing = ref(false)
const archiving = ref(false)
const options = ref({ ops_projects: [], biz_projects: [], kb_categories: [], departments: [], users: [], business_lines: [] })

const targets = reactive({ tasks: true, project: false, kb: true, operations: false })
const cfg = reactive({
  ops_project_id: null,
  ops_school_id: null,
  action_item_ids: [],
  default_owner_id: null,
  default_due_date: '',
  project_mode: 'existing',
  biz_project_id: null,
  create_milestones: false,
  new_project_name: '',
  new_project_customer: '',
  new_project_line: 'XY',
  new_project_is_key: false,
  kb_category: '',
  kb_subcategory: '',
  kb_visibility: 'all',
  kb_visible_depts: [],
})

const canArchive = computed(() => ['approved', 'archived'].includes(props.meeting?.review_status))
const selectedTargets = computed(() => Object.entries(targets).filter(([, v]) => v).map(([k]) => k))
const selectedOpsSchools = computed(() => options.value.ops_projects.find(p => p.id === cfg.ops_project_id)?.schools || [])
const selectedKbSubs = computed(() => options.value.kb_categories.find(c => c.name === cfg.kb_category)?.children || [])

const reviewStatusTitle = computed(() => ({
  draft: '会议草稿阶段',
  processing: '正在转写或 AI 整理中',
  pending_review: '待人工审核确认',
  approved: '已人工审核通过',
  rejected: '已驳回，待修改后重提',
  archived: '已审核并通过一键归档落地',
}[props.meeting?.review_status] || '待审核'))

const reviewStatusBadge = computed(() => ({
  draft: '草稿',
  processing: '处理中',
  pending_review: '待审核',
  approved: '审核通过',
  rejected: '已驳回',
  archived: '已归档',
}[props.meeting?.review_status] || '草稿'))

const reviewPillClass = computed(() => ({
  draft: '',
  processing: 'info',
  pending_review: 'warn',
  approved: 'up',
  rejected: 'down',
  archived: 'brand',
}[props.meeting?.review_status] || ''))

const reviewStatusDesc = computed(() => ({
  draft: '完善录音转写或 AI 整理后，提交人工审核或直接核对通过。',
  processing: '系统正在后台自动处理录音转写与方案整理，完成后即可审核。',
  pending_review: '请核对摘要、决策、行动项与方案白板，确认无误后点击「审核通过」，有问题可「驳回修改」。',
  approved: '人工审核已通过，可在下方勾选目标业务模块一键归档落地。',
  rejected: '请按驳回意见修改会议内容或白板后重新提交审核。',
  archived: '会议成果已归档落地至对应业务模块，可随时补充归档其他模块。',
}[props.meeting?.review_status] || ''))

const logActionLabel = a => ({ submit: '提交审核', approve: '审核通过', reject: '驳回修改', reopen: '重新打开', archive: '一键归档' }[a] || a)

function syncDefaults() {
  const m = props.meeting
  if (!m) return
  cfg.new_project_name = m.title || ''
  cfg.action_item_ids = (m.action_items || []).filter(a => !a.archived_task_id).map(a => a.id)
  if (!cfg.ops_project_id && options.value.ops_projects[0]) cfg.ops_project_id = options.value.ops_projects[0].id
  if (!cfg.biz_project_id && options.value.biz_projects[0]) cfg.biz_project_id = options.value.biz_projects[0].id
  if (!cfg.kb_category && options.value.kb_categories[0]) cfg.kb_category = options.value.kb_categories[0].name
}

async function loadOptions() {
  try {
    options.value = await api.get('/meetings/archive-options', {}, { silent: true })
    syncDefaults()
  } catch {}
}

async function doReview(action) {
  if (action === 'reject' && !reviewNote.value.trim()) {
    ElMessage.warning('驳回时请先填写驳回意见与修改要求')
    return
  }
  reviewing.value = true
  try {
    const updated = await api.post(`/meetings/${props.meeting.id}/review`, {
      action,
      note: reviewNote.value.trim(),
      expected_revision: props.meeting.revision,
    })
    reviewNote.value = ''
    ElMessage.success({ submit: '已提交人工审核', approve: '审核已通过，已解锁一键归档', reject: '已驳回，待修改后重提', reopen: '已重新打开编辑' }[action])
    emit('updated', updated)
  } finally {
    reviewing.value = false
  }
}

async function executeArchive() {
  if (!canArchive.value || !selectedTargets.value.length || archiving.value) return
  archiving.value = true
  try {
    const res = await api.post(`/meetings/${props.meeting.id}/archive`, {
      targets: selectedTargets.value,
      ...cfg,
    })
    ElMessage.success(`归档成功，已写入 ${res.created?.length || 0} 条业务记录`)
    emit('updated', res.meeting)
  } finally {
    archiving.value = false
  }
}

watch(() => props.meeting?.id, syncDefaults, { immediate: true })
onMounted(loadOptions)
</script>

<style scoped>
.arch-shell { display: grid; gap: 18px; }
.rev-card, .dispatch-card, .trace-card {
  background: #fff;
  border: 1px solid var(--jc-line);
  border-radius: 12px;
  padding: 18px;
  display: grid;
  gap: 14px;
}
.rev-card.st-approved { border-color: rgba(47, 107, 79, 0.35); background: #fbfdfb; }
.rev-card.st-rejected { border-color: rgba(166, 61, 50, 0.38); background: #fdfaf9; }
.rev-top { display: flex; justify-content: space-between; gap: 16px; flex-wrap: wrap; }
.rev-title-row { display: flex; align-items: center; gap: 10px; margin-top: 4px; }
.rev-title-row h3, .disp-head h3 { margin: 0; font-size: 16px; color: var(--jc-ink); }
.rev-form { display: grid; gap: 10px; }
.rev-actions { display: flex; align-items: center; gap: 8px; flex-wrap: wrap; }
.rev-logs { border-top: 1px solid var(--jc-line-2); padding-top: 12px; }
.log-list { display: grid; gap: 6px; }
.log-row {
  display: grid; grid-template-columns: 78px 80px 1fr auto; gap: 10px; align-items: center;
  font-size: 12.5px; padding: 6px 10px; background: var(--jc-surface-2); border-radius: 6px;
}
.log-act { font-weight: 600; color: var(--jc-brand); }
.log-note { color: var(--jc-ink-2); }

.dispatch-card.locked { opacity: 0.88; }
.disp-head { display: flex; align-items: flex-start; justify-content: space-between; gap: 12px; flex-wrap: wrap; }
.mod-grid { display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 14px; }
.mod-box {
  border: 1px solid var(--jc-line);
  border-radius: 10px;
  padding: 14px;
  background: var(--jc-surface-2);
  display: grid;
  gap: 12px;
  align-content: start;
  transition: border-color 0.15s ease, background 0.15s ease;
}
.mod-box.active { border-color: var(--jc-brand); background: #fff; box-shadow: 0 2px 10px rgba(27, 50, 117, 0.06); }
.mod-toggle { display: flex; align-items: flex-start; gap: 10px; cursor: pointer; }
.mod-body { display: grid; gap: 8px; padding-top: 8px; border-top: 1px solid var(--jc-line-2); }
.m-lbl { font-size: 12px; color: var(--jc-ink-3); font-weight: 500; }
.m-two { display: grid; grid-template-columns: 1fr 1fr; gap: 8px; }
.action-pick { display: grid; gap: 6px; max-height: 160px; overflow-y: auto; padding-top: 4px; }
.pick-row {
  display: flex; align-items: center; gap: 8px; font-size: 12.5px;
  padding: 6px 8px; border-radius: 6px; background: var(--jc-surface-2);
}
.pick-row .jc-pill { flex-shrink: 0; }
.pick-title { flex: 1; min-width: 0; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.disp-foot { display: flex; align-items: center; justify-content: space-between; gap: 12px; flex-wrap: wrap; border-top: 1px solid var(--jc-line-2); padding-top: 14px; }

.trace-grid { display: grid; grid-template-columns: repeat(auto-fill, minmax(240px, 1fr)); gap: 12px; }
.trace-item {
  border: 1px solid var(--jc-line);
  border-radius: 10px;
  padding: 12px;
  background: var(--jc-surface-2);
  display: grid;
  gap: 6px;
}
.trace-top { display: flex; align-items: center; justify-content: space-between; gap: 8px; }
.trace-title { font-size: 13.5px; font-weight: 600; color: var(--jc-ink); }
@media (max-width: 900px) {
  .mod-grid { grid-template-columns: 1fr; }
  .log-row { grid-template-columns: 1fr; gap: 4px; }
}
</style>
