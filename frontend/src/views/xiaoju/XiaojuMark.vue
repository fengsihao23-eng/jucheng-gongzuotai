<!-- 小聚标识：四点汇聚成星，取「聚」意。 -->
<template>
  <svg :width="size" :height="size" viewBox="0 0 24 24" aria-hidden="true">
    <g fill="currentColor">
      <path v-for="i in 4" :key="i" :transform="'rotate(' + (i-1) * 90 + ' 12 12)'"
        d="M12 2.8a1.7 1.7 0 0 1 3.35-.42c.7 3.11-.7 5.96-3.35 8.65C9.4 8.7 8 5.94 8.62 2.6A1.72 1.72 0 0 1 12 2.8Z" />
    </g>
  </svg>
</template>

<script setup>
defineProps({ size: { type: Number, default: 20 } })
</script>
