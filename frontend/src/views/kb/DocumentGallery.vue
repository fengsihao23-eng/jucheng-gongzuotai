<template>
  <div class="gallery">
    <template v-if="mode === 'flow' && current">
      <div ref="stage" class="stage" role="group" aria-label="文档画廊" :class="{ dragging }"
        @pointerdown="down" @pointermove="move" @lostpointercapture="release" @pointercancel="release"
        @pointerup="release" @click.capture="guardClick" @wheel="wheel"
        @keydown.left.prevent="go(index - 1, true)" @keydown.right.prevent="go(index + 1, true)"
        @keydown.home.prevent="go(0, true)" @keydown.end.prevent="go(docs.length - 1, true)">
        <button v-for="item in windowed" :key="item.doc.id" v-record-delete="removal(item.doc)"
          type="button" class="cover" :class="{ focused: !item.delta }"
          :style="pose(item.delta)" :tabindex="item.delta ? -1 : 0" :aria-current="!item.delta"
          :aria-label="(item.delta ? '聚焦 ' : '阅读 ') + item.doc.title" :title="item.doc.title"
          @click="item.delta ? go(item.position, true) : emit('open', item.doc.id)">
          <DocumentCover :doc="item.doc" />
        </button>
      </div>
      <div class="controls">
        <button type="button" aria-label="上一篇" :disabled="index === 0" @click="go(index - 1)"><el-icon><ArrowLeft /></el-icon></button>
        <div class="selected" aria-live="polite" aria-atomic="true">
          <button type="button" :title="current.title" @click="emit('open', current.id)">{{ current.title }}</button>
          <small>{{ index + 1 }} / {{ docs.length }} <span>{{ current.department_name }} · {{ current.category }}</span></small>
        </div>
        <button type="button" aria-label="下一篇" :disabled="index === docs.length - 1" @click="go(index + 1)"><el-icon><ArrowRight /></el-icon></button>
      </div>
    </template>

    <template v-else-if="mode === 'strip'">
      <div class="strip-tools">
        <strong>{{ groups.length }} 组 · {{ docs.length }} 篇</strong>
        <button type="button" aria-label="向左浏览" @click="shift(-1)"><el-icon><ArrowLeft /></el-icon></button>
        <button type="button" aria-label="向右浏览" @click="shift(1)"><el-icon><ArrowRight /></el-icon></button>
      </div>
      <div ref="strip" class="strip" tabindex="0" aria-label="按部门及分类分组" role="group"
        @pointerdown="down" @pointermove="move" @lostpointercapture="release" @pointercancel="release"
        @pointerup="release" @click.capture="guardClick" @wheel="wheel"
        @keydown.left.prevent="shift(-1)" @keydown.right.prevent="shift(1)">
        <div v-for="(group, i) in groups" :key="group.key" class="stack">
          <div class="row">
            <button v-for="doc in group.items.slice(0, 9)" :key="doc.id" v-record-delete="removal(doc)"
              type="button" class="cover" :aria-label="'阅读 ' + doc.title" :title="doc.title" @click="emit('open', doc.id)">
              <DocumentCover :doc="doc" />
            </button>
          </div>
          <button class="group-name" type="button" :title="group.name" @click="emit('group', group.items[0])">
            <i :style="{ background: groupColor(i) }" /><span>{{ group.name }}</span><em>{{ group.items.length }}</em>
            <el-icon><ArrowRight /></el-icon>
          </button>
        </div>
      </div>
    </template>

    <template v-else>
      <div class="grid">
        <button v-for="doc in docs.slice(0, limit)" :key="doc.id" v-record-delete="removal(doc)"
          class="cover" type="button" :title="doc.title" :aria-label="'阅读 ' + doc.title" @click="emit('open', doc.id)">
          <DocumentCover :doc="doc" />
        </button>
      </div>
      <button v-if="docs.length > limit" type="button" class="more" @click="limit += 60">再显示 {{ Math.min(docs.length - limit, 60) }} 篇</button>
    </template>
  </div>
</template>

<script setup>
import { computed, nextTick, ref, watch } from 'vue'
import { ArrowLeft, ArrowRight } from '@element-plus/icons-vue'
import DocumentCover from './DocumentCover.vue'
import { grouped, groupColor } from './library'

