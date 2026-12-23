<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, ref, watch } from 'vue'

import {
  listRuns,
  listStores,
  type Run,
  type RunStatus,
  type Store,
} from '../api/client'
import UiIcon from '../components/UiIcon.vue'
import {
  formatDateTime,
  formatRelative,
  formatRunDuration,
  humanize,
  shortId,
  statusLabel,
  summarizeStores,
} from '../lib/format'

const props = defineProps<{
  refreshToken: number
}>()

const emit = defineEmits<{
  (event: 'open-run', runId: string): void
}>()

const PAGE_SIZE = 25

const runs = ref<Run[]>([])
const total = ref(0)
const stores = ref<Store[]>([])
const storeFilter = ref('')
const statusFilter = ref<'' | RunStatus>('')
const offset = ref(0)
const loading = ref(true)
const refreshing = ref(false)
const error = ref<string | null>(null)

let timer: number | undefined

const storeNames = computed(() => new Map(stores.value.map((store) => [store.id, store.display_name])))
const totalPages = computed(() => Math.max(1, Math.ceil(total.value / PAGE_SIZE)))
const currentPage = computed(() => Math.floor(offset.value / PAGE_SIZE) + 1)
const rangeStart = computed(() => (total.value === 0 ? 0 : offset.value + 1))
const rangeEnd = computed(() => Math.min(total.value, offset.value + runs.value.length))

function storeName(storeId: string): string {
  return storeNames.value.get(storeId) ?? humanize(storeId)
}

function runStores(run: Run): string[] {
  return run.stores.map((store) => storeName(store.store_id))
}

async function load(silent = false): Promise<void> {
  if (silent) refreshing.value = true
  else loading.value = true
  if (!silent) error.value = null
  try {
    if (!stores.value.length) {
      stores.value = await listStores()
    }
    const page = await listRuns({
      store_id: storeFilter.value || undefined,
      status: statusFilter.value || undefined,
      limit: PAGE_SIZE,
      offset: offset.value,
    })
    runs.value = page.items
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

watch(
  [storeFilter, statusFilter],
  () => {
    offset.value = 0
    void load()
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
  timer = window.setInterval(() => void load(true), 5000)
})

onBeforeUnmount(() => {
  if (timer !== undefined) window.clearInterval(timer)
})
</script>

<template>
  <div class="view-stack">
    <div class="view-heading">
      <div>
        <h1>Runs</h1>
        <p class="view-subtitle">Click a run to read its log.</p>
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
          <span>Status</span>
          <select v-model="statusFilter" class="input select-input">
            <option value="">All statuses</option>
            <option value="queued">Queued</option>
            <option value="running">Running</option>
            <option value="succeeded">Succeeded</option>
            <option value="needs_auth">Needs login</option>
            <option value="failed">Failed</option>
            <option value="cancelled">Cancelled</option>
          </select>
        </label>
        <div class="toolbar-spacer" />
        <span class="muted small-text">{{ total }} run{{ total === 1 ? '' : 's' }}</span>
      </div>

      <div v-if="loading" class="loading-row">
        <span class="spinner" /> Loading runs…
      </div>
      <div v-else-if="!runs.length" class="empty-state">
        <p>No runs match these filters.</p>
        <p class="muted small-text">Start one from the Stores page to see it here.</p>
      </div>
      <div v-else class="table-scroll">
        <table class="data-table runs-table">
          <thead>
            <tr>
              <th>Status</th>
              <th>Stores</th>
              <th>Trigger</th>
              <th>Started</th>
              <th>Duration</th>
              <th>Exit</th>
              <th>Details</th>
              <th class="align-right">Logs</th>
            </tr>
          </thead>
          <tbody>
            <tr v-for="run in runs" :key="run.id" class="clickable-row" @click="emit('open-run', run.id)">
              <td>
                <span class="status-pill" :class="`status-${run.status}`">
                  {{ statusLabel(run.status) }}
                </span>
              </td>
              <td>
                <div class="cell-title" :title="runStores(run).join(', ')">{{ summarizeStores(runStores(run)) }}</div>
                <div class="cell-sub mono">{{ shortId(run.id) }}</div>
              </td>
              <td>{{ humanize(run.trigger) }}</td>
              <td>
                <div>{{ formatDateTime(run.started_at ?? run.created_at) }}</div>
                <div class="cell-sub">{{ formatRelative(run.started_at ?? run.created_at) }}</div>
              </td>
              <td class="mono">{{ formatRunDuration(run.started_at, run.finished_at) }}</td>
              <td class="mono">{{ run.exit_code ?? '—' }}</td>
              <td class="details-cell">
                <span v-if="run.error" class="error-text" :title="run.error">{{ run.error }}</span>
                <span v-else-if="run.status === 'needs_auth'" class="muted">Interactive login required</span>
                <span v-else class="muted">—</span>
              </td>
              <td class="align-right">
                <button
                  class="button small subtle"
                  type="button"
                  @click.stop="emit('open-run', run.id)"
                >
                  Logs
                </button>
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
