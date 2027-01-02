<script setup lang="ts">
import { onMounted, ref } from 'vue'

import { dailyScreenshotUrl, getDailyHistory, type DailyAccount, type DailyClaim } from '../api/client'
import { dailyResult } from '../lib/daily'
import { formatDateTime } from '../lib/format'
import DailyDialog from './DailyDialog.vue'

const props = defineProps<{
  account: DailyAccount
  siteName: string
}>()

const emit = defineEmits<{ (event: 'close'): void }>()

const claims = ref<DailyClaim[]>([])
const more = ref(false)
const loading = ref(false)
const error = ref<string | null>(null)
// Only the newest claim keeps its screenshot.
const picture = ref<string | null>(null)

async function load(): Promise<void> {
  loading.value = true
  error.value = null
  try {
    const page = await getDailyHistory(props.account.id, claims.value.length)
    claims.value.push(...page.claims)
    more.value = page.more
  } catch (err) {
    error.value = err instanceof Error ? err.message : String(err)
  } finally {
    loading.value = false
  }
}

onMounted(load)
</script>

<template>
  <DailyDialog :title="`${siteName}, ${account.label}`" @close="emit('close')">
    <div class="sign-in-body daily-form">
      <p v-if="!claims.length && !loading && !error" class="muted">No claims yet.</p>
      <div v-for="claim in claims" :key="claim.id">
        <span class="status-pill" :class="dailyResult(claim)[1]">{{ dailyResult(claim)[0] }}</span>
        <span class="cell-sub">
          {{ ' ' }}{{ formatDateTime(claim.started_at) }}, {{ claim.scheduled_for ? 'on schedule' : 'by hand' }}
        </span>
        <div>{{ claim.message }}</div>
        <template v-if="claim.has_screenshot">
          <button
            class="text-button"
            type="button"
            @click="picture = picture === claim.id ? null : claim.id"
          >
            {{ picture === claim.id ? 'Hide screenshot' : 'Show screenshot' }}
          </button>
          <img
            v-if="picture === claim.id"
            class="daily-screenshot"
            :src="dailyScreenshotUrl(claim.id)"
            alt="What the website showed after the claim"
          />
        </template>
      </div>
      <p v-if="error" class="error-text" role="alert">{{ error }}</p>
      <div v-if="more || error" class="settings-actions">
        <button class="button" type="button" :disabled="loading" @click="load">
          {{ error ? 'Try again' : 'Show older' }}
        </button>
      </div>
    </div>
  </DailyDialog>
</template>
