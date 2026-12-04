<template>
  <el-dialog :model-value="modelValue" :title="isEdit ? '编辑催收任务' : '新建催收任务'"
             class="jc-arrears-dialog"
             width="min(470px, calc(100vw - 32px))" align-center append-to-body
             :close-on-click-modal="false" :close-on-press-escape="!busy" :show-close="!busy"
             @update:model-value="value => !busy && emit('update:modelValue', value)">
    <p class="jc-ar-form-note">
      绑定<b>已有的</b>企业微信共享盘 Excel 文件（只读源文件），<b>必须指定文件地址</b>；多个任务可共用同一份文件。
    </p>
    <el-form label-position="top" @submit.prevent="save">
      <el-form-item label="任务名称 *" :error="fieldError">
        <el-input v-model="form.title" placeholder="如：催收四" maxlength="200" aria-label="任务名称" />
      </el-form-item>
      <el-form-item label="副标题（自定义文本）">
        <el-input v-model="form.subtitle" placeholder="可填任意内容，仅作卡片辅助标识" maxlength="200"
                  aria-label="副标题" />
      </el-form-item>
      <el-form-item label="Excel 文件地址 *">
        <el-input v-model="form.source_url" placeholder="企微在线表格链接 / wedrive:微盘文件ID"
                  maxlength="500" aria-label="Excel 文件地址" />
      </el-form-item>
      <el-form-item label="运营商标记">
        <span class="jc-ar-fixed-chip">{{ operatorLabel }}（由当前业务自动确定，不可修改）</span>
      </el-form-item>
      <el-form-item label="备注">
        <span class="jc-ar-muted">副标题即卡片上的自定义辅助文本；此处无其它业务字段。</span>
      </el-form-item>
    </el-form>
    <template #footer>
      <el-button :disabled="busy" @click="emit('update:modelValue', false)">取消</el-button>
      <el-button type="primary" :loading="busy" @click="save">保存</el-button>
    </template>
  </el-dialog>
</template>

<script setup>
import { computed, ref, watch } from 'vue'
import { arrearsApi } from './useArrears'

const props = defineProps({
  modelValue: { type: Boolean, default: false },
  initial: { type: Object, default: null },
  op: { type: String, default: 'telecom' },
  password: { type: String, default: '' },
})
const emit = defineEmits(['update:modelValue', 'saved'])
const isEdit = computed(() => Boolean(props.initial && props.initial.id))
const operatorLabel = computed(() => (props.op === 'mobile' ? '移动' : '电信'))
// operator 恒由当前业务产生，完全不进表单状态，用户无法选择或伪造。
const form = ref({ title: '', subtitle: '', source_url: '' })
const fieldError = ref(''), busy = ref(false)

function prefill() {
  form.value = {
    title: props.initial?.title || '',
    subtitle: props.initial?.subtitle || '',
    source_url: props.initial?.source_url || '',
  }
  fieldError.value = ''
}
watch(() => props.modelValue, value => { if (value) prefill() }, { immediate: true })

async function save() {
  if (busy.value) return
  if (!form.value.title.trim()) { fieldError.value = '请填写任务名称'; return }
  if (!form.value.source_url.trim()) { fieldError.value = '请填写企微文件地址'; return }
  fieldError.value = ''
  busy.value = true
  try {
    // 请求体不含 operator；业务上下文通过 op 参数由后端固定写入运营商标记。
    const payload = {
      title: form.value.title.trim(),
      subtitle: form.value.subtitle.trim(),
      source_url: form.value.source_url.trim(),
    }
    if (isEdit.value) {
      // 编辑保存携带 password，后端内部构造 DeletionIn 做二次验证，无法绕过。
      await arrearsApi.updateTask(props.initial.id, { ...payload, password: props.password }, props.op)
    } else {
      await arrearsApi.createTask(payload, props.op)
    }
    emit('update:modelValue', false)
    emit('saved')
  } catch (err) {
    fieldError.value = err?.message || '保存失败，请重试'
  } finally {
    busy.value = false
  }
}
</script>