const props = defineProps({ docs: { type: Array, required: true }, mode: String, removal: Function, departmentLabel: Function })
const emit = defineEmits(['open', 'group'])
const stage = ref(), strip = ref(), limit = ref(60)
const selected = ref(null)
const index = computed(() => {
  const i = props.docs.findIndex(d => d.id === selected.value)
  return i < 0 ? Math.min(2, Math.floor(props.docs.length / 2)) : i
})
const current = computed(() => props.docs[index.value])
const groups = computed(() => Array.from(grouped(props.docs, d => JSON.stringify([d.department_code, d.category])), ([key, items]) =>
  ({ key, items, name: [props.departmentLabel(items[0].department_code) || items[0].department_name, items[0].category].filter(Boolean).join(' · ') })))
const windowed = computed(() => {
  const first = Math.max(0, index.value - 7)
  return props.docs.slice(first, index.value + 8).map((doc, i) => ({ doc, position: first + i, delta: first + i - index.value }))
})
watch(() => props.docs, () => { limit.value = 60; if (strip.value) strip.value.scrollLeft = 0 })

function go(i, focus = false) {
  selected.value = props.docs[Math.max(0, Math.min(props.docs.length - 1, i))]?.id
  if (focus) nextTick(() => stage.value?.querySelector('.focused')?.focus({ preventScroll: true }))
}
function shift(direction) {
  strip.value?.scrollBy({ left: direction * strip.value.clientWidth * .75,
    behavior: matchMedia('(prefers-reduced-motion: reduce)').matches ? 'instant' : 'smooth' })
}
function pose(delta) {
  const x = Math.sign(delta) * ((delta > 0 ? 55 : 46) + Math.abs(delta) * 33)
  return { zIndex: delta ? 10 + delta : 20,
    transform: 'translateX(' + x + '%) perspective(840px) rotateY(' + (delta ? 52 : 0) + 'deg) scale(' + (delta ? .85 : 1) + ')' }
}

let pointer, moved, lastWheel = 0, wheelSum = 0
const dragging = ref(false)
function down(e) {
  if (!e.isPrimary || e.button !== 0) return
  moved = false
  pointer = { id: e.pointerId, x: e.clientX, i: index.value, start: strip.value?.scrollLeft || 0 }
}
function move(e) {
  if (pointer?.id !== e.pointerId) return
  const dx = pointer.x - e.clientX
  if (!dragging.value && Math.abs(dx) < 7) return
  if (!dragging.value) {
    moved = dragging.value = true
    e.currentTarget.setPointerCapture(e.pointerId)
  }
  if (strip.value) strip.value.scrollLeft = pointer.start + dx
  else go(pointer.i + Math.round(dx / Math.max(65, Math.min(128, stage.value.clientWidth / 5))))
}
function release(e) {
  if (e.pointerId !== pointer?.id) return
  pointer = null
  dragging.value = false
}
function guardClick(e) {
  if (!moved || e.detail === 0) return
  e.preventDefault()
  e.stopPropagation()
  moved = false
}
function wheel(e) {
  if (e.ctrlKey || e.metaKey) return
  const delta = (Math.abs(e.deltaX) > Math.abs(e.deltaY) ? e.deltaX : e.deltaY) * (e.deltaMode === 1 ? 16 : 1)
  if (!delta) return
  if (strip.value) {
    const rail = strip.value
    const next = Math.min(rail.scrollWidth - rail.clientWidth, Math.max(0, rail.scrollLeft + delta))
    if (next !== rail.scrollLeft) { e.preventDefault(); rail.scrollLeft = next }
    return
  }
  const target = index.value + Math.sign(delta)
  if (!props.docs[target]) return
  e.preventDefault()
  const now = performance.now()
  if (now - lastWheel < 145) return
  wheelSum = Math.sign(wheelSum) === Math.sign(delta) ? wheelSum + delta : delta
  if (Math.abs(wheelSum) < 18) return
  lastWheel = now
  wheelSum = 0
  go(target)
}
</script>

