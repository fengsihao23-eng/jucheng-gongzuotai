<template>
  <section ref="root" class="office" aria-label="Office 原版式预览" :aria-busy="loading" @keydown="onKey">
    <div class="controls">
      <span class="kind"><el-icon><component :is="slides ? DataBoard : Document" /></el-icon>{{ slides ? '幻灯片' : 'Word' }}</span>
      <button type="button" class="fit" :aria-pressed="fitWidth" @click="setFit(!fitWidth)" :title="fitWidth ? '显示整页' : '适合宽度'">
        <el-icon><component :is="fitWidth ? FullScreen : ScaleToOriginal" /></el-icon>{{ fitWidth ? '整页' : '适宽' }}
      </button>
      <button type="button" title="缩小" aria-label="缩小" :disabled="zoom <= 50" @click="scale(-25)"><el-icon><Minus /></el-icon></button>
      <button type="button" class="percent" title="重置缩放" @click="zoom = 100">{{ zoom }}%</button>
      <button type="button" title="放大" aria-label="放大" :disabled="zoom >= 400" @click="scale(25)"><el-icon><Plus /></el-icon></button>
      <button v-if="page.text" type="button" :title="page.text_clipped ? '复制已提取的本页文字' : '复制本页文字'" aria-label="复制本页文字" @click="x.copy(page.text)"><el-icon><CopyDocument /></el-icon></button>
      <button v-if="page.pages > 1" type="button" :aria-pressed="showThumbs" title="缩略图" aria-label="缩略图" @click="showThumbs = !showThumbs"><el-icon><Grid /></el-icon></button>
    </div>
    <div class="canvas">
      <div ref="scroll" class="scroll-page" :class="{ movable: zoom > 100, dragging }" tabindex="0" aria-label="文档页面，方向键翻页"
        @pointerdown="beginPan" @pointermove="pan" @lostpointercapture="dragging = false">
        <img :src="url(page.image)" :style="{ width: imageWidth + 'px' }" draggable="false"
          :alt="filename + ' 第 ' + page.page + ' 页'" />
      </div>
      <div v-if="loading" class="switching" role="status"><el-icon class="is-loading"><Loading /></el-icon> 正在翻页</div>
    </div>
    <nav v-if="showThumbs && thumbs.length" class="strip" aria-label="页面缩略图">
      <button v-for="thumb in thumbs" :key="thumb.page" type="button" :class="{ portrait: !slides }"
        :aria-current="thumb.page === page.page ? 'page' : undefined" :aria-label="'转到第 ' + thumb.page + ' 页'"
        :disabled="loading" @click="go(thumb.page)">
        <img :src="url(thumb.image)" alt="" /><span>{{ thumb.page }}</span>
      </button>
    </nav>
    <footer>
      <div class="counter">
        <button type="button" aria-label="上一页" :disabled="loading || page.page === 1" @click="go(page.page - 1)"><el-icon><ArrowLeft /></el-icon></button>
        <input :value="page.page" type="text" inputmode="numeric" aria-label="页码" :disabled="loading" @focus="$event.target.select()" @keydown.enter.prevent="$event.target.blur()" @change="jump" />
        <span>/ {{ page.pages }}</span>
        <button type="button" aria-label="下一页" :disabled="loading || !page.more" @click="go(page.page + 1)"><el-icon><ArrowRight /></el-icon></button>
      </div>
      <button v-if="page.text" type="button" class="extract" :disabled="loading || x.busy" @click="emit('ask', false)">提取要点</button>
      <button type="button" class="ask" :disabled="loading || x.busy" @click="emit('ask', true)">问小聚<el-icon><TopRight /></el-icon></button>
    </footer>
  </section>
</template>

