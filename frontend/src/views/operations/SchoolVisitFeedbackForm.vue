<template>
  <TaskFeedbackForm ref="formRef" v-model:drafting="drafting" :form="form" :saving="saving" :draft-endpoint="draftEndpoint">
    <template #before>
      <el-form-item label="实际跟进日期" prop="occurred_on" :rules="[{ required: true, message: '选择实际跟进日期' }]">
        <el-date-picker v-model="form.occurred_on" type="date" value-format="YYYY-MM-DD" aria-label="实际跟进日期" />
      </el-form-item>
    </template>
    <el-form-item label="下次跟进日期（可选）">
      <el-date-picker v-model="form.next_contact_date" type="date" value-format="YYYY-MM-DD" aria-label="下次跟进日期" />
    </el-form-item>
    <el-form-item v-if="canTransition && form.status === 'done'" label="转入目标客户（可选）">
      <el-select v-model="form.target_stage" aria-label="转入目标客户" placeholder="保持当前阶段" clearable>
        <el-option label="已签约" value="won" />
        <el-option label="运营中" value="operating" />
      </el-select>
    </el-form-item>
  </TaskFeedbackForm>
</template>

<script setup>
import { ref } from 'vue'
import TaskFeedbackForm from './TaskFeedbackForm.vue'

defineProps({ form: { type: Object, required: true }, saving: Boolean, canTransition: Boolean, draftEndpoint: String })
const drafting = defineModel('drafting', { type: Boolean, default: false })
const formRef = ref()
defineExpose({ validate: () => formRef.value?.validate() })
</script>

<style scoped>
:deep(.el-select) { width: 100%; }
</style>
