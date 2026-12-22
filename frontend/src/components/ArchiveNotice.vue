<template>
  <p class="archive-notice">
    <el-icon aria-hidden="true"><Lock /></el-icon>
    <span>员工登记表等个人档案请在人事模块处理，<span class="phrase">勿作为共享知识上传。</span></span>
  </p>
</template>

<script setup>
import { Lock } from '@element-plus/icons-vue'
</script>

<style scoped>
.archive-notice {
  display: flex; align-items: flex-start; gap: 6px; margin: 0; color: #58667c;
  font-size: 12px; font-weight: 400; line-height: 1.65;
}
.phrase { white-space: nowrap; }
.el-icon { flex: none; margin-top: 2px; font-size: 15px; }
</style>
