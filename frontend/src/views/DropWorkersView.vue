<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, ref, watch } from 'vue'

import {
  listDropWorkers,
  restartDropWorker,
  startDropWorker,
  stopDropWorker,
  type DropWorker,
  type DropWorkerPlatform,
  type DropWorkerStatus,
} from '../api/client'
import UiIcon from '../components/UiIcon.vue'
import { useToasts } from '../composables/useToasts'
import {
  formatBytes,
  formatDateTime,
  formatDurationSeconds,
  formatRelative,
  humanize,
  shortId,
} from '../lib/format'

const props = defineProps<{
  refreshToken: number
}>()

const { push } = useToasts()

const workers = ref<DropWorker[]>([])
const total = ref(0)
const platformFilter = ref<'' | DropWorkerPlatform>('')
const statusFilter = ref<'' | DropWorkerStatus>('')
const loading = ref(true)
const refreshing = ref(false)
const error = ref<string | null>(null)
const busyKey = ref<string | null>(null)

let pollTimer: number | undefined

const runningCount = computed(() => workers.value.filter((worker) => worker.running).length)
const failedCount = computed(() => workers.value.filter((worker) => worker.status === 'failed').length)

function statusClass(status: DropWorkerStatus): string {
  if (status === 'running') return 'status-succeeded'
  if (status === 'failed') return 'status-failed'
  if (status === 'starting' || status === 'stopping') return 'status-running'
  return 'status-stopped'
}

function memoryLabel(worker: DropWorker): string {
  if (worker.memory_usage_bytes === null || worker.memory_usage_bytes === undefined) return '—'
  const used = formatBytes(worker.memory_usage_bytes)
  if (!worker.memory_limit_bytes) return used
  const percent = Math.round((worker.memory_usage_bytes / worker.memory_limit_bytes) * 100)
  return `${used} / ${formatBytes(worker.memory_limit_bytes)} (${percent}%)`
}

/** Address of the miner's own page, when this browser can reach it. */
function webPageUrl(worker: DropWorker): string | null {
  if (!worker.web_page || !worker.running) return null
  const { host_ip: ip, port } = worker.web_page
  const here = window.location.hostname
  if (ip === '0.0.0.0' || ip === '::') return `http://${here}:${port}`
  if (ip.startsWith('127.') || ip === '::1') {
    if (here !== 'localhost' && here !== '[::1]' && !here.startsWith('127.')) return null
  }
  return `http://${ip.includes(':') ? `[${ip}]` : ip}:${port}`
}

function canStart(worker: DropWorker): boolean {
  if (worker.status === 'starting' || worker.status === 'running' || worker.status === 'stopping') {
    return false
  }
  return worker.status === 'stopped' || worker.status === 'failed' || worker.desired_state === 'stopped'
}

function canStop(worker: DropWorker): boolean {
  return worker.desired_state === 'running' && worker.status !== 'stopped'
}

function replaceWorker(updated: DropWorker): void {
  const index = workers.value.findIndex((worker) => worker.id === updated.id)
  if (index >= 0) workers.value[index] = updated
}

async function load(silent = false): Promise<void> {
  if (silent) refreshing.value = true
  else loading.value = true
  if (!silent) error.value = null
  try {
    const page = await listDropWorkers({
      platform: platformFilter.value || undefined,
      status: statusFilter.value || undefined,
      limit: 200,
    })
    workers.value = page.items
    total.value = page.total
  } catch (err) {
    error.value = err instanceof Error ? err.message : String(err)
  } finally {
    loading.value = false
    refreshing.value = false
  }
}

async function act(worker: DropWorker, action: 'start' | 'stop' | 'restart'): Promise<void> {
  if (busyKey.value) return
  const key = `${action}:${worker.id}`
  busyKey.value = key
  try {
    const actionFn =
      action === 'start' ? startDropWorker : action === 'stop' ? stopDropWorker : restartDropWorker
    const updated = await actionFn(worker.id)
    replaceWorker(updated)
    push(`${worker.name}: ${humanize(action)} requested.`, 'success', 3000)
    void load(true)
  } catch (err) {
    push(err instanceof Error ? err.message : String(err), 'error')
  } finally {
    busyKey.value = null
  }
}

watch([platformFilter, statusFilter], () => {
  void load()
})

watch(
  () => props.refreshToken,
  () => {
    void load(true)
  },
)

onMounted(() => {
  void load()
  pollTimer = window.setInterval(() => void load(true), 5000)
})

onBeforeUnmount(() => {
  if (pollTimer !== undefined) window.clearInterval(pollTimer)
})
</script>

