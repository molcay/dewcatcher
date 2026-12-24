<script setup lang="ts">
import { computed, onMounted, ref, watch } from 'vue'

import {
  listAuthSessions,
  listStores,
  startRun,
  startStoreLogin,
  updateStore,
  type AuthSession,
  type Store,
} from '../api/client'
import ClaimSchedule from '../components/ClaimSchedule.vue'
import UiIcon from '../components/UiIcon.vue'
import { useToasts } from '../composables/useToasts'
import { formatDateTime, formatRelative } from '../lib/format'

const props = defineProps<{
  refreshToken: number
}>()

const emit = defineEmits<{
  (event: 'open-login', session: AuthSession): void
  (event: 'open-run', runId: string): void
}>()

const { push } = useToasts()

const stores = ref<Store[]>([])
const activeSessions = ref<AuthSession[]>([])
const loading = ref(true)
const refreshing = ref(false)
const error = ref<string | null>(null)
const busyKey = ref<string | null>(null)

const activeSessionByStore = computed(
  () => new Map(activeSessions.value.map((session) => [session.store_id, session])),
)
const enabledCount = computed(() => stores.value.filter((store) => store.enabled).length)
const authCount = computed(() => stores.value.filter((store) => store.needs_auth).length)

function replaceStore(updated: Store): void {
  const index = stores.value.findIndex((store) => store.id === updated.id)
  if (index >= 0) stores.value[index] = updated
}

async function load(silent = false): Promise<void> {
  if (silent) refreshing.value = true
  else loading.value = true
  error.value = null
  try {
    const [storeList, sessionPage] = await Promise.all([
      listStores(),
      listAuthSessions({ status: 'active', limit: 200 }),
    ])
    stores.value = storeList
    activeSessions.value = sessionPage.items
  } catch (err) {
    error.value = err instanceof Error ? err.message : String(err)
  } finally {
    loading.value = false
    refreshing.value = false
  }
}

async function toggleEnabled(store: Store): Promise<void> {
  const key = `enable:${store.id}`
  if (busyKey.value) return
  busyKey.value = key
  try {
    const updated = await updateStore(store.id, { enabled: !store.enabled })
    replaceStore(updated)
    push(`${updated.display_name} ${updated.enabled ? 'enabled' : 'disabled'}.`, 'success', 3000)
  } catch (err) {
    push(err instanceof Error ? err.message : String(err), 'error')
  } finally {
    busyKey.value = null
  }
}

async function run(key: string, storeIds?: string[]): Promise<void> {
  if (busyKey.value) return
  busyKey.value = key
  try {
    const started = await startRun(storeIds)
    emit('open-run', started.id)
  } catch (err) {
    push(err instanceof Error ? err.message : String(err), 'error')
  } finally {
    busyKey.value = null
  }
}

async function loginStore(store: Store): Promise<void> {
  if (busyKey.value) return
  const existing = activeSessionByStore.value.get(store.id)
  if (existing) {
    emit('open-login', existing)
    return
  }
  const key = `login:${store.id}`
  busyKey.value = key
  try {
    const session = await startStoreLogin(store.id)
    push(`Login desktop ready for ${store.display_name}.`, 'success', 3000)
    emit('open-login', session)
  } catch (err) {
    push(err instanceof Error ? err.message : String(err), 'error')
  } finally {
    busyKey.value = null
  }
}

watch(
  () => props.refreshToken,
  () => {
    void load(true)
  },
)

onMounted(() => {
  void load()
})
</script>

