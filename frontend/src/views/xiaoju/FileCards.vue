<template>
  <div v-if="files?.length" class="files" :class="{ small, right }">
    <div v-for="file in files" :key="file.key" class="file-card" :class="{ 'is-img': isImageFile(file) && file.preview_url }">
      <button type="button" class="open-file" :aria-label="'预览 ' + file.filename" :title="'预览 ' + file.filename" @click="x.openPreview(file)">
        <span v-if="isImageFile(file) && file.preview_url" class="img-thumb">
          <img :src="file.preview_url" :alt="file.filename" />
        </span>
        <span v-else class="doc-icon" :class="fileType(file.filename)" aria-hidden="true">
          <svg width="29" height="34" viewBox="0 0 29 34" fill="none">
            <path d="M6 1h11l9 9v19a3 3 0 0 1-3 3H6a3 3 0 0 1-3-3V4a3 3 0 0 1 3-3Z" fill="currentColor" opacity=".12"/>
            <path d="M17 1v7a2 2 0 0 0 2 2h7Z" fill="currentColor" opacity=".5"/>
          </svg>
          <em>{{ fileType(file.filename).slice(0, 4) }}</em>
        </span>
        <span class="info"><b>{{ file.filename }}</b>
          <small>{{ file.source === 'upload' ? '已上传' : file.source === 'business' ? '业务原件' : '工作文件' }}<template v-if="file.size"> · {{ fileSize(file.size) }}</template><span> · 预览</span></small>
        </span>
      </button>
      <button type="button" class="get-file" :title="'下载 ' + file.filename" :aria-label="'下载 ' + file.filename" @click="x.downloadFile(file)">
        <el-icon :size="17"><Download /></el-icon>
      </button>
    </div>
  </div>
</template>

<script setup>
import { inject } from 'vue'
import { Download } from '@element-plus/icons-vue'
import { fileType, fileSize, isImageFile } from '@/composables/useXiaojuFiles'
defineProps({ files: Array, small: Boolean, right: Boolean })
const x = inject('xiaoju')
</script>

<style scoped>
.files { display: flex; flex-wrap: wrap; gap: 9px; margin-top: 13px; max-width: 100%; }
.right { justify-content: flex-end; }
.file-card { display: flex; align-items: center; max-width: 100%; width: min(308px, 100%); min-width: 0; padding-right: 8px; background: white; border: 1px solid var(--jc-line); border-radius: 13px; box-shadow: 0 1px 2px #17275205; }
.file-card:hover, .file-card:focus-within { border-color: #9caed4; box-shadow: 0 2px 8px #1727520a; }
button { display: flex; align-items: center; color: inherit; border: 0; background: none; cursor: pointer; font: inherit; }
.open-file { flex: 1; gap: 11px; min-width: 0; padding: 12px; text-align: left; }
.get-file { flex-shrink: 0; justify-content: center; width: 32px; height: 32px; color: var(--jc-ink-3); border-radius: 8px; }
.get-file:hover { background: #eef2fa; color: var(--jc-brand); }
.doc-icon { position: relative; display: grid; align-items: center; justify-items: center; flex-shrink: 0; color: #47659d; }
.img-thumb {
  flex-shrink: 0;
  width: 46px;
  height: 46px;
  border-radius: 8px;
  overflow: hidden;
  border: 1px solid var(--jc-line-2);
  background: var(--jc-surface-2);
}
.img-thumb img {
  width: 100%;
  height: 100%;
  object-fit: cover;
  display: block;
}
.doc-icon em { position: absolute; top: 15px; padding: 2px 3px; color: white; background: #47659d; border-radius: 3px; font: 700 9px/1.1 system-ui; }
.doc-icon:is(.XLSX,.XLS,.CSV,.TSV) { color: #21815c; }
.doc-icon:is(.XLSX,.XLS,.CSV,.TSV) em { background: #21815c; }
.doc-icon:is(.PPTX,.PDF) { color: #c5533d; }
.doc-icon:is(.PPTX,.PDF) em { background: #c5533d; }
.info { min-width: 0; flex: 1; display: grid; gap: 5px; }
.info b,.info small { white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
.info b { color: var(--jc-ink); font-size: 13px; font-weight: 550; }
.info small { font-size: 11px; color: var(--jc-ink-3); }
.info small span { color: var(--jc-brand); }
.small .file-card { width: 100%; }
.small .open-file { padding: 10px; }
</style>
