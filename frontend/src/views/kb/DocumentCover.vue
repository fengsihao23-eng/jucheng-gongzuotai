<template>
  <span class="kb-cover" :class="[kind, 'paper-' + variant]" aria-hidden="true">
    <span class="paper">
      <span class="byline">
        <span class="department"><i />{{ doc.department_name || doc.category }}</span>
        <span>{{ date(doc.updated_at) }}</span>
      </span>
      <strong>{{ doc.title }}</strong>
      <span v-if="doc.summary && doc.summary !== text" class="abstract">{{ doc.summary }}</span>
      <span v-for="(line, i) in lines" :key="i" class="paragraph" :class="{ heading: heading.test(line) }">{{ line }}</span>
      <span v-if="!lines.length && !doc.summary" class="stamp">{{ doc.subcategory || doc.category }}</span>
    </span>
    <span class="caption">
      <el-icon><Document /></el-icon>
      <span><b>{{ doc.title }}</b><small>{{ [doc.category, doc.subcategory, doc.uploader].filter(Boolean).join(' · ') }}</small></span>
    </span>
  </span>
</template>

<script setup>
import { computed } from 'vue'
import { Document } from '@element-plus/icons-vue'
import { date } from '@/utils/format'

const props = defineProps({ doc: { type: Object, required: true } })
const kind = computed(() => /协议|合同|条款/.test(props.doc.title + props.doc.category) ? 'contract'
  : /进度|报表|记录|明细|清单/.test(props.doc.title + props.doc.category) ? 'ledger' : 'article')
const variant = computed(() => [...String(props.doc.id)].reduce((n, c) => n + c.charCodeAt(0), 0) % 5)
const text = computed(() => String(props.doc.preview || '').trim())
const heading = /^(?:[一二三四五六七八九十]+[、.]|第.{1,4}[条节章]|[0-9]+[.、]\s*)/
const lines = computed(() => text.value.split(/\n+/).map(t => t.replace(/^#{1,6}\s*/, '').replaceAll('**', '').trim())
  .filter(t => t && t !== props.doc.title && t !== props.doc.summary).slice(0, 11))
</script>

<style scoped>
.kb-cover {
  --tint: #f6f8fc; --accent: #355bb1; container-type: inline-size;
  display: flex; flex-direction: column; width: 100%; height: 100%; overflow: hidden;
  color: #293343; background: #fff; border: 1px solid #1a274112; border-radius: inherit; text-align: left;
}
.paper-1 { --tint: #fbf8f0; --accent: #94603d; }
.paper-2 { --tint: #f1f8f6; --accent: #2a6b60; }
.paper-3 { --tint: #fdf6f4; --accent: #a84d45; }
.paper-4 { --tint: #f6f4fb; --accent: #655594; }
.paper {
  display: block; flex: 1; min-height: 0; padding: 5.5cqw 7cqw; background: var(--tint);
  overflow: hidden; line-height: 1.75; font-size: 2.68cqw; overflow-wrap: anywhere;
}
.byline, .department, .caption { display: flex; align-items: center; gap: 1.6cqw; }
.byline { justify-content: space-between; font-size: 2.5cqw; color: var(--accent); line-height: 1.25; }
.department { font-weight: 600; }
.department i { display: block; width: 1.8cqw; height: 1.8cqw; background: currentColor; border-radius: 50%; }
strong, .abstract { display: -webkit-box; -webkit-box-orient: vertical; -webkit-line-clamp: 3; overflow: hidden; }
strong { margin: 5cqw 0 3.5cqw; font-size: 5.3cqw; letter-spacing: .02em; line-height: 1.43; }
.abstract { font-size: 2.8cqw; color: var(--accent); margin: 0 0 3cqw; }
.paragraph { display: block; margin: 1.8cqw 0; white-space: pre-wrap; }
.heading { font-weight: 600; }
.stamp { display: block; margin-top: 6cqw; font-size: 4cqw; color: var(--accent); }
.contract strong { text-align: center; font-family: "Songti SC", STSong, SimSun, serif; font-weight: 700; }
.contract .byline { padding-bottom: 2.2cqw; border-bottom: 1px solid; }
.contract .paragraph { text-indent: 2em; }
.ledger .paragraph { margin: 0; padding: 1.4cqw 2cqw; border-top: 1px solid #0001; }
.ledger .paragraph:nth-child(even) { background: #fff; }
.ledger .abstract { border-left: .7cqw solid; padding-left: 2cqw; }
.article strong { color: var(--accent); font-size: 6cqw; }
.caption { font-size: 3.8cqw; line-height: 1.45; border-top: 1px solid #0001; padding: 2.4cqw 4cqw; gap: 2.8cqw; }
.caption .el-icon { flex: none; font-size: 5.5cqw; color: var(--accent); }
.caption span { min-width: 0; }
.caption b, small { display: block; white-space: nowrap; overflow: hidden; text-overflow: ellipsis; font-weight: 550; }
small { font-size: 2.8cqw; color: #6a7280; font-weight: 400; }
@container (max-width: 300px) {
  .caption b { font-size: max(10px, 4.4cqw); }
  .caption small { display: none; }
  strong { font-size: max(12px, 5.8cqw); }
  .article strong { font-size: max(12px, 6.6cqw); }
  .paragraph, .abstract { font-size: max(7px, 3.3cqw); }
}
</style>
