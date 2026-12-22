<template>
  <article class="item" :class="{ expanded }" data-audit-private>
    <button type="button" class="summary" :aria-expanded="expanded" :disabled="busy" @click="emit('toggle')">
      <span>
        <small>{{ item.label }}<template v-if="item.kind"> · {{ item.kind }}</template></small>
        <b>{{ item.title }}</b>
      </span>
      <span class="state" :class="item.state">{{ status }}</span>
      <el-icon><component :is="expanded ? ArrowUp : ArrowDown" /></el-icon>
    </button>
    <div v-if="expanded" class="detail">
      <p v-if="item.reason" class="reason"><b>依据</b>{{ item.reason }}</p>
      <div v-if="current" class="linked-record">
        <small>已关联</small><strong>{{ current.label }}</strong>
        <button type="button" v-if="!item.native && current.path" class="link" @click="emit('visit',current.path)">打开关联项 <el-icon><TopRight /></el-icon></button>
      </div>
      <template v-if="!item.native">
        <fieldset v-if="choose" :disabled="busy">
          <legend>{{ item.state === 'pending' ? '选择匹配项' : '重新选择' }}</legend>
          <div v-for="target in item.targets" :key="target.id" class="option" :class="{ selected:selected === target.id }">
            <label>
              <input type="radio" :name="item.id" :value="target.id" v-model="selected" @change="confirming = ''" />
              <span>{{ target.label }}</span>
            </label>
            <button v-if="target.path" type="button" class="link" :aria-label="'查看 ' + target.label" @click="emit('visit', target.path)">查看 <el-icon><TopRight /></el-icon></button>
          </div>
        </fieldset>
        <p v-if="!item.reviewer" class="muted">仅供查看</p>
      </template>
      <p v-if="error" role="alert" class="error">{{ error }}</p>
      <div v-if="confirming" class="confirm">
        <p>{{ confirming === 'ignore' ? '确认保留为独立记录？' : '撤回本次人工决定并移回待核对？' }}</p>
        <el-button size="small" :disabled="busy" @click="confirming = ''">返回</el-button>
        <el-button size="small" type="primary" :loading="busy" @click="submit(confirming)">
          {{ confirming === 'ignore' ? '确认不关联' : '确认撤回' }}
        </el-button>
      </div>
      <div v-else class="actions">
        <button v-if="item.path" class="link" type="button" :disabled="busy" @click="emit('visit',item.path)">
          {{ item.native && item.state === 'pending' ? '前往原模块核对' : '查看原记录' }} <el-icon><TopRight /></el-icon>
        </button>
        <div class="decisions">
          <el-button v-if="item.state === 'pending'" size="small" :disabled="busy" @click="emit('defer')">{{ deferred ? '恢复提示' : '稍后处理' }}</el-button>
          <template v-if="editable">
            <el-button v-if="!item.automatic && item.state !== 'pending'" size="small" :disabled="busy" @click="confirming='reopen'">撤回决定</el-button>
            <el-button v-if="item.state !== 'ignored'" size="small" :disabled="busy" @click="confirming='ignore'">不关联</el-button>
            <el-button v-if="item.state !== 'pending' && item.targets.length && !changing" size="small" :disabled="busy" @click="changing=true">重新选择</el-button>
            <el-button v-if="choose" size="small" type="primary" :loading="busy" :disabled="!selected || selected === current?.id"
              @click="submit('link')">确认关联</el-button>
          </template>
        </div>
      </div>
    </div>
  </article>
</template>

<script setup>
import { computed, ref } from 'vue'
import { ArrowUp, ArrowDown, TopRight } from '@element-plus/icons-vue'

const props = defineProps({ item:Object, expanded:Boolean, busy:Boolean, deferred:Boolean, error:String })
const emit = defineEmits(['toggle','visit','decide','defer'])
const selected = ref(''), changing = ref(false), confirming = ref('')
const editable = computed(() => props.item.reviewer === true && !props.item.native)
const current = computed(() => props.item.targets.find(t => t.id === props.item.selected))
const choose = computed(() => editable.value && props.item.targets.length > 0 && (props.item.state === 'pending' || changing.value))
const status = computed(() => props.item.state === 'linked' ? (props.item.automatic ? '自动关联' : '已关联') :
  props.item.state === 'ignored' ? '不关联' : props.deferred ? '稍后处理' : props.item.native ? '原模块核对' : '待核对')
function submit(action) {
  if (props.busy || !editable.value) return
  emit('decide', action, action === 'link' ? selected.value : undefined)
}
</script>

<style scoped>
.item { flex:none; border:1px solid #e1e5ec; background:#fff; border-radius:13px; overflow-wrap:anywhere; }
.item.expanded { border-color:#bfcee8; box-shadow:0 4px 14px #2e42670a; }
.summary { text-align:left; width:100%; border:0; background:none; font:inherit; color:inherit; display:grid; grid-template-columns:minmax(0,1fr) auto 16px; align-items:center; gap:10px; cursor:pointer; padding:13px 16px; }
.summary b,small { display:block; line-height:1.55; }
.summary b { font-size:15px; margin-top:3px; }
small,.muted { font-size:12px; color:#6d7890; }
.state { font-size:12px; line-height:1.6; border-radius:6px; padding:3px 8px; background:#f0f2f5; color:#626d80; }
.state.pending { background:#fcf3e6; color:#89581d; }
.state.linked { background:#eaf5ef; color:#256347; }
.detail { margin-inline:16px; border-top:1px solid #ebeff4; font-size:13px; line-height:1.65; padding:0 0 13px; }
.reason { color:#505e73; margin:12px 0; white-space:pre-line; }
.reason b { color:#314061; margin-right:10px; }
.linked-record { padding:10px 12px; background:#f4f7fb; border-radius:8px; }
.linked-record .link { margin-left:10px; }
fieldset { margin:0; padding:0; border:0; display:grid; gap:7px; min-width:0; }
legend { font-weight:550; padding:0; margin:10px 0 5px; }
.option { border:1px solid #e2e6ee; border-radius:9px; display:flex; align-items:center; gap:6px; padding-right:10px; }
.option.selected { background:#f1f5fd; border-color:#859fd1; }
label { display:flex; align-items:center; flex:1; cursor:pointer; padding:10px; gap:9px; min-width:0; }
label span { min-width:0; }
input { width:16px; height:16px; accent-color:var(--jc-brand); flex:none; margin:0; }
.link { display:inline-flex; align-items:center; border:none; background:none; gap:4px; color:var(--jc-brand); font:inherit; cursor:pointer; padding:4px 0; flex:none; }
.link:hover { text-decoration:underline; }
.actions,.decisions { display:flex; flex-wrap:wrap; align-items:center; justify-content:space-between; gap:7px; }
.actions,.confirm { margin-top:12px; }
.decisions { justify-content:flex-end; margin-left:auto; }
.decisions .el-button { margin:0; }
.error { color:var(--jc-down); }
@media(max-width:520px) {
  .summary { padding:12px; gap:6px; }
  .summary b { font-size:14px; }
  .detail { margin-inline:12px; }
  .decisions .el-button,.confirm .el-button { padding-inline:9px; min-height:36px; }
}
</style>
