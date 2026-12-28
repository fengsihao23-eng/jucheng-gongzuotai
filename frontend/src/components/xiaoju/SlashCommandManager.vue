<!-- U15 · 管理我的 `/` 斜杠快捷指令弹窗：对接 POST/DELETE /assistant/personas/templates -->
<template>
  <el-dialog
    v-model="visible"
    title="管理我的快捷指令（/）"
    width="min(680px, calc(100vw - 24px))"
    align-center
    append-to-body
    class="slash-mgr-dlg"
  >
    <section class="sm-create">
      <h4>新增快捷指令</h4>
      <div class="sm-grid">
        <el-input v-model="form.trigger" size="small" placeholder="触发词，如 /月报" maxlength="20">
          <template #prepend>/</template>
        </el-input>
        <el-input v-model="form.title" size="small" placeholder="指令名称，如：输出项目月报" maxlength="40" />
        <el-input v-model="form.category" size="small" placeholder="分类，如：项目" maxlength="16" />
      </div>
      <el-input
        v-model="form.prompt"
        type="textarea"
        :rows="3"
        maxlength="2000"
        placeholder="输入选择该指令后自动填入输入框的完整提示词模板…"
      />
      <div class="sm-create-ft">
        <el-checkbox v-model="form.business_enabled">使用时自动开启「公司业务」</el-checkbox>
        <el-button
          size="small"
          type="primary"
          :loading="submitting"
          :disabled="!form.trigger.trim() || !form.prompt.trim()"
          @click="add"
        >添加指令</el-button>
      </div>
    </section>

    <div class="sm-section-hd">
      <b>我的自定义指令（{{ customTemplates.length }}）</b>
      <span class="jc-muted jc-small">在输入框输入 / 即可快速检索并填充</span>
    </div>

    <div v-if="customTemplates.length" class="sm-list">
      <div v-for="t in customTemplates" :key="t.id" class="sm-item">
        <div class="sm-item-hd">
          <code>{{ t.trigger }}</code>
          <b>{{ t.title }}</b>
          <StatusPill :text="t.category" />
          <StatusPill v-if="t.business_enabled" text="公司业务" tone="brand" />
          <StatusPill v-if="t.localOnly" text="本机保存" tone="warn" />
          <span class="sp" />
          <el-button link type="danger" size="small" @click="remove(t)">删除</el-button>
        </div>
        <p class="sm-prompt">{{ t.prompt }}</p>
      </div>
    </div>
    <p v-else class="sm-empty">暂未创建个人快捷指令，可在上方快速添加。</p>

    <details class="sm-builtin">
      <summary>查看系统内置快捷指令（{{ builtinTemplates.length }}）</summary>
      <div class="sm-list mt-8">
        <div v-for="t in builtinTemplates" :key="t.id" class="sm-item builtin">
          <div class="sm-item-hd">
            <code>{{ t.trigger }}</code>
            <b>{{ t.title }}</b>
            <StatusPill :text="t.category" />
          </div>
          <p class="sm-prompt">{{ t.prompt }}</p>
        </div>
      </div>
    </details>
  </el-dialog>
</template>

<script setup>
import { computed, reactive, ref } from 'vue'
import { ElMessage, ElMessageBox } from 'element-plus'
import { useXiaojuPersonas } from '@/composables/useXiaojuPersonas'

const props = defineProps({ modelValue: Boolean })
const emit = defineEmits(['update:modelValue'])

const visible = computed({
  get: () => props.modelValue,
  set: (v) => emit('update:modelValue', v),
})

const { templates, createTemplate, deleteTemplate } = useXiaojuPersonas()
const customTemplates = computed(() => templates.value.filter(t => !t.builtin))
const builtinTemplates = computed(() => templates.value.filter(t => t.builtin))

const submitting = ref(false)
const form = reactive({
  trigger: '',
  title: '',
  category: '我的',
  prompt: '',
  business_enabled: true,
})

async function add() {
  const cleanTrigger = form.trigger.trim().replace(/^\/+/, '')
  if (!cleanTrigger || !form.prompt.trim()) return
  submitting.value = true
  try {
    await createTemplate({
      trigger: '/' + cleanTrigger,
      title: form.title.trim() || cleanTrigger,
      category: form.category.trim() || '我的',
      prompt: form.prompt.trim(),
      business_enabled: form.business_enabled,
    })
    ElMessage.success('已保存快捷指令')
    form.trigger = ''
    form.title = ''
    form.prompt = ''
  } catch (err) {
    ElMessage.warning(err?.message || '保存快捷指令失败，请检查指令名是否重复或格式是否合法')
  } finally {
    submitting.value = false
  }
}

async function remove(item) {
  try {
    await ElMessageBox.confirm(`确定删除快捷指令「${item.trigger}」？`, '删除快捷指令', { type: 'warning' })
  } catch { return }
  try {
    const ok = await deleteTemplate(item)
    if (ok) ElMessage.success('已删除')
    else ElMessage.warning('内置指令不可删除')
  } catch (err) {
    ElMessage.warning(err?.message || '删除失败，请稍后重试')
  }
}
</script>

<style scoped>
.sm-create {
  padding: 12px 14px;
  border: 1px solid var(--jc-line);
  border-radius: 10px;
  background: var(--jc-surface-2);
  display: flex;
  flex-direction: column;
  gap: 10px;
  margin-bottom: 16px;
}
.sm-create h4 { margin: 0; font-size: 13.5px; color: var(--jc-ink); }
.sm-grid {
  display: grid;
  grid-template-columns: 1.1fr 1.4fr .8fr;
  gap: 8px;
}
.sm-create-ft {
  display: flex;
  align-items: center;
  justify-content: space-between;
  flex-wrap: wrap;
  gap: 8px;
}
.sm-section-hd {
  display: flex;
  align-items: center;
  justify-content: space-between;
  margin-bottom: 8px;
  font-size: 13px;
}
.sm-list {
  display: flex;
  flex-direction: column;
  gap: 8px;
  max-height: 220px;
  overflow-y: auto;
}
.sm-item {
  padding: 10px 12px;
  border: 1px solid var(--jc-line);
  border-radius: 9px;
  background: var(--jc-surface);
}
.sm-item.builtin { background: var(--jc-surface-2); }
.sm-item-hd {
  display: flex;
  align-items: center;
  gap: 8px;
  flex-wrap: wrap;
  margin-bottom: 5px;
}
.sm-item-hd code {
  padding: 1px 7px;
  border-radius: 5px;
  background: var(--jc-brand-50);
  color: var(--jc-brand);
  font-weight: 600;
  font-size: 12px;
}
.sm-item-hd b { font-size: 13px; color: var(--jc-ink); }
.sp { flex: 1; }
.sm-prompt {
  margin: 0;
  font-size: 12px;
  color: var(--jc-ink-2);
  line-height: 1.55;
  white-space: pre-wrap;
  overflow-wrap: anywhere;
}
.sm-empty {
  text-align: center;
  color: var(--jc-ink-3);
  font-size: 12.5px;
  padding: 18px 0;
  margin: 0;
}
.sm-builtin {
  margin-top: 14px;
  border-top: 1px solid var(--jc-line-2);
  padding-top: 10px;
}
.sm-builtin summary {
  cursor: pointer;
  color: var(--jc-ink-2);
  font-size: 12.5px;
  font-weight: 500;
}
@media (max-width: 600px) {
  .sm-grid { grid-template-columns: minmax(0, 1fr); }
}
</style>
