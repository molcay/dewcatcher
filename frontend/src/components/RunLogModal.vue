<script setup lang="ts">
import { computed, nextTick, onBeforeUnmount, onMounted, ref } from 'vue'

import { cancelRun, getRun, listStores, runLogsUrl, type Run } from '../api/client'
import { useToasts } from '../composables/useToasts'
import {
  formatDateTimeSeconds,
  formatRunDuration,
  humanize,
  shortId,
  statusLabel,
  summarizeStores,
} from '../lib/format'
import UiIcon from './UiIcon.vue'

const props = defineProps<{
  runId: string
}>()

const emit = defineEmits<{
  (event: 'close'): void
}>()

const { push } = useToasts()

const run = ref<Run | null>(null)
const storeNames = ref(new Map<string, string>())
const cancelling = ref(false)
const lines = ref<string[]>([])
const streamState = ref<'connecting' | 'streaming' | 'ended' | 'error'>('connecting')
const streamError = ref<string | null>(null)
const loadError = ref<string | null>(null)
const autoScroll = ref(true)
const logEl = ref<HTMLDivElement | null>(null)

let source: EventSource | null = null
let pollTimer: number | undefined

const terminalStatuses = new Set(['succeeded', 'needs_auth', 'failed', 'cancelled'])
const isTerminal = computed(() => (run.value ? terminalStatuses.has(run.value.status) : false))

const title = computed(() =>
  run.value ? summarizeStores(run.value.stores.map((store) => storeName(store.store_id))) : 'Run',
)

function storeName(storeId: string): string {
  return storeNames.value.get(storeId) ?? humanize(storeId)
}

function closeSource(): void {
  if (source) {
    source.close()
    source = null
  }
}

function scrollToBottom(): void {
  if (!autoScroll.value) return
  void nextTick(() => {
    if (logEl.value) {
      logEl.value.scrollTop = logEl.value.scrollHeight
    }
  })
}

async function refreshRun(): Promise<void> {
  try {
    run.value = await getRun(props.runId)
  } catch (err) {
    if (!run.value) {
      loadError.value = err instanceof Error ? err.message : String(err)
    }
  }
}

async function cancel(): Promise<void> {
  if (cancelling.value) return
  cancelling.value = true
  try {
    run.value = await cancelRun(props.runId)
  } catch (err) {
    push(err instanceof Error ? err.message : String(err), 'error')
    cancelling.value = false
    void refreshRun()
  }
}

function finishStream(): void {
  closeSource()
  streamState.value = 'ended'
  streamError.value = null
  if (pollTimer !== undefined) {
    window.clearInterval(pollTimer)
    pollTimer = undefined
  }
  void refreshRun()
}

function startStream(): void {
  closeSource()
  streamState.value = 'connecting'
  streamError.value = null
  const eventSource = new EventSource(runLogsUrl(props.runId))
  source = eventSource

  eventSource.onopen = () => {
    if (streamState.value !== 'ended') {
      streamState.value = 'streaming'
      streamError.value = null
    }
  }
  eventSource.onmessage = (event) => {
    try {
      const payload = JSON.parse(event.data) as { line?: unknown }
      if (typeof payload.line === 'string') {
        lines.value.push(payload.line)
        scrollToBottom()
      }
    } catch {
      // Ignore malformed keepalive frames.
    }
  }
  eventSource.addEventListener('end', finishStream)
  eventSource.onerror = () => {
    if (streamState.value === 'ended') return
    void refreshRun().then(() => {
      if (isTerminal.value) {
        finishStream()
      } else {
        streamState.value = 'connecting'
        streamError.value = 'Connection interrupted — reconnecting…'
      }
    })
  }
}

async function copyLogs(): Promise<void> {
  try {
    await navigator.clipboard.writeText(lines.value.join('\n'))
    push('Log copied to clipboard.', 'success', 2500)
  } catch {
    push('Could not copy logs from this browser.', 'error')
  }
}

function downloadLogs(): void {
  const blob = new Blob([`${lines.value.join('\n')}\n`], { type: 'text/plain' })
  const url = URL.createObjectURL(blob)
  const anchor = document.createElement('a')
  anchor.href = url
  anchor.download = `dewcatcher-${props.runId}.log`
  anchor.click()
  URL.revokeObjectURL(url)
}

function lineClass(line: string): string {
  if (line.includes('ERROR') || line.includes('failed') || line.includes('Traceback')) {
    return 'log-line error'
  }
  if (line.startsWith('[dewcatcher]')) return 'log-line system'
  if (line.includes('Claimed') || line.includes('✓')) return 'log-line claim'
  return 'log-line'
}

function close(): void {
  emit('close')
}

function onKeydown(event: KeyboardEvent): void {
  if (event.key === 'Escape') close()
}