<script setup>
import { computed, inject, nextTick, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import { ArrowLeft, ArrowRight, CopyDocument, DataBoard, Document, FullScreen, Grid, Loading, Minus, Plus, ScaleToOriginal, TopRight } from '@element-plus/icons-vue'

const props = defineProps({ page: { type: Object, required: true }, filename: String, loading: Boolean, thumbs: Array })
const emit = defineEmits(['turn', 'ask'])
const x = inject('xiaoju')
const root = ref(), scroll = ref(), showThumbs = ref(true), fitWidth = ref(false)
const zoom = ref(100), area = ref({ width: 0, height: 0 }), dragging = ref(false)
const url = image => 'data:image/jpeg;base64,' + image
const slides = computed(() => props.page.kind === 'slides')
const imageWidth = computed(() => {
  const { width, height } = area.value
  const fit = fitWidth.value ? width : Math.min(width, height * props.page.width / props.page.height)
  return Math.max(1, Math.floor(fit * zoom.value / 100))
})
let observer, origin
function measure() {
  const el = scroll.value
  if (el) area.value = { width: Math.max(1, el.clientWidth - 24), height: Math.max(1, el.clientHeight - 24) }
}
function go(n) {
  if (props.loading || n === props.page.page || n < 1 || n > props.page.pages) return
  emit('turn', n)
}
function jump(e) {
  const value = Number(e.target.value)
  e.target.value = props.page.page
  if (Number.isInteger(value)) go(Math.max(1, Math.min(props.page.pages, value)))
}
function setFit(wide) {
  fitWidth.value = wide
  zoom.value = 100
  scroll.value?.scrollTo(0, 0)
}
async function scale(delta) {
  const el = scroll.value
  const before = imageWidth.value
  const xCenter = (el.scrollLeft + el.clientWidth / 2) / el.scrollWidth
  const yCenter = (el.scrollTop + el.clientHeight / 2) / el.scrollHeight
  zoom.value = Math.min(400, Math.max(50, zoom.value + delta))
  await nextTick()
  if (before !== imageWidth.value) el.scrollTo(xCenter * el.scrollWidth - el.clientWidth / 2, yCenter * el.scrollHeight - el.clientHeight / 2)
}
function beginPan(e) {
  if (e.pointerType !== 'mouse' || e.button !== 0 || zoom.value <= 100 && !fitWidth.value) return
  const el = scroll.value
  origin = { x: e.clientX + el.scrollLeft, y: e.clientY + el.scrollTop }
  el.setPointerCapture(e.pointerId)
  dragging.value = true
}
function pan(e) {
  if (dragging.value) scroll.value.scrollTo(origin.x - e.clientX, origin.y - e.clientY)
}
function onKey(e) {
  if (e.target.tagName === 'INPUT' || e.metaKey || e.ctrlKey || e.altKey) return
  if (['ArrowRight', 'PageDown'].includes(e.key)) go(props.page.page + 1)
  else if (['ArrowLeft', 'PageUp'].includes(e.key)) go(props.page.page - 1)
  else if (e.key === 'Home') go(1)
  else if (e.key === 'End') go(props.page.pages)
  else if (e.key === '+' || e.key === '=') scale(25)
  else if (e.key === '-') scale(-25)
  else return
  e.preventDefault()
}
function centerThumb() {
  root.value?.querySelector('[aria-current="page"]')?.scrollIntoView({ inline: 'nearest', block: 'nearest' })
}
watch(() => props.page.page, () => {
  scroll.value?.scrollTo(0, 0)
  centerThumb()
}, { flush: 'post' })
watch(showThumbs, centerThumb, { flush: 'post' })
onMounted(() => {
  measure()
  observer = new ResizeObserver(measure)
  observer.observe(scroll.value)
  scroll.value.focus({ preventScroll: true })
  centerThumb()
})
onBeforeUnmount(() => observer?.disconnect())
</script>

<style scoped>
.office { flex: 1; min-height: 0; display: flex; flex-direction: column; background: #edf0f4; container-type: inline-size; }
.controls,footer,.counter,.strip,button,.kind { display: flex; align-items: center; }
.controls,footer { flex: none; background: white; padding: 6px 12px; color: #4c5d75; gap: 4px; border-bottom: 1px solid #e3e6ec; font-size: 12px; }
.kind { gap: 6px; margin-right: auto; font-weight: 550; white-space: nowrap; }
button { background: none; font: inherit; color: inherit; border: 0; border-radius: 7px; cursor: pointer; height: 32px; min-width: 30px; gap: 4px; padding: 0 7px; justify-content: center; }
button:disabled { opacity: .45; cursor: default; }
button:not(:disabled):hover,button[aria-pressed=true] { color: var(--jc-brand); background: #eef3fb; }
.percent { min-width: 46px; font-variant-numeric: tabular-nums; }
.el-icon { font-size: 16px; }
.canvas { flex: 1; min-height: 0; position: relative; }
.scroll-page { position: absolute; inset: 0; overflow: auto; display: flex; padding: 12px; scrollbar-width: thin; overscroll-behavior: contain; }
.scroll-page:focus-visible { outline: 2px solid #b4c4de; outline-offset: -2px; }
.scroll-page img { margin: auto; flex: none; max-width: none; align-self: flex-start; background: white; box-shadow: 0 2px 9px #1c274324; user-select: none; }
.movable { cursor: grab; }
.dragging { cursor: grabbing; }
.switching { position: absolute; bottom: 20px; left: 50%; transform: translateX(-50%); display: flex; align-items: center; gap: 6px; padding: 7px 13px; background: #1c2536db; border-radius: 16px; font-size: 12px; color: white; pointer-events: none; }
.strip { flex: none; gap: 8px; border-top: 1px solid #dde3eb; background: #f6f8fb; overflow-x: auto; padding: 8px 10px; scrollbar-width: thin; }
.strip button { flex: none; width: 94px; height: 58px; padding: 2px; border: 1px solid #cfd7e4; border-radius: 5px; position: relative; background: white; }
.strip button:first-child { margin-left: auto; }
.strip button:last-child { margin-right: auto; }
.strip button.portrait { width: 46px; }
.strip img { width: 100%; height: 100%; object-fit: contain; }
.strip button[aria-current=page] { border-color: var(--jc-brand); box-shadow: 0 0 0 1px var(--jc-brand); }
.strip span { position: absolute; left: 2px; bottom: 2px; padding: 0 4px; border-radius: 3px; background: #11223ecc; font: 11px/16px system-ui; color: #fff; }
footer { border-top: 1px solid #dfe4eb; padding-block: 9px max(9px,env(safe-area-inset-bottom)); }
.counter { gap: 5px; margin-right: auto; font-variant-numeric: tabular-nums; white-space: nowrap; }
.counter input { width: 40px; text-align: center; padding: 5px 2px; border: 1px solid #dce2eb; border-radius: 5px; font: inherit; }
footer .ask { background: var(--jc-brand); color: white; padding-inline: 12px; }
footer .ask:hover:not(:disabled) { color: white; background: #28488b; }
@container (max-width: 395px) {
  .controls,footer { padding-inline: 6px; gap: 1px; }
  .controls button,footer button { padding-inline: 5px; }
  .kind .el-icon { display: none; }
  .counter { gap: 2px; }
  .strip button { height: 48px; width: 80px; }
  .strip button.portrait { width: 38px; }
}
@container (max-width: 305px) { .extract,.kind { display: none; } }
@media(max-height: 550px) { .strip { display: none; } }
</style>