<style scoped>
.gallery { container-type: inline-size; min-width: 0; }
button {
  display: block; border: none; background: transparent; padding: 0; font: inherit; cursor: pointer; color: inherit;
  -webkit-tap-highlight-color: transparent;
}
button:focus-visible, .strip:focus-visible { outline: 2px solid #3868d8; outline-offset: 3px; }
.stage, .strip { position: relative; touch-action: pan-y pinch-zoom; cursor: grab; user-select: none; -webkit-user-select: none; }
.stage { display: grid; overflow: clip; place-items: center; isolation: isolate; padding: 50px 0 42px; }
.stage.dragging, .stage.dragging .cover { cursor: grabbing; }
.cover {
  border-radius: 10px; box-shadow: 0 2px 5px #1b25340c, 0 10px 22px -9px #27345035;
  transition: transform .35s cubic-bezier(.22,.79,.31,1), box-shadow .24s;
}
.stage .cover { grid-area: 1/1; width: clamp(248px, min(36cqw, 53vh), 446px); aspect-ratio: 1.22; }
.stage .cover.focused { box-shadow: 0 2px 6px #29354d19, 0 24px 35px -18px #22304c44; }
.stage .cover:not(.focused):hover { box-shadow: 0 0 0 2px #7798d9, 0 12px 20px -10px #22304c42; }
.controls, .strip-tools, .group-name { display: flex; align-items: center; justify-content: center; gap: 12px; }
.controls { padding: 0 20px 22px; }
.controls > button, .strip-tools button {
  width: 33px; height: 33px; flex: none; display: grid; place-items: center; color: #394555;
  background: #fff; border-radius: 50%; box-shadow: 0 1px 3px #292f461a; border: 1px solid #0001;
}
.controls > button:hover:not(:disabled), .strip-tools button:hover { color: #21499c; background: #edf2fc; }
button:disabled { opacity: .46; cursor: default; }
.selected { min-width: 0; width: min(370px, 70%); text-align: center; }
.selected button, .selected small { width: 100%; white-space: nowrap; text-overflow: ellipsis; overflow: hidden; line-height: 1.6; }
.selected button { font-weight: 600; font-size: 15px; }
.selected button:hover { color: #244aa5; }
.selected small { display: block; font-size: 12px; color: #627083; margin-top: 2px; }
.selected small span { margin-left: 10px; }
.strip-tools { padding: 20px 22px 0; gap: 8px; }
.strip-tools strong { margin-right: auto; font-size: 13px; font-weight: 500; }
.strip { display: flex; overflow-x: auto; padding: 40px 10px 26px; gap: 6px; scrollbar-width: thin; }
.stack { flex: none; display: grid; grid-template-columns: min-content; place-items: center; }
.row { display: flex; align-items: center; padding-right: 12px; isolation: isolate; }
.row .cover { width: 186px; height: 161px; margin-right: -128px; transform: perspective(550px) rotateY(47deg); }
.row .cover:last-child { margin-right: -20px; }
.row .cover:hover, .row .cover:focus-visible { z-index: 1; transform: translateY(-13px) scale(1.09); }
.group-name { gap: 7px; max-width: 100%; min-width: 0; padding: 7px 10px; margin-top: 28px; border-radius: 20px; font-size: 13px; }
.group-name span { overflow: hidden; text-overflow: ellipsis; white-space: nowrap; min-width: 0; }
.group-name i { flex: none; height: 8px; width: 8px; border-radius: 50%; }
.group-name em { color: #647187; font-style: normal; }
.group-name:hover, .more:hover { background: #fff; color: var(--jc-brand); }
.grid { display: grid; grid-template-columns: repeat(auto-fill, minmax(min(205px,100%),1fr)); gap: 18px; padding: 24px; }
.grid .cover { width: 100%; aspect-ratio: 1.26; min-width: 0; }
.grid .cover:hover { transform: translateY(-4px); box-shadow: 0 2px 7px #20325726, 0 14px 26px -10px #22304c38; }
.more { font-size: 13px; margin: 0 auto 16px; padding: 8px 18px; border-radius: 20px; color: #244aa5; }
@container (max-width: 680px) {
  .stage .cover { width: min(69cqw, 294px); aspect-ratio: .97; }
  .stage { padding: 36px 0 28px; }
  .controls { gap: 7px; padding: 0 12px 18px; }
  .controls > button, .strip-tools button { width: 40px; height: 40px; }
  .selected button { font-size: 14px; }
  .grid { padding: 14px; gap: 12px; grid-template-columns: repeat(2,minmax(0,1fr)); }
  .grid .cover { aspect-ratio: .94; border-radius: 7px; }
}
@media (prefers-reduced-motion: reduce) { .cover { transition: none; } }
</style>
