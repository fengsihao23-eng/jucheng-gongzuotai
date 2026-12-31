<template>
  <router-view v-if="$route.meta.public || auth.profile" :key="$route.meta.public ? undefined : accountKey" />
  <RecordDeletionOutlet />
</template>

<script setup>
import { computed } from 'vue'
import { useRoute } from 'vue-router'
import { useAuth } from '@/store/auth'
import { usePermissionRefresh } from '@/composables/usePermissionRefresh'
import RecordDeletionOutlet from '@/components/records/RecordDeletionOutlet.vue'
const auth = useAuth()
const route = useRoute()
const accountKey = computed(() => [
  auth.sessionEpoch, auth.profile?.id,
  ['xiaoju', 'imports', 'kb', 'hr', 'board-screen'].includes(route.name) ? auth.profile?.permission_revision : '',
].join('/'))
usePermissionRefresh()
</script>