onMounted(() => {
  window.addEventListener('keydown', onKeydown)
  void refreshRun()
  void listStores()
    .then((stores) => {
      storeNames.value = new Map(stores.map((store) => [store.id, store.display_name]))
    })
    .catch(() => undefined)
  startStream()
  pollTimer = window.setInterval(() => {
    if (!isTerminal.value) void refreshRun()
  }, 3000)
})

onBeforeUnmount(() => {
  window.removeEventListener('keydown', onKeydown)
  closeSource()
  if (pollTimer !== undefined) window.clearInterval(pollTimer)
})
</script>

<template>
  <div class="modal-backdrop" role="presentation" @mousedown.self="close">
    <section class="modal modal-xl log-modal" role="dialog" aria-modal="true" aria-label="Run logs">
      <header class="modal-header">
        <div>
          <div class="title-row">
            <h2>{{ title }}</h2>
            <span v-if="run" class="status-pill" :class="`status-${run.status}`">
              {{ statusLabel(run.status) }}
            </span>
          </div>
          <p class="modal-subtitle mono">{{ runId }}</p>
        </div>
        <button class="icon-button" type="button" aria-label="Close logs" @click="close">
          <UiIcon name="close" />
        </button>
      </header>

      <div v-if="run" class="run-meta-grid">
        <div>
          <span class="meta-label">Trigger</span>
          <span>{{ humanize(run.trigger) }}</span>
        </div>
        <div>
          <span class="meta-label">Started</span>
          <span>{{ formatDateTimeSeconds(run.started_at ?? run.created_at) }}</span>
        </div>
        <div>
          <span class="meta-label">Duration</span>
          <span>{{ formatRunDuration(run.started_at, run.finished_at) }}</span>
        </div>
        <div>
          <span class="meta-label">Exit code</span>
          <span class="mono">{{ run.exit_code ?? '—' }}</span>
        </div>
        <div>
          <span class="meta-label">Container</span>
          <span class="mono">{{ shortId(run.container_id) }}</span>
        </div>
      </div>

      <ul v-if="run && run.stores.length > 1" class="run-stores">
        <li v-for="store in run.stores" :key="store.store_id">
          {{ storeName(store.store_id) }}
          <span class="status-pill" :class="`status-${store.status}`">{{ statusLabel(store.status) }}</span>
        </li>
      </ul>

      <div v-if="run?.error" class="error-banner log-error">
        <UiIcon name="alert" :size="16" />
        <span>{{ run.error }}</span>
      </div>
      <div v-if="loadError" class="error-banner log-error">
        <UiIcon name="alert" :size="16" />
        <span>{{ loadError }}</span>
      </div>

      <div class="log-toolbar">
        <span class="connection-chip" :class="streamState === 'ended' ? 'disconnected' : streamState">
          <span class="dot" />
          <template v-if="streamState === 'streaming'">Live</template>
          <template v-else-if="streamState === 'connecting'">Waiting for output…</template>
          <template v-else-if="streamState === 'ended'">Stream ended</template>
          <template v-else>Stream error</template>
        </span>
        <span v-if="streamError" class="muted small-text">{{ streamError }}</span>
        <span v-else class="muted small-text">{{ lines.length }} lines</span>
        <div class="toolbar-spacer" />
        <label class="checkbox-label">
          <input v-model="autoScroll" type="checkbox" @change="scrollToBottom" />
          Follow output
        </label>
        <button class="button subtle small" type="button" :disabled="!lines.length" @click="copyLogs">
          Copy
        </button>
        <button
          class="button subtle small"
          type="button"
          :disabled="!lines.length"
          @click="downloadLogs"
        >
          Download
        </button>
      </div>

      <div ref="logEl" class="log-viewer" tabindex="0">
        <div v-if="!lines.length" class="log-empty">
          <span v-if="!isTerminal" class="spinner" />
          <span>{{ isTerminal ? 'No log output was recorded for this run.' : 'Waiting for the run to produce output…' }}</span>
        </div>
        <div v-for="(line, index) in lines" :key="index" :class="lineClass(line)">
          <span class="log-line-number">{{ index + 1 }}</span>
          <span class="log-line-text">{{ line }}</span>
        </div>
      </div>

      <footer class="modal-footer">
        <span class="muted small-text">Logs replay from the start and follow live output while the run is active.</span>
        <div class="modal-actions">
          <button
            v-if="run && !isTerminal"
            class="button subtle"
            type="button"
            :disabled="cancelling"
            @click="cancel"
          >
            {{ cancelling ? 'Cancelling…' : 'Cancel run' }}
          </button>
          <button class="button subtle" type="button" @click="close">Close</button>
        </div>
      </footer>
    </section>
  </div>
</template>
