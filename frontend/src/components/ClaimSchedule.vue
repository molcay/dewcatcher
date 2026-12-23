<script setup lang="ts">
import { computed, onMounted, ref, watch } from 'vue'

import { getSchedule, updateSchedule, type Schedule } from '../api/client'
import { useToasts } from '../composables/useToasts'
import { fromCron, nextRunLabel, toCron, type Frequency } from '../lib/schedule'

const props = defineProps<{
  refreshToken: number
}>()

const { push } = useToasts()

const saved = ref<Schedule | null>(null)
const error = ref<string | null>(null)
const saving = ref(false)
const frequency = ref<Frequency>('daily')
const time = ref('09:00')
const customCron = ref('')
const timezone = ref('')

const timezones = Intl.supportedValuesOf('timeZone')

const cron = computed(() => {
  if (frequency.value === 'off') return ''
  if (frequency.value === 'custom') return customCron.value.trim()
  return time.value ? toCron({ frequency: frequency.value, time: time.value }) : ''
})
const incomplete = computed(
  () => !timezone.value.trim() || (frequency.value !== 'off' && !cron.value),
)
const dirty = computed(
  () =>
    saved.value !== null &&
    (cron.value !== saved.value.cron || timezone.value.trim() !== saved.value.timezone),
)
const nextRun = computed(() => (saved.value ? nextRunLabel(saved.value) : ''))

function apply(schedule: Schedule): void {
  saved.value = schedule
  const choice = fromCron(schedule.cron)
  frequency.value = choice.frequency
  time.value = choice.time
  customCron.value = schedule.cron
  timezone.value = schedule.timezone
}

async function load(): Promise<void> {
  try {
    const schedule = await getSchedule()
    error.value = null
    // Keep what is being typed.
    if (dirty.value) saved.value = schedule
    else apply(schedule)
  } catch (err) {
    error.value = err instanceof Error ? err.message : String(err)
  }
}

async function save(): Promise<void> {
  if (saving.value || !dirty.value || incomplete.value) return
  saving.value = true
  try {
    apply(await updateSchedule({ cron: cron.value, timezone: timezone.value.trim() }))
    push('Schedule saved.', 'success', 3000)
  } catch (err) {
    push(err instanceof Error ? err.message : String(err), 'error')
  } finally {
    saving.value = false
  }
}

watch(frequency, (value) => {
  if (value === 'custom' && !customCron.value) customCron.value = '0 9 * * *'
})
watch(
  () => props.refreshToken,
  () => void load(),
)
onMounted(() => void load())
</script>

<template>
  <section class="panel">
    <header class="panel-header">
      <h2>Schedule</h2>
      <span class="muted">{{ nextRun }}</span>
    </header>
    <p v-if="error" class="panel-note error-text">{{ error }}</p>
    <form v-else-if="saved" class="filter-bar" @submit.prevent="save">
      <label class="field-inline">
        <span>Run enabled stores</span>
        <select v-model="frequency" class="input select-input" :disabled="saving">
          <option value="daily">once a day</option>
          <option value="twice">twice a day</option>
          <option value="six-hours">every 6 hours</option>
          <option value="custom">on a custom schedule</option>
          <option value="off">only by hand</option>
        </select>
      </label>
      <label v-if="frequency === 'custom'" class="field-inline">
        <span>Cron</span>
        <input
          v-model="customCron"
          class="input cron-input mono"
          type="text"
          placeholder="0 9 * * mon-fri"
          title="Minute, hour, day, month, weekday. Use names for weekdays, for example mon-fri."
          :disabled="saving"
        />
      </label>
      <label v-else-if="frequency !== 'off'" class="field-inline">
        <span>{{ frequency === 'daily' ? 'at' : 'starting at' }}</span>
        <input v-model="time" class="input time-input" type="time" required :disabled="saving" />
      </label>
      <label v-if="frequency !== 'off'" class="field-inline">
        <span>Time zone</span>
        <input
          v-model="timezone"
          class="input timezone-input"
          type="text"
          list="timezones"
          :disabled="saving"
        />
        <datalist id="timezones">
          <option v-for="zone in timezones" :key="zone" :value="zone" />
        </datalist>
      </label>
      <button v-if="dirty" class="button small primary" type="submit" :disabled="saving || incomplete">
        <span v-if="saving" class="spinner" />
        Save
      </button>
    </form>
  </section>
</template>
