<template>
  <section>
    <el-collapse v-if="report.withheld_equipment?.length" class="unmatched">
      <el-collapse-item name="equipment" :title="'设备成本 · ' + report.withheld_equipment.length + ' 条企微审批未计入'">
        <p>已有设备成本或已核对的月份优先保留原金额。下列审批未加入支出和利润计算，请按审批编号核实。</p>
        <el-table :data="report.withheld_equipment" row-key="key" max-height="280">
          <el-table-column label="付款日" prop="date" width="115" />
          <el-table-column label="来源" prop="source" width="135" />
          <el-table-column label="审批编号" prop="note" min-width="190" />
          <el-table-column label="金额（元）" min-width="128" align="right">
            <template #default="{ row }">{{ yuanAmount(row.amount) }}</template>
          </el-table-column>
          <el-table-column label="未计入原因" prop="reason" min-width="240" />
          <el-table-column v-if="report.unmatched" width="112">
            <template #default="{ row }">
              <el-button v-if="row.kind === 'assignment'" link type="danger" :disabled="busy" @click="remove(row)">取消归集</el-button>
            </template>
          </el-table-column>
        </el-table>
      </el-collapse-item>
    </el-collapse>
    <el-collapse v-if="report.unmatched?.length" class="unmatched">
      <el-collapse-item name="unmatched" :title="'待归集 · ' + report.unmatched.length + ' 条已通过的企微明细未填项目'">
        <p>这里列出本年度各项目尚未归集的明细。请按审批单号核实原单，再归入「{{ report.project.name }}」。行政支出不在此列。</p>
        <el-table :data="report.unmatched" row-key="key" max-height="300">
          <el-table-column label="发生日期" prop="date" width="114" />
          <el-table-column label="来源" prop="source" min-width="115" />
          <el-table-column label="审批单号与明细" prop="note" min-width="188" />
          <el-table-column label="费用类型" prop="category" min-width="140" show-overflow-tooltip />
          <el-table-column label="金额（元）" min-width="118" align="right">
            <template #default="{ row }">{{ yuanAmount(row.amount) }}</template>
          </el-table-column>
          <el-table-column label="归入科目" width="172">
            <template #default="{ row }">
              <span v-if="row.choices.length === 1">{{ catalog.metrics[row.choices[0]] }}</span>
              <el-select v-else v-model="selected[row.key]" size="small" placeholder="核对后选择">
                <el-option v-for="key in row.choices" :key="key" :value="key" :label="catalog.metrics[key]" />
              </el-select>
            </template>
          </el-table-column>
          <el-table-column label="操作" width="128" fixed="right">
            <template #default="{ row }">
              <el-button link type="primary" :disabled="busy || (row.choices.length > 1 && !selected[row.key])"
                         @click="assign(row)">归入当前项目</el-button>
            </template>
          </el-table-column>
        </el-table>
      </el-collapse-item>
    </el-collapse>
    <div class="actions">
      <el-select v-model="month" clearable placeholder="全部月份" aria-label="明细月份" style="width: 120px">
        <el-option v-for="m in 12" :key="m" :label="m + '月'" :value="m" />
      </el-select>
      <el-select v-model="metric" clearable placeholder="全部科目" aria-label="明细科目" style="width: 155px">
        <el-option v-for="(label, key) in catalog.metrics" :key="key" :label="label" :value="key" />
      </el-select>
      <el-select v-model="source" clearable placeholder="全部来源" aria-label="明细来源" style="width: 170px">
        <el-option v-for="name in sources" :key="name" :value="name" />
      </el-select>
      <el-checkbox v-model="excluded">已移除（{{ report.review.excluded }}）</el-checkbox>
      <span class="jc-spacer" />
      <span class="jc-muted">共 {{ rows.length }} 条</span>
      <el-button v-if="catalog.writable.length" type="primary" :icon="Plus" @click="start">新增明细</el-button>
    </div>
    <p class="jc-muted">只更改本项目经营表。自动来源可移除和恢复，上传或手工新增的记录可删除。未收和利润按明细自动计算。</p>
    <el-table :data="rows.slice((page - 1) * size, page * size)" row-key="key" max-height="50vh"
              :empty-text="excluded ? '没有已移除的来源记录' : '此范围暂无明细'">
      <el-table-column label="日期" prop="date" width="120" />
      <el-table-column label="科目" min-width="120"><template #default="{ row }">{{ catalog.metrics[row.metric] }}</template></el-table-column>
      <el-table-column label="金额（元）" min-width="135" align="right">
        <template #default="{ row }"><span class="jc-num">{{ yuanAmount(row.amount) }}</span></template>
      </el-table-column>
      <el-table-column label="来源" prop="source" min-width="145">
        <template #default="{ row }">{{ row.source }} <el-tag v-if="row.equipment_fallback" size="small" type="info">设备兜底</el-tag></template>
      </el-table-column>
      <el-table-column label="来源编号或说明" prop="note" min-width="220" show-overflow-tooltip />
      <el-table-column label="操作" width="100" fixed="right" align="center">
        <template #default="{ row }">
          <el-button v-if="row.kind === 'assignment' && report.unmatched" link type="danger"
                     @click="remove(row)">取消归集</el-button>
          <el-button v-else-if="row.excluded && catalog.writable.includes(row.metric)" link type="primary"
                     :disabled="busy" @click="restore(row)">恢复</el-button>
          <el-button v-else-if="row.kind !== 'assignment' && !row.excluded && catalog.deletable.includes(row.metric)" link type="danger"
                     @click="remove(row)">{{ row.kind === 'auto' ? '移除' : '删除' }}</el-button>
          <span v-else class="jc-muted">只读</span>
        </template>
      </el-table-column>
    </el-table>
    <el-pagination v-if="rows.length > size" v-model:current-page="page" :page-size="size" :total="rows.length"
                   class="pager" layout="prev, pager, next" :pager-count="5" />
    <el-dialog v-model="adding" title="新增经营明细" append-to-body width="min(480px,94vw)"
               align-center :close-on-click-modal="false" :show-close="!busy" :close-on-press-escape="!busy">
      <p class="target">{{ report.project.name }} · {{ report.year }} 年</p>
      <el-form label-position="top" @submit.prevent="create">
        <el-form-item label="科目" required>
          <el-select v-model="draft.metric" aria-label="新增科目">
            <el-option v-for="key in catalog.writable" :key="key" :label="catalog.metrics[key]" :value="key" />
          </el-select>
        </el-form-item>
        <el-form-item :label="monthly ? '月份' : '发生日期'" required>
          <el-date-picker v-model="draft.date" :type="monthly ? 'month' : 'date'" value-format="YYYY-MM-DD"
                          aria-label="明细日期" :clearable="false" :disabled-date="outside" style="width:100%" />
        </el-form-item>
        <el-form-item label="金额（元）" required>
          <el-input v-model.trim="draft.amount" inputmode="decimal" placeholder="精确到分，冲销请填负数" maxlength="16" />
        </el-form-item>
        <el-form-item label="说明"><el-input v-model.trim="draft.note" placeholder="填写凭证编号或补录原因" maxlength="200" /></el-form-item>
        <p v-if="monthly" class="jc-warn">按月登记合计，每月每个科目只保留一个金额。</p>
        <p v-else-if="['bonus', 'tea_wine'].includes(draft.metric)" class="jc-muted">会自动并入招待费，无需重复登记。</p>
      </el-form>
      <template #footer>
        <el-button :disabled="busy" @click="adding = false">取消</el-button>
        <el-button type="primary" :loading="busy" @click="create">确认新增</el-button>
      </template>
    </el-dialog>
  </section>