<template>
  <div class="view-stack">
    <div class="view-heading">
      <div>
        <h1>Stores</h1>
        <p class="view-subtitle">
          Turn on the stores you use. They run one after another on the schedule below.
        </p>
        <p class="view-subtitle">
          Most stores don’t allow automated claiming. They could ban your account, and you could lose
          the games in it.
        </p>
      </div>
      <div class="heading-actions">
        <button class="button subtle" type="button" :disabled="refreshing" @click="load(true)">
          {{ refreshing ? 'Refreshing…' : 'Refresh' }}
        </button>
        <button
          class="button primary"
          type="button"
          :disabled="busyKey !== null || enabledCount === 0"
          @click="run('run-all')"
        >
          <span v-if="busyKey === 'run-all'" class="spinner" />
          Run enabled stores now
        </button>
      </div>
    </div>

    <ClaimSchedule :refresh-token="refreshToken" />

    <div class="summary-strip">
      <span class="summary-chip"><strong>{{ enabledCount }}</strong> of {{ stores.length }} enabled</span>
      <span class="summary-chip" :class="{ warn: authCount > 0 }">
        <strong>{{ authCount }}</strong> need{{ authCount === 1 ? 's' : '' }} login
      </span>
      <span class="summary-chip"><strong>{{ activeSessions.length }}</strong> open login{{ activeSessions.length === 1 ? '' : 's' }}</span>
    </div>

    <div v-if="error" class="error-banner">
      <UiIcon name="alert" :size="17" />
      <span>{{ error }}</span>
      <button class="button subtle small" type="button" @click="load()">Retry</button>
    </div>

    <div class="panel table-panel">
      <div v-if="loading" class="loading-row">
        <span class="spinner" /> Loading stores…
      </div>
      <div v-else class="table-scroll">
        <table class="data-table store-table">
          <thead>
            <tr>
              <th>Store</th>
              <th>Enabled</th>
              <th>Status</th>
              <th>Last run</th>
              <th class="align-right">Actions</th>
            </tr>
          </thead>
          <tbody>
            <tr v-for="store in stores" :key="store.id" :class="{ 'needs-auth-row': store.needs_auth }">
              <td>
                <div class="cell-title" :title="store.id">{{ store.display_name }}</div>
              </td>
              <td>
                <button
                  class="switch"
                  :class="{ on: store.enabled }"
                  type="button"
                  role="switch"
                  :aria-checked="store.enabled"
                  :aria-label="`Enable ${store.display_name}`"
                  :disabled="busyKey !== null"
                  @click="toggleEnabled(store)"
                >
                  <span class="switch-knob" />
                </button>
              </td>
              <td>
                <div class="badge-stack">
                  <span v-if="store.needs_auth" class="status-pill status-needs_auth">Needs login</span>
                  <span
                    v-else-if="activeSessionByStore.has(store.id)"
                    class="status-pill status-running"
                  >
                    Login open
                  </span>
                  <span v-else class="status-pill" :class="store.enabled ? 'status-succeeded' : 'status-stopped'">
                    {{ store.enabled ? 'Ready' : 'Off' }}
                  </span>
                  <span v-if="store.needs_auth && activeSessionByStore.has(store.id)" class="status-pill status-running">
                    Login open
                  </span>
                </div>
              </td>
              <td>
                <span v-if="store.last_run_at" :title="formatDateTime(store.last_run_at)">
                  {{ formatRelative(store.last_run_at) }}
                </span>
                <span v-else class="muted">Never</span>
              </td>
              <td>
                <div class="row-actions end">
                  <button
                    class="button small subtle"
                    type="button"
                    :disabled="busyKey !== null && busyKey !== `run:${store.id}`"
                    :title="`Run ${store.display_name} now`"
                    @click="run(`run:${store.id}`, [store.id])"
                  >
                    <span v-if="busyKey === `run:${store.id}`" class="spinner" />
                    Run
                  </button>
                  <button
                    class="button small"
                    :class="store.needs_auth ? 'warning-action' : 'subtle'"
                    type="button"
                    :disabled="busyKey !== null && busyKey !== `login:${store.id}`"
                    :title="activeSessionByStore.has(store.id) ? 'Open the active login desktop' : `Sign in to ${store.display_name}`"
                    @click="loginStore(store)"
                  >
                    <span v-if="busyKey === `login:${store.id}`" class="spinner" />
                    {{ activeSessionByStore.has(store.id) ? 'Open login' : 'Sign in' }}
                  </button>
                </div>
              </td>
            </tr>
          </tbody>
        </table>
      </div>
    </div>
  </div>
</template>
