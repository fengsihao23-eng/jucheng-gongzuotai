<template>
  <section v-if="items.length" class="web-sources" aria-label="公开资料来源">
    <header>
      <strong>资料来源 <span>{{ items.length }}</span></strong>
      <button v-if="items.length > 2 || items.some(item => item.snippet)" type="button"
        :aria-expanded="expanded" @click="expanded = !expanded">
        {{ expanded ? '收起' : items.length > 2 ? '查看全部' : '查看摘要' }}
        <el-icon><component :is="expanded ? ArrowUp : ArrowDown" /></el-icon>
      </button>
    </header>
    <a v-for="item in expanded ? items : items.slice(0, 2)" :key="item.url"
      :href="item.url" target="_blank" rel="noopener noreferrer" referrerpolicy="no-referrer"
      :title="item.title + ' · ' + item.host">
      <span class="num">{{ item.number }}</span>
      <div>
        <b>{{ item.title }}</b>
        <small>{{ item.host }}<template v-if="item.source && item.source !== item.host"> · {{ item.source }}</template><template v-if="item.date"> · {{ item.date }}</template></small>
        <p v-if="expanded && item.snippet">{{ item.snippet }}</p>
      </div>
      <el-icon aria-hidden="true"><TopRight /></el-icon>
    </a>
  </section>
</template>

<script setup>
import { computed, ref } from 'vue'
import { ArrowDown, ArrowUp, TopRight } from '@element-plus/icons-vue'
import { webSources } from './webSources'

const props = defineProps({ sources: Array })
const expanded = ref(false)
const items = computed(() => webSources(props.sources))
</script>

<style scoped>
.web-sources {
  margin-top: 16px; overflow: hidden; border: 1px solid var(--jc-line); border-radius: 12px;
  color: var(--jc-ink); background: var(--jc-surface); font-size: 13px; line-height: 1.5;
}
header, button { display: flex; align-items: center; justify-content: space-between; gap: 6px; }
header { padding: 5px 13px; min-height: 35px; background: var(--jc-surface-2); }
strong { font-weight: 550; }
strong span, small { color: var(--jc-ink-3); font-weight: 400; font-size: 12px; }
button { padding: 4px 0 4px 8px; color: var(--jc-brand); background: transparent; border: 0; font: inherit; font-size: 12px; cursor: pointer; }
a {
  display: grid; grid-template-columns: auto minmax(0,1fr) 15px; align-items: start; gap: 9px;
  padding: 10px 13px; color: inherit; text-decoration: none; overflow-wrap: anywhere;
  border-top: 1px solid var(--jc-line-2);
}
a:hover, a:focus-visible { color: var(--jc-brand); background: #f5f8fd; }
a:focus-visible, button:focus-visible { outline: 2px solid var(--jc-brand); outline-offset: -2px; }
.num { min-width: 20px; padding: 0 4px; font-size: 12px; line-height: 20px; text-align: center; background: #eaf0fa; color: var(--jc-brand); border-radius: 6px; }
a .el-icon { margin-top: 3px; color: var(--jc-ink-3); }
b { display: block; font-weight: 550; }
small { display: block; margin-top: 3px; }
p { margin: 6px 0 0; font-size: 12px; color: var(--jc-ink-2); }
</style>
