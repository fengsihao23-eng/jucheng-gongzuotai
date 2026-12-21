<template>
  <router-view :key="$route.name === 'xiaoju' ? auth.profile?.permission_revision : undefined" />
  <RecordDeletionOutlet />
</template>

<script setup>
import { useAuth } from '@/store/auth'
import { usePermissionRefresh } from '@/composables/usePermissionRefresh'
import RecordDeletionOutlet from '@/components/records/RecordDeletionOutlet.vue'
const auth = useAuth()
usePermissionRefresh()
</script>
