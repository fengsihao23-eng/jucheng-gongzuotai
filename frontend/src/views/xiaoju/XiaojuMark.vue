<template>
  <span class="jc-logo" :style="{ width: (size * 2) + 'px' }" aria-hidden="true">
    <img :src="brand" alt="" width="600" height="303" decoding="async" draggable="false" />
  </span>
</template>

<script setup>
import brand from '@/assets/jucheng-brand.png'

defineProps({ size: { type: Number, default: 20 } })
</script>

<style scoped>
.jc-logo {
  display: inline-flex;
  flex: none;
  aspect-ratio: 1;
  align-self: center;
  vertical-align: middle;
}
.jc-logo img {
  display: block;
  width: 100%;
  height: 100%;
  object-fit: contain;
}
</style>
