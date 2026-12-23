<script setup lang="ts">
import { onBeforeUnmount, onMounted, ref, watch } from 'vue'

import { listNotificationDeliveries, type NotificationDelivery } from '../api/client'
import { formatDateTime, formatRelative, humanize } from '../lib/format'

const props = defineProps<{
  refreshToken: number
}>()

const emit = defineEmits<{
  (event: 'open-run', runId: string): void
}>()

const PAGE_SIZE = 10

const deliveries = ref<NotificationDelivery[]>([])
const total = ref(0)
const limit = ref(PAGE_SIZE)
const error = ref<string | null>(null)

let pollTimer: number | undefined

async function load(): Promise<void> {
  try {
    const page = await listNotificationDeliveries({ limit: limit.value })
    deliveries.value = page.items
    total.value = page.total
    error.value = null
  } catch (err) {
    error.value = err instanceof Error ? err.message : String(err)
  }
}

function showMore(): void {
  limit.value = Math.min(limit.value + 25, 200)
  void load()
}

watch(
  () => props.refreshToken,
  () => void load(),
)

onMounted(() => {
  void load()
  pollTimer = window.setInterval(() => void load(), 10000)
})

onBeforeUnmount(() => window.clearInterval(pollTimer))
</script>

<template>
  <section class="panel">
    <header class="panel-header">
      <h2>Sent messages</h2>
    </header>
    <p v-if="error" class="panel-note error-text">{{ error }}</p>
    <p v-else-if="!deliveries.length" class="panel-note muted">
      Nothing sent yet. You get a message when something is claimed, fails, or needs you to sign in.
    </p>
    <div v-for="delivery in deliveries" :key="delivery.id" class="compact-row">
      <div class="row-name">
        <div class="cell-title">{{ delivery.title }}</div>
        <div class="delivery-message">{{ delivery.message }}</div>
        <div v-if="delivery.error" class="cell-error">Not delivered: {{ delivery.error }}</div>
        <div class="cell-sub">
          {{ delivery.channel === 'ntfy' ? 'ntfy' : humanize(delivery.channel) }}
          <template v-if="delivery.run_id">
            ·
            <button class="text-button" type="button" @click="emit('open-run', delivery.run_id)">
              Open the run
            </button>
          </template>
        </div>
      </div>
      <span class="row-time" :title="formatDateTime(delivery.created_at)">
        {{ formatRelative(delivery.created_at) }}
      </span>
    </div>
    <p v-if="deliveries.length < total && limit < 200" class="panel-note">
      <button class="text-button" type="button" @click="showMore">Show more</button>
    </p>
  </section>
</template>