<template>
  <div class="view-stack">
    <div class="view-heading">
      <div>
        <h1>Drop workers</h1>
        <p class="view-subtitle">
          Twitch and Kick miners, set up in <code>config/drop_workers.json</code>.
        </p>
      </div>
      <button class="button subtle" type="button" :disabled="refreshing" @click="load(true)">
        {{ refreshing ? 'Refreshing…' : 'Refresh' }}
      </button>
    </div>

    <div class="summary-strip">
      <span class="summary-chip"><strong>{{ total }}</strong> configured</span>
      <span class="summary-chip" :class="{ live: runningCount > 0 }">
        <strong>{{ runningCount }}</strong> running
      </span>
      <span class="summary-chip" :class="{ bad: failedCount > 0 }">
        <strong>{{ failedCount }}</strong> failed
      </span>
    </div>

    <div v-if="error" class="error-banner">
      <UiIcon name="alert" :size="17" />
      <span>{{ error }}</span>
      <button class="button subtle small" type="button" @click="load()">Retry</button>
    </div>

    <div v-if="!loading && !workers.length && !platformFilter && !statusFilter" class="panel empty-panel">
      <h2>No drop workers configured</h2>
      <p class="muted">
        Add Twitch or Kick worker definitions to <code>config/drop_workers.json</code> and restart
        the control plane. Workers are supervised automatically and watched for crashes.
      </p>
    </div>

    <div v-else class="panel table-panel">
      <div class="filter-bar">
        <label class="field-inline">
          <span>Platform</span>
          <select v-model="platformFilter" class="input select-input">
            <option value="">All platforms</option>
            <option value="twitch">Twitch</option>
            <option value="kick">Kick</option>
          </select>
        </label>
        <label class="field-inline">
          <span>Status</span>
          <select v-model="statusFilter" class="input select-input">
            <option value="">All statuses</option>
            <option value="running">Running</option>
            <option value="stopped">Stopped</option>
            <option value="starting">Starting</option>
            <option value="stopping">Stopping</option>
            <option value="failed">Failed</option>
          </select>
        </label>
        <div class="toolbar-spacer" />
        <span class="muted small-text">Auto-refreshes every 5 seconds</span>
      </div>

      <div v-if="loading" class="loading-row">
        <span class="spinner" /> Loading drop workers…
      </div>
      <div v-else-if="!workers.length" class="empty-state">
        <p>No drop workers match these filters.</p>
      </div>
      <div v-else class="table-scroll">
        <table class="data-table workers-table">
          <thead>
            <tr>
              <th>Worker</th>
              <th>Status</th>
              <th>Desired</th>
              <th>Uptime</th>
              <th>Memory</th>
              <th>Last update</th>
              <th class="align-right">Actions</th>
            </tr>
          </thead>
          <tbody>
            <tr v-for="worker in workers" :key="worker.id">
              <td>
                <div class="cell-title">{{ worker.name }}</div>
                <div class="cell-sub">
                  <span class="platform-tag" :class="worker.platform">{{ humanize(worker.platform) }}</span>
                  <span class="mono">{{ shortId(worker.id) }}</span>
                  <span v-if="worker.container_id" class="mono">· {{ shortId(worker.container_id) }}</span>
                </div>
                <div v-if="worker.web_page && worker.running" class="cell-sub">
                  <a v-if="webPageUrl(worker)" :href="webPageUrl(worker)!" target="_blank" rel="noopener noreferrer">
                    Open its web page
                  </a>
                  <span v-else>
                    Web page on port {{ worker.web_page.port }}, only from the server itself
                  </span>
                </div>
                <div v-if="worker.restart_needed" class="cell-sub warning-text">
                  Restart to apply new settings
                </div>
                <div v-if="worker.last_error" class="cell-error" :title="worker.last_error">
                  {{ worker.last_error }}
                </div>
              </td>
              <td>
                <span class="status-pill" :class="statusClass(worker.status)">
                  {{ humanize(worker.status) }}
                </span>
                <div class="cell-sub">docker: {{ worker.docker_status }}{{ worker.exit_code !== null ? ` · exit ${worker.exit_code}` : '' }}</div>
              </td>
              <td>
                <span class="badge" :class="{ success: worker.desired_state === 'running' }">
                  {{ humanize(worker.desired_state) }}
                </span>
              </td>
              <td class="mono">{{ formatDurationSeconds(worker.uptime_seconds) }}</td>
              <td class="mono small-text">{{ memoryLabel(worker) }}</td>
              <td>
                <div>{{ formatRelative(worker.updated_at) }}</div>
                <div class="cell-sub" :title="formatDateTime(worker.updated_at)">
                  {{ formatDateTime(worker.updated_at) }}
                </div>
              </td>
              <td class="align-right">
                <div class="row-actions end">
                  <button
                    class="button small subtle"
                    type="button"
                    :disabled="busyKey !== null || !canStart(worker)"
                    title="Start worker"
                    @click="act(worker, 'start')"
                  >
                    <span v-if="busyKey === `start:${worker.id}`" class="spinner" />
                    Start
                  </button>
                  <button
                    class="button small subtle"
                    type="button"
                    :disabled="busyKey !== null || !canStop(worker)"
                    title="Stop worker"
                    @click="act(worker, 'stop')"
                  >
                    <span v-if="busyKey === `stop:${worker.id}`" class="spinner" />
                    Stop
                  </button>
                  <button
                    class="button small subtle"
                    type="button"
                    :disabled="busyKey !== null || worker.status === 'starting' || worker.status === 'stopping'"
                    title="Restart worker"
                    @click="act(worker, 'restart')"
                  >
                    <span v-if="busyKey === `restart:${worker.id}`" class="spinner" />
                    Restart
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
