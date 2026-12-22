<template>
  <div class="hr-files">
    <input ref="picker" type="file" multiple hidden :accept="accept" @change="add($event.target.files); $event.target.value = ''" />
    <button type="button" class="drop" :disabled="busy" @click="picker.click()" @dragover.prevent @drop.prevent="add($event.dataTransfer.files)">
      <el-icon><Upload /></el-icon>
      <strong>{{ files.length ? '继续添加文件' : title }}</strong>
      <span>{{ tip }}</span>
    </button>
    <div v-for="(file, i) in files" :key="i" class="selected">
      <span :title="file.name">{{ file.name }}</span>
      <small>{{ busy ? '处理中' : failed ? '请核对' : '已选择' }}</small>
      <button type="button" :disabled="busy" :aria-label="'移除 ' + file.name" @click="files.splice(i, 1); error = ''">移除</button>
    </div>
    <p v-if="error" role="alert">{{ error }}</p>
  </div>
</template>
<script setup>
import { ref } from 'vue'
import { Upload } from '@element-plus/icons-vue'
const files = defineModel({ type: Array, required: true })
const props = defineProps({ title: String, tip: String, accept: String, busy: Boolean, failed: Boolean, roster: Boolean })
const picker = ref(null), error = ref('')
function add(items) {
  if (!items?.length || props.busy) return
  const rejected = []
  for (const file of items) {
    const ext = file.name.toLowerCase().match(/\.[a-z0-9]+$/)?.[0]
    if (!file.size || !props.accept.split(',').includes(ext)) rejected.push(file.name + ' 格式不支持或为空')
    else if (files.value.includes(file)) rejected.push(file.name + ' 已选择')
    else if (props.roster && (files.value.length >= 20 || file.size > 10 * 1024 ** 2 || files.value.reduce((sum, f) => sum + f.size, file.size) > 50 * 1024 ** 2)) {
      rejected.push(file.name + ' 超过数量或大小限制')
    } else files.value.push(file)
  }
  error.value = rejected.length ? '未加入 ' + rejected.join('、') : ''
}
</script>
<style scoped>
.hr-files { min-width: 0; }
button { cursor: pointer; background: none; font: inherit; color: var(--jc-brand); border: 0; }
button:disabled { opacity: .6; cursor: default; }
.drop { display: grid; justify-items: center; width: 100%; gap: 7px; padding: 22px 12px; border-radius: 10px; background: #f8faff; border: 1px dashed #becde4; color: #2e4266; line-height: 1.5; }
.drop:hover { border-color: #597cb1; }
.drop .el-icon { font-size: 24px; }
.drop span, small { font-size: 12px; color: #586983; }
.selected { display: grid; grid-template-columns: minmax(0,1fr) auto auto; align-items: center; gap: 10px; padding: 8px 0; border-bottom: 1px solid var(--jc-line-2); font-size: 13px; }
.selected span { overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
p { color: var(--jc-down); overflow-wrap: anywhere; font-size: 13px; }
</style>
