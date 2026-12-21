<template>
  <JcLogo :size="size" :with-text="size >= 32" aria-hidden="true" />
</template>

<script setup>
import JcLogo from '@/components/JcLogo.vue'
defineProps({ size: { type: Number, default: 20 } })
</script>
