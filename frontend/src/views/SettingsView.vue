<script setup lang="ts">
import { onMounted, ref } from 'vue'

import { listDropWorkers, type AuthStatus } from '../api/client'
import AccountSettings from '../components/AccountSettings.vue'
import NotificationHistory from '../components/NotificationHistory.vue'
import NotificationSettings from '../components/NotificationSettings.vue'
import StoreSettings from '../components/StoreSettings.vue'
import WorkerSettings from '../components/WorkerSettings.vue'

defineProps<{
  refreshToken: number
  auth: AuthStatus | null
}>()

const emit = defineEmits<{
  (event: 'open-run', runId: string): void
}>()

type TabId = 'notifications' | 'stores' | 'account' | 'workers'

const tabs = ref<{ id: TabId; label: string }[]>([
  { id: 'notifications', label: 'Notifications' },
  { id: 'stores', label: 'Store accounts' },
  { id: 'account', label: 'Sign-in' },
])
const tab = ref<TabId>('notifications')

onMounted(async () => {
  try {
    // They come from a config file most people don't have.
    if ((await listDropWorkers({ limit: 1 })).total) {
      tabs.value.push({ id: 'workers', label: 'Drop workers' })
    }
  } catch {
    // The other tabs don't depend on it.
  }
})
</script>

<template>
  <div class="view-stack settings-view">
    <div class="view-heading">
      <h1>Settings</h1>
    </div>

    <div class="settings-tabs">
      <button
        v-for="item in tabs"
        :key="item.id"
        type="button"
        :aria-pressed="tab === item.id"
        @click="tab = item.id"
      >
        {{ item.label }}
      </button>
    </div>

    <!-- All stay mounted so switching tabs keeps unsaved changes. -->
    <div v-show="tab === 'notifications'" class="view-stack">
      <NotificationSettings :refresh-token="refreshToken" />
      <NotificationHistory :refresh-token="refreshToken" @open-run="emit('open-run', $event)" />
    </div>
    <StoreSettings v-show="tab === 'stores'" :refresh-token="refreshToken" />
    <AccountSettings v-show="tab === 'account'" :auth="auth" />
    <WorkerSettings
      v-if="tabs.some((item) => item.id === 'workers')"
      v-show="tab === 'workers'"
      :refresh-token="refreshToken"
    />
  </div>
</template>
