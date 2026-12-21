<template>
  <span class="jc-logo" :class="{ inverse }">
    <span class="artwork" :style="{ height: size + 'px', width: (size * (withText ? 600 / 303 : 600 / 229)) + 'px' }">
      <img :src="brand" alt="聚成" width="600" height="303" decoding="async" draggable="false" />
    </span>
  </span>
</template>

<script setup>
import brand from '@/assets/jucheng-brand.png'

defineProps({
  size: { type: Number, default: 36 },
  withText: { type: Boolean, default: true },
  inverse: Boolean,
})
</script>

<style scoped>
.jc-logo { display: inline-flex; width: fit-content; flex: none; vertical-align: middle; }
.artwork { display: block; overflow: hidden; }
.artwork img { display: block; width: 100%; height: auto; }
.inverse { padding: 9px 14px; border-radius: 10px; background: #fff; }
</style>
