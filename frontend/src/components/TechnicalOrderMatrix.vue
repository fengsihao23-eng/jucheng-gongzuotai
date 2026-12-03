<template>
  <Panel title="人员工单类型统计" sub="按负责人、售后内容和所属项目统计，点击数量查看工单" :padding="false" :loading="loading">
    <div class="matrix-filters">
      <el-select v-model="metric" aria-label="统计数量口径" class="matrix-filter">
        <el-option v-for="option in metrics" :key="option.key" :label="option.label" :value="option.key" />
      </el-select>
      <el-select v-if="matrix.people.length > 1" v-model="owner" aria-label="矩阵负责人" placeholder="全部负责人"
                 clearable filterable :empty-values="[null, undefined]" :value-on-clear="null" class="matrix-filter">
        <el-option v-for="person in matrix.people" :key="person.id" :label="person.name" :value="person.id" />
      </el-select>
    </div>
    <div v-if="people.length" class="matrix-scroll" tabindex="0" role="region" aria-label="人员工单统计表，可滚动查看">
      <table class="order-matrix" aria-label="按人员、售后内容和项目统计的工单数量">
        <colgroup>
          <col class="owner-column" />
          <col class="content-column" />
          <col v-for="project in matrix.projects" :key="project" />
        </colgroup>
        <thead>
          <tr>
            <th scope="col" class="owner-cell">工单负责人</th>
            <th scope="col" class="content-cell">项目/售后内容</th>
            <th v-for="project in matrix.projects" :key="project" scope="col">{{ project }}</th>
          </tr>
        </thead>
        <tbody v-for="person in people" :key="person.id">
          <tr v-for="(content, index) in matrix.contents" :key="content">
            <th v-if="index === 0" scope="rowgroup" :rowspan="matrix.contents.length" class="owner-cell">{{ person.name }}</th>
            <th scope="row" class="content-cell">{{ content }}</th>
            <td v-for="project in matrix.projects" :key="project" class="jc-num">
              <button v-if="quantity(person.id, content, project)" type="button" class="matrix-count"
                      :aria-label="`${person.name} ${content} ${project} ${activeMetric.label} ${quantity(person.id, content, project)} 张`"
                      @click="selectCell(person.id, content, project)">{{ quantity(person.id, content, project) }}</button>
              <span v-else class="jc-muted">—</span>
            </td>
          </tr>
        </tbody>
      </table>
    </div>
    <p v-else class="matrix-empty jc-muted">该月暂无工单</p>
  </Panel>
</template>

<script setup>
import { computed, ref, watch } from 'vue'

const props = defineProps({ matrix: { type: Object, required: true }, loading: Boolean })
const emit = defineEmits(['select'])
const metrics = [
  { key: 'order_count', label: '本月提交', basis: 'submitted' },
  { key: 'accepted_count', label: '其中已接单', basis: 'submitted', subset: 'accepted' },
  { key: 'completed_count', label: '当月完成', basis: 'completed' },
  { key: 'carryover_completed_count', label: '其中跨月完成', basis: 'completed', subset: 'carryover' },
]
const metric = ref('completed_count')
const activeMetric = computed(() => metrics.find(option => option.key === metric.value))
const owner = ref(null)
watch(() => props.matrix.people, people => {
  if (owner.value !== null && !people.some(person => person.id === owner.value)) owner.value = null
})
const people = computed(() => owner.value === null ? props.matrix.people : props.matrix.people.filter(person => person.id === owner.value))
const key = (ownerId, content, project) => JSON.stringify([ownerId, content, project])
const cells = computed(() => new Map(props.matrix.cells.map(cell => [key(cell.owner_id, cell.service_content, cell.project_category), cell])))
const quantity = (ownerId, content, project) => cells.value.get(key(ownerId, content, project))?.[metric.value] ?? 0

function selectCell(ownerId, content, project) {
  emit('select', { ownerId, content, project, basis: activeMetric.value.basis, subset: activeMetric.value.subset })
}
</script>

<style scoped>
.matrix-filters { display: flex; flex-wrap: wrap; gap: 8px; padding: 12px 16px; }
.matrix-filter { width: 152px; }
.matrix-scroll { max-height: 466px; overflow: auto; border-radius: 0 0 var(--jc-radius) var(--jc-radius); }
.order-matrix { --owner-width: 104px; --content-width: 242px; border-spacing: 0; table-layout: fixed; width: 100%; min-width: 1120px; font-size: 13px; }
.owner-column { width: var(--owner-width); }
.content-column { width: var(--content-width); }
th, td { padding: 5px 10px; height: 36px; border-bottom: 1px solid var(--jc-line-2); text-align: center; }
thead th { position: sticky; top: 0; z-index: 3; background: var(--jc-surface-2); color: var(--jc-ink-3); font-weight: 500; }
tbody th { background: var(--jc-surface); font-weight: 400; }
tbody + tbody tr:first-child > * { border-top: 1px solid var(--jc-line); }
.owner-cell, .content-cell { position: sticky; text-align: left; border-right: 1px solid var(--jc-line-2); }
.owner-cell { left: 0; z-index: 2; }
.content-cell { left: var(--owner-width); z-index: 1; }
thead .owner-cell, thead .content-cell { z-index: 4; }
tbody .owner-cell { font-weight: 600; vertical-align: middle; }
.matrix-count { font: inherit; color: var(--jc-brand); background: none; border: 0; border-radius: 4px; padding: 2px 8px; cursor: pointer; min-width: 26px; }
.matrix-count:hover { text-decoration: underline; background: var(--jc-brand-50); }
.matrix-empty { margin: 0; padding: 24px; text-align: center; }
@media (max-width: 600px) {
  .order-matrix { --owner-width: 76px; --content-width: 185px; min-width: 1030px; }
  th, td { padding-inline: 7px; }
}
</style>
