<template>
  <section v-if="shown" class="sync-review" aria-label="同步异常核对" data-audit-private>
    <div class="notice">
      <el-icon><Warning /></el-icon>
      <div>
        <strong>{{ heading }}</strong>
        <p v-if="review">待核对行不会随本次发布写入。{{ report.eligible ? '本次有 ' + report.eligible + ' 行通过校验。' : '请修正后重新读取。' }}</p>
        <p v-else-if="interrupted">请检查企微原件、授权和表头设置，再重新读取预览。</p>
        <p v-else>请核对本次源表与上次发布版本的差异。</p>
        <small v-if="report.missing">源表移除 {{ report.missing }} 行，请核实是否仍需保留。</small>
      </div>
    </div>
    <div v-if="sample.length" class="samples">
      <div v-for="item in sample" :key="item.position">
        <b>源行 {{ item.position }}</b>
        <span>{{ item.hint }}</span>
      </div>
    </div>
    <div v-if="vehicle" class="vehicle-hint">车辆按完整车牌号关联，请核对省份简称、字母和数字。只填尾号无法确定车辆。</div>
    <div class="buttons">
      <el-button v-if="review" size="small" type="primary" :disabled="busy" @click="emit('review')">查看待核对行</el-button>
      <el-button size="small" :disabled="busy" @click="emit('edit')">{{ source.mode === 'document' ? '修改文档关联' : '修改字段映射' }}</el-button>
      <el-button size="small" :disabled="busy" @click="emit('reload')">重新读取预览</el-button>
    </div>
  </section>
</template>
<script setup>
import { computed } from 'vue'
import { Warning } from '@element-plus/icons-vue'

const props = defineProps({ source:Object, run:Object, busy:Boolean, vehicleAllowed:Boolean })
const emit = defineEmits(['review','edit','reload'])
const current = computed(() => props.source.current_run)
const report = computed(() => current.value?.report || {})
const review = computed(() => Number(report.value.review) || 0)
const interrupted = computed(() => current.value?.status === 'error')
const shown = computed(() => interrupted.value || review.value || report.value.missing)
const heading = computed(() => interrupted.value ? '读取中断' : review.value ? review.value + ' 行数据待核对' : '源表内容有变化')
const vehicle = computed(() => props.vehicleAllowed && !!(props.source.mapping?.links?.vehicle || props.source.mapping?.fixed?.vehicle))
function guide(issues) {
  const text = issues.join(' ')
  if (/车牌/.test(text)) return '核对完整车牌号及对应车辆档案'
  if (/重复|多次/.test(text)) return '唯一标识重复，请核对源表或调整唯一键'
  if (/公式|复杂字段|图片/.test(text)) return '请核对原件中的公式和字段格式'
  if (/稳定标识|唯一/.test(text)) return '请补全用于识别记录的字段'
  if (/对应|不一致|关联/.test(text)) return '请核对关联编号和业务归属'
  return '请查看源行及核对说明'
}
const sample = computed(() => props.run?.id !== current.value?.id ? [] :
  (props.run.items || []).filter(row => row.status === 'review').slice(0,3)
    .map(row => ({position:row.position,hint:guide(row.issues || [])})))
</script>

<style scoped>
.sync-review { display:grid; gap:10px; padding:14px 16px; margin:14px 0; border:1px solid #ebd7b1; border-radius:11px; background:#fffbf3; color:#503f2c; font-size:13px; line-height:1.6; overflow-wrap:anywhere; }
.notice,.buttons,.samples > div { display:flex; align-items:center; gap:9px; }
.notice { align-items:flex-start; }
.notice .el-icon { color:#b47720; flex:none; font-size:19px; margin-top:2px; }
.notice strong { font-size:15px; }
p { margin:2px 0 0; }
small,.vehicle-hint { color:#80571f; font-size:12px; }
.samples { display:grid; gap:5px; padding:8px 10px; border-radius:8px; background:#fff; }
.samples b { font-weight:550; color:#865218; min-width:62px; }
.samples span { color:#565f70; flex:1; }
.buttons { flex-wrap:wrap; }
.buttons .el-button { margin:0; }
@media (max-width:540px) {
  .sync-review { padding:12px; }
  .buttons .el-button { min-height:34px; flex:1 1 100px; }
}
</style>