</template>

<script setup>
import { computed, reactive, ref, watch } from 'vue'
import { ElMessage, ElMessageBox } from 'element-plus'
import { Plus } from '@element-plus/icons-vue'
import dayjs from 'dayjs'
import api from '@/api/client'
import { deleteRecord } from '@/composables/useRecordDeletion'
import { yuanAmount } from '@/utils/format'

const props = defineProps({ report: Object, params: Object, catalog: Object })
const emit = defineEmits(['saved', 'busy'])
const url = '/reports/profit/operating/entries'
const month = ref(null), metric = ref(''), source = ref(''), excluded = ref(false)
const page = ref(1), size = 30, adding = ref(false), busy = ref(false)
const draft = reactive({ date: '', metric: '', amount: '', note: '' })
const selected = reactive({})
const monthly = computed(() => ['payroll', 'tax'].includes(draft.metric))
const sources = computed(() => [...new Set(props.report.entries.map(item => item.source))])
const rows = computed(() => props.report.entries.filter(item =>
  (!month.value || Number(item.date.slice(5, 7)) === month.value) && (!metric.value || item.metric === metric.value)
  && (!source.value || item.source === source.value) && item.excluded === excluded.value))
watch([month, metric, source, excluded], () => { page.value = 1 })
function outside(d) { return d.getFullYear() !== props.report.year }
function start() {
  const date = dayjs().year(props.report.year)
  Object.assign(draft, { metric: props.catalog.writable.includes(metric.value) ? metric.value : props.catalog.writable[0],
    date: (month.value ? date.month(month.value - 1) : date).format('YYYY-MM-DD'), amount: '', note: '' })
  adding.value = true
}
async function save(fn, message) {
  if (busy.value) return
  busy.value = true
  emit('busy', true)
  try {
    await fn()
    adding.value = false
    ElMessage.success(message)
    emit('saved')
  } catch { /* API 客户端显示错误 */ }
  finally { busy.value = false; emit('busy', false) }
}
function create() {
  if (!/^-?\d{1,12}(\.\d{1,2})?$/.test(draft.amount)) return ElMessage.warning('请填写有效金额，最多两位小数')
  const date = monthly.value ? draft.date.slice(0, 7) + '-01' : draft.date
  if (!date.startsWith(props.report.year + '-')) return ElMessage.warning('请选择当前报表年份内的日期')
  save(() => api.post(url, { ...draft, date }, { params: { project: props.params.project } }), '经营明细已新增')
}
async function assign(row) {
  const metric = row.choices.length === 1 ? row.choices[0] : selected[row.key]
  const target = props.report.project.name + ' · ' + props.catalog.metrics[metric]
  try {
    await ElMessageBox.confirm('将「' + row.note + '」的 ' + yuanAmount(row.amount) + ' 元归入「' + target + '」？',
      '确认归集', { confirmButtonText: '确认归集', cancelButtonText: '取消' })
  } catch { return }
  save(() => api.post(url + '/' + row.key + '/assign', null, { params: { ...props.params, metric } }), '已归入当前项目')
}
function remove(row) {
  const auto = row.kind === 'auto'
  const assigned = row.kind === 'assignment'
  const name = [props.report.project.name, row.date, props.catalog.metrics[row.metric], yuanAmount(row.amount) + ' 元'].join(' · ')
  deleteRecord({
    endpoint: url + '/' + row.key, query: { ...props.params }, name,
    title: assigned ? '取消归集' : auto ? '从经营报表移除' : '删除经营明细',
    description: assigned ? '将「' + name + '」退回待归集列表？' :
      auto ? '确认移除「' + name + '」？原始记录会保留，可在“已移除”中恢复。' : undefined,
    confirmLabel: assigned ? '确认退回' : auto ? '确认移除' : '确认删除', onDeleted: () => emit('saved'),
  })
}
function restore(row) {
  save(() => api.post(url + '/' + row.key + '/restore', null, { params: props.params }), '已恢复到经营报表')
}
</script>

<style scoped>
.actions { display: flex; align-items: center; flex-wrap: wrap; gap: 9px; margin: 12px 0 8px; }
.pager { justify-content: flex-end; margin: 14px 0; }
.unmatched :deep(.el-collapse-item__header) { color: var(--jc-warn); font-weight: 600; }
p { margin: 8px 0 12px; font-size: 13px; line-height: 1.65; }
.target { font-weight: 600; font-size: 15px; }
</style>
