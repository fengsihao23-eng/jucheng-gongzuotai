<template>
  <section class="upload">
    <h3>工资社保与税费</h3>
    <p>下载「{{ report.project.name }}」{{ report.year }} 年的模板，按月填写项目合计，单位为元。只填本次要更新的金额，留空保留原值，填 0 确认零金额。</p>
    <p>可以分批上传。确认后只替换预览中的月份和科目，其他数据保持不变。请勿上传员工个人工资明细。</p>
    <p v-if="!catalog.writable.includes('tax') || !catalog.writable.includes('payroll')" class="jc-warn">当前可填{{ catalog.writable.includes('tax') ? '税费' : '工资社保' }}，请将其他列留空。</p>
    <div class="actions">
      <el-button :icon="Download" @click="download">下载 Excel 模板</el-button>
      <el-button type="primary" :icon="Upload" :disabled="loading" @click="input.click()">选择文件并预览</el-button>
      <input ref="input" type="file" accept=".xlsx" hidden @change="choose" />
      <span class="file">{{ file?.name }}</span>
    </div>
    <p v-if="error" role="alert" class="jc-down">{{ error }}</p>
    <div v-if="preview" v-loading="loading">
      <el-table :data="preview.items" max-height="340">
        <el-table-column label="月份" prop="period" width="110" />
        <el-table-column label="科目" min-width="115"><template #default="{ row }">{{ catalog.metrics[row.metric] }}</template></el-table-column>
        <el-table-column label="原金额" min-width="135" align="right"><template #default="{ row }">{{ yuanAmount(row.before) }}</template></el-table-column>
        <el-table-column label="本次金额" min-width="135" align="right"><template #default="{ row }">{{ yuanAmount(row.amount) }}</template></el-table-column>
        <el-table-column label="变更" width="100" align="center"><template #default="{ row }">
          <span :class="{ 'jc-warn': row.changed && row.before != null }">{{ !row.changed ? '不变' : row.before == null ? '新增' : '替换' }}</span>
        </template></el-table-column>
      </el-table>
      <div class="actions bottom">
        <span class="jc-muted">{{ changes ? '将更新 ' + changes + ' 项金额' : '金额一致，无需重复导入' }}</span>
        <el-button type="primary" :disabled="!changes" :loading="loading" @click="submit">确认导入</el-button>
      </div>
    </div>
  </section>
</template>

<script setup>
import { computed, ref, shallowRef } from 'vue'
import { Download, Upload } from '@element-plus/icons-vue'
import { ElMessage } from 'element-plus'
import api from '@/api/client'
import { yuanAmount } from '@/utils/format'

const props = defineProps({ report: Object, params: Object, catalog: Object })
const emit = defineEmits(['busy', 'saved'])
const url = '/reports/profit/operating'
const file = shallowRef(null), input = ref(null), preview = ref(null), error = ref(''), loading = ref(false)
const changes = computed(() => preview.value?.items.filter(i => i.changed).length || 0)
function download() { api.download(url + '/template', props.params).catch(() => {}) }
function choose(event) {
  const selected = event.target.files?.[0]
  if (!selected) return
  file.value = selected
  event.target.value = ''
  preview.value = null
  processFile('')
}
function submit() { processFile(preview.value.preview) }
async function processFile(token) {
  if (loading.value) return
  loading.value = true
  emit('busy', true)
  error.value = ''
  try {
    const result = await api.upload(url + '/upload', file.value, { preview: token }, { params: props.params })
    if (token) {
      ElMessage.success('已更新 ' + result.updated + ' 项金额')
      emit('saved')
    } else preview.value = result
  } catch (e) {
    preview.value = null
    error.value = e.message
  } finally {
    loading.value = false
    emit('busy', false)
  }
}
</script>

<style scoped>
.upload { max-width: 900px; margin: 20px auto; line-height: 1.65; }
h3 { color: var(--jc-ink); margin: 0 0 8px; }
p { margin: 4px 0; }
.actions { display: flex; align-items: center; gap: 10px; flex-wrap: wrap; margin: 22px 0; }
.actions :deep(.el-button) { margin-left: 0; }
.file { overflow-wrap: anywhere; }
.bottom { justify-content: flex-end; }
</style>
