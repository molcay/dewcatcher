<script setup lang="ts">
import { computed, onMounted, ref, watch } from 'vue'

import {
  listClaimedItems,
  listStores,
  type ClaimedItem,
  type Store,
} from '../api/client'
import UiIcon from '../components/UiIcon.vue'
import { formatDateTime, formatRelative, humanize, shortId } from '../lib/format'

const props = defineProps<{
  refreshToken: number
  initialStore?: string
}>()

const emit = defineEmits<{
  (event: 'open-run', runId: string): void
}>()

const PAGE_SIZE = 25

const claims = ref<ClaimedItem[]>([])
const total = ref(0)
const stores = ref<Store[]>([])
const storeFilter = ref(props.initialStore ?? '')
const notifiedFilter = ref<'' | 'yes' | 'no'>('')
const offset = ref(0)
const loading = ref(true)
const refreshing = ref(false)
const error = ref<string | null>(null)

const storeNames = computed(() => new Map(stores.value.map((store) => [store.id, store.display_name])))
const totalPages = computed(() => Math.max(1, Math.ceil(total.value / PAGE_SIZE)))
const currentPage = computed(() => Math.floor(offset.value / PAGE_SIZE) + 1)
const rangeStart = computed(() => (total.value === 0 ? 0 : offset.value + 1))
const rangeEnd = computed(() => Math.min(total.value, offset.value + claims.value.length))

function storeName(storeId: string): string {
  return storeNames.value.get(storeId) ?? humanize(storeId)
}

async function load(silent = false): Promise<void> {
  if (silent) refreshing.value = true
  else loading.value = true
  if (!silent) error.value = null
  try {
    if (!stores.value.length) {
      stores.value = await listStores()
    }
    const page = await listClaimedItems({
      store_id: storeFilter.value || undefined,
      notified:
        notifiedFilter.value === '' ? undefined : notifiedFilter.value === 'yes',
      limit: PAGE_SIZE,
      offset: offset.value,
    })
    claims.value = page.items
    total.value = page.total
    if (page.items.length === 0 && offset.value > 0) {
      offset.value = Math.max(0, Math.floor((page.total - 1) / PAGE_SIZE) * PAGE_SIZE)
      void load(silent)
    }
  } catch (err) {
    error.value = err instanceof Error ? err.message : String(err)
  } finally {
    loading.value = false
    refreshing.value = false
  }
}

function changePage(delta: number): void {
  const next = offset.value + delta * PAGE_SIZE
  if (next < 0 || next >= total.value) return
  offset.value = next
  void load()
}

watch([storeFilter, notifiedFilter], () => {
  offset.value = 0
  void load()
})

watch(
  () => props.initialStore,
  (value) => {
    const next = value ?? ''
    if (next !== storeFilter.value) {
      storeFilter.value = next
    }
  },
)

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
        <h1>Claims</h1>
        <p class="view-subtitle">Every game picked up so far. Each one is listed once per store.</p>
      </div>
      <button class="button subtle" type="button" :disabled="refreshing" @click="load(true)">
        {{ refreshing ? 'Refreshing…' : 'Refresh' }}
      </button>
    </div>

    <div v-if="error" class="error-banner">
      <UiIcon name="alert" :size="17" />
      <span>{{ error }}</span>
      <button class="button subtle small" type="button" @click="load()">Retry</button>
    </div>

    <div class="panel table-panel">
      <div class="filter-bar">
        <label class="field-inline">
          <span>Store</span>
          <select v-model="storeFilter" class="input select-input">
            <option value="">All stores</option>
            <option v-for="store in stores" :key="store.id" :value="store.id">
              {{ store.display_name }}
            </option>
          </select>
        </label>
        <label class="field-inline">
          <span>Notified</span>
          <select v-model="notifiedFilter" class="input select-input">
            <option value="">Any</option>
            <option value="yes">Notified</option>
            <option value="no">Not notified</option>
          </select>
        </label>
        <div class="toolbar-spacer" />
        <span class="muted small-text">{{ total }} item{{ total === 1 ? '' : 's' }}</span>
      </div>

      <div v-if="loading" class="loading-row">
        <span class="spinner" /> Loading claimed items…
      </div>
      <div v-else-if="!claims.length" class="empty-state">
        <p>No claimed items match these filters.</p>
        <p class="muted small-text">Claims appear here when FGC logs a successful claim during a run.</p>
      </div>
      <div v-else class="table-scroll">
        <table class="data-table claims-table">
          <thead>
            <tr>
              <th>Game</th>
              <th>Store</th>
              <th>Claimed</th>
              <th>Notification</th>
              <th>Run</th>
              <th class="align-right">Actions</th>
            </tr>
          </thead>
          <tbody>
            <tr v-for="claim in claims" :key="claim.id">
              <td>
                <div class="cell-title">{{ claim.title }}</div>
                <div v-if="claim.raw_line" class="cell-sub mono raw-line" :title="claim.raw_line">
                  {{ claim.raw_line }}
                </div>
              </td>
              <td>{{ storeName(claim.store_id) }}</td>
              <td>
                <div>{{ formatDateTime(claim.claimed_at) }}</div>
                <div class="cell-sub">{{ formatRelative(claim.claimed_at) }}</div>
              </td>
              <td>
                <span v-if="claim.notified_at" class="badge success">
                  <UiIcon name="check" :size="12" />
                  Notified {{ formatRelative(claim.notified_at) }}
                </span>
                <span v-else class="badge">Not notified</span>
              </td>
              <td class="mono">
                <span v-if="claim.run_id">{{ shortId(claim.run_id) }}</span>
                <span v-else class="muted">—</span>
              </td>
              <td class="align-right">
                <button
                  v-if="claim.run_id"
                  class="button small subtle"
                  type="button"
                  @click="emit('open-run', claim.run_id)"
                >
                  Logs
                </button>
                <span v-else class="muted">—</span>
              </td>
            </tr>
          </tbody>
        </table>
      </div>

      <div v-if="total > 0" class="pagination-bar">
        <span class="muted small-text">
          Showing {{ rangeStart }}–{{ rangeEnd }} of {{ total }} · page {{ currentPage }} of {{ totalPages }}
        </span>
        <div class="pagination-actions">
          <button
            class="button subtle small"
            type="button"
            :disabled="offset === 0"
            @click="changePage(-1)"
          >
            Previous
          </button>
          <button
            class="button subtle small"
            type="button"
            :disabled="offset + PAGE_SIZE >= total"
            @click="changePage(1)"
          >
            Next
          </button>
        </div>
      </div>
    </div>
  </div>
</template>
