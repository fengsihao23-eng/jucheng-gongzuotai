<template>
  <el-dialog v-model="open" :title="record ? '编辑对手信息' : '添加对手信息'" append-to-body destroy-on-close
             width="min(570px, calc(100vw - 24px))" :close-on-click-modal="false"
             :close-on-press-escape="!saving" :show-close="!saving">
    <el-form ref="formRef" :model="form" label-position="top" @submit.prevent="submit">
      <el-form-item label="学校名" prop="school_name">
        <el-input v-model.trim="form.school_name" aria-label="学校名" maxlength="128" />
      </el-form-item>
      <el-form-item label="对手名" prop="competitor_name"
                    :rules="[{ required: true, whitespace: true, message: '请填写对手名' }]">
        <el-input v-model.trim="form.competitor_name" aria-label="对手名" maxlength="128" />
      </el-form-item>
      <div class="date-fields">
        <el-form-item label="签订合同时间">
          <el-date-picker v-model="form.signed_on" type="date" value-format="YYYY-MM-DD" aria-label="签订合同时间"
                          placeholder="选择签订日期" />
        </el-form-item>
        <el-form-item label="到期时间" :error="dateError">
          <el-date-picker v-model="form.expires_on" type="date" value-format="YYYY-MM-DD" aria-label="到期时间"
                          placeholder="选择到期日期" />
        </el-form-item>
      </div>
      <el-form-item label="最新动态">
        <el-input v-model.trim="form.latest_update" type="textarea" :rows="3" maxlength="6000" aria-label="最新动态"
                  :disabled="!canWriteUpdate" :placeholder="updatePlaceholder" />
      </el-form-item>
    </el-form>
    <template #footer>
      <el-button :disabled="saving" @click="open = false">取消</el-button>
      <el-button type="primary" :loading="saving" :disabled="!!dateError" @click="submit">保存</el-button>
    </template>
  </el-dialog>
</template>

<script setup>
import { computed, reactive, ref, watch } from 'vue'

const open = defineModel({ type: Boolean, required: true })
const props = defineProps({
  record: { type: Object, default: null },
  saving: Boolean,
  canWriteUpdate: { type: Boolean, default: true },
  appendUpdate: Boolean,
})
const emit = defineEmits(['save'])
const formRef = ref()
const form = reactive({ school_name: '', competitor_name: '', signed_on: null, expires_on: null, latest_update: '' })
const dateError = computed(() => form.signed_on && form.expires_on && form.expires_on < form.signed_on
  ? '到期时间不能早于签订合同时间' : '')
const updatePlaceholder = computed(() => {
  if (!props.canWriteUpdate) return '需动态反馈权限'
  return props.appendUpdate && props.record ? '填写后追加一条动态' : ''
})

watch(open, (value) => {
  if (!value) return
  const record = props.record
  Object.assign(form, {
    school_name: record?.school_name ?? '',
    competitor_name: record?.competitor_name ?? '',
    signed_on: record?.signed_on ?? null,
    expires_on: record?.expires_on ?? null,
    latest_update: props.appendUpdate ? '' : record?.latest_update ?? '',
  })
}, { immediate: true })

async function submit() {
  if (props.saving || dateError.value || !formRef.value) return
  if (!await formRef.value.validate().catch(() => false)) return
  emit('save', { ...form, latest_update: props.canWriteUpdate ? form.latest_update : undefined })
}
</script>

<style scoped>
.date-fields { display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 14px; }
.date-fields .el-date-editor { width: 100%; }
@media (max-width: 480px) {
  .date-fields { grid-template-columns: minmax(0, 1fr); gap: 0; }
}
</style>
