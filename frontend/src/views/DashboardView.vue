<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, ref, watch } from 'vue'

import {
  getDailyClaims,
  getMiner,
  getNotificationStatus,
  getSchedule,
  listAuthSessions,
  listClaimedItems,
  listDropWorkers,
  listRuns,
  listStores,
  startStoreLogin,
  type AuthSession,
  type ClaimedItem,
  type DailyClaims,
  type DropWorker,
  type Miner,
  type NotificationStatus,
  type Run,
  type Schedule,
  type Store,
} from '../api/client'
import UiIcon from '../components/UiIcon.vue'
import { useToasts } from '../composables/useToasts'
import { formatDateTime, formatRelative, humanize, statusLabel, summarizeStores } from '../lib/format'
import { needsDailySignIn } from '../lib/daily'
import { nextRunLabel } from '../lib/schedule'

const props = defineProps<{
  refreshToken: number
}>()

const emit = defineEmits<{
  (event: 'navigate', view: string): void
  (event: 'open-login', session: AuthSession): void
  (event: 'open-run', runId: string): void
}>()

const { push } = useToasts()

const stores = ref<Store[]>([])
const runs = ref<Run[]>([])
const runTotal = ref(0)
const claims = ref<ClaimedItem[]>([])
const claimTotal = ref(0)
const workers = ref<DropWorker[]>([])
const workerTotal = ref(0)
const schedule = ref<Schedule | null>(null)
const miner = ref<Miner | null>(null)
const daily = ref<DailyClaims | null>(null)
const activeSessions = ref<AuthSession[]>([])
const notificationStatus = ref<NotificationStatus | null>(null)
const loading = ref(true)
const refreshing = ref(false)
const error = ref<string | null>(null)
const startingLoginStore = ref<string | null>(null)

let timer: number | undefined

const storeNames = computed(() => new Map(stores.value.map((store) => [store.id, store.display_name])))
const enabledStores = computed(() => stores.value.filter((store) => store.enabled))
const needsAuthStores = computed(() => stores.value.filter((store) => store.needs_auth))
// Stores that need a login already get their own button in the warning above.
const otherOpenLogins = computed(() => {
  const flagged = new Set(needsAuthStores.value.map((store) => store.id))
  return activeSessions.value.filter((session) => !flagged.has(session.store_id))
})
const runningWorkers = computed(() => workers.value.filter((worker) => worker.running))
const activeSessionByStore = computed(
  () => new Map(activeSessions.value.map((session) => [session.store_id, session])),
)
const configuredChannels = computed(
  () => notificationStatus.value?.channels.filter((channel) => channel.configured) ?? [],
)

function storeName(storeId: string): string {
  return storeNames.value.get(storeId) ?? humanize(storeId)
}

function plural(count: number, one: string, many = `${one}s`): string {
  return `${count} ${count === 1 ? one : many}`
}

// The same three lines for both kinds of work: is it on, how much, and what is next.
const storesCard = computed(() => {
  const busy = runs.value.some((run) => run.status === 'running' || run.status === 'queued')
  const on = enabledStores.value.length
  return {
    status: busy ? 'Running now' : on ? 'On' : 'Off',
    className: busy ? 'status-running' : on ? 'status-succeeded' : 'status-stopped',
    detail: `${on} of ${plural(stores.value.length, 'store')} switched on`,
    next: on && schedule.value ? nextRunLabel(schedule.value) : 'Turn on the stores you use.',
  }
})
const minerCard = computed(() => {
  const page = miner.value
  if (!page || page.status === 'off') {
    return {
      status: 'Off',
      className: 'status-stopped',
      detail: 'Watches streams for you, around the clock',
      next: 'Turn it on to collect drops.',
    }
  }
  if (page.status !== 'running') {
    return {
      status: 'Not working',
      className: 'status-failed',
      detail: page.error ?? '',
      next: 'Dewcatcher keeps trying to start it.',
    }
  }
  const current = page.accounts.find((account) => account.current)?.current
  const waiting = page.accounts.filter((account) => account.needs_login).length
  let next = 'Waiting for the next drop.'
  if (current) next = `Now: ${current.reward} (${current.game}).`
  if (!page.games.length) next = 'Add the games you want.'
  if (!page.accounts.length) next = 'Add a Twitch or Kick account.'
  if (waiting) next = `${plural(waiting, 'account')} ${waiting === 1 ? 'needs' : 'need'} you to sign in.`
  return {
    status: 'On',
    className: waiting ? 'status-needs_auth' : 'status-succeeded',
    detail: `${plural(page.accounts.length, 'account')}, ${plural(page.games.length, 'game')}, ${plural(page.drop_total, 'drop')} claimed`,
    next,
  }
})
// Only shown once it is turned on, because it needs an image of its own.
const dailyCard = computed(() => {
  const page = daily.value
  if (!page || page.status === 'off' || page.status === 'no_image') return null
  const card = { id: 'daily', title: 'Daily bonuses', button: 'Daily' }
  if (page.status !== 'running') {
    return {
      ...card,
      status: 'Not working',
      className: 'status-failed',
      detail: page.error ?? '',
      next: 'Dewcatcher keeps trying to start it.',
    }
  }
  const accounts = page.sites.flatMap((site) => site.accounts).filter((account) => account.enabled)
  const waiting = accounts.filter(needsDailySignIn).length
  const failed = accounts.filter(
    (account) => !needsDailySignIn(account) && account.last_claim?.result === 'failed',
  ).length
  const claiming = page.run_active || page.busy?.kind === 'claim'
  let next = schedule.value?.cron ? 'Claimed on the same schedule as the stores.' : 'Claimed when you start it.'
  if (!accounts.length) next = 'Add your websites and accounts.'
  if (failed) next = `The last claim of ${plural(failed, 'account')} failed.`
  if (waiting) next = `${plural(waiting, 'account')} ${waiting === 1 ? 'needs' : 'need'} you to sign in.`
  return {
    ...card,
    status: claiming ? 'Claiming now' : 'On',
    className: claiming ? 'status-running' : waiting || failed ? 'status-needs_auth' : 'status-succeeded',
    detail: `${plural(accounts.length, 'account')} on ${plural(page.sites.length, 'website')}`,
    next,
  }
})
const cards = computed(() => [
  { id: 'stores', title: 'Free games', button: 'Stores', ...storesCard.value },
  { id: 'miner', title: 'Twitch and Kick drops', button: 'Miner', ...minerCard.value },
  ...(dailyCard.value ? [dailyCard.value] : []),
])

async function loadDaily(): Promise<void> {
  try {
    daily.value = await getDailyClaims()
  } catch {
    // The rest of the page doesn't depend on it.
  }
}

async function load(silent = false): Promise<void> {
  if (silent) refreshing.value = true
  else loading.value = true
  error.value = null
  // Separately, because Daily Claimer can take long to answer.
  void loadDaily()
  try {
    const [storeList, runPage, claimPage, workerPage, sessionPage, status, plan, minerPage] = await Promise.all([
      listStores(),
      listRuns({ limit: 8 }),
      listClaimedItems({ limit: 6 }),
      listDropWorkers({ limit: 200 }),
      listAuthSessions({ status: 'active', limit: 200 }),
      getNotificationStatus(),
      getSchedule(),
      getMiner(),
    ])
    stores.value = storeList
    runs.value = runPage.items
    runTotal.value = runPage.total
    claims.value = claimPage.items
    claimTotal.value = claimPage.total
    workers.value = workerPage.items
    workerTotal.value = workerPage.total
    activeSessions.value = sessionPage.items
    notificationStatus.value = status
    schedule.value = plan
    miner.value = minerPage
  } catch (err) {
    error.value = err instanceof Error ? err.message : String(err)
  } finally {
    loading.value = false
    refreshing.value = false
  }
}

async function loginForStore(store: Store): Promise<void> {
  const existing = activeSessionByStore.value.get(store.id)
  if (existing) {
    emit('open-login', existing)
    return
  }
  startingLoginStore.value = store.id
  try {
    const session = await startStoreLogin(store.id)
    emit('open-login', session)
  } catch (err) {
    push(err instanceof Error ? err.message : String(err), 'error')
  } finally {
    startingLoginStore.value = null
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
  timer = window.setInterval(() => void load(true), 15000)
})

onBeforeUnmount(() => {
  if (timer !== undefined) window.clearInterval(timer)
})
</script>

<template>
  <div class="view-stack">
    <div class="view-heading">
      <div>
        <h1>Overview</h1>
      </div>
      <button class="button subtle" type="button" :disabled="refreshing" @click="load(true)">
        {{ refreshing ? 'Refreshing…' : 'Refresh' }}
      </button>
    </div>

    <div v-if="!loading && stores.length" class="card-grid">
      <section v-for="card in cards" :key="card.id" class="panel">
        <header class="panel-header">
          <h2>{{ card.title }}</h2>
          <span class="status-pill" :class="card.className">{{ card.status }}</span>
        </header>
        <div class="miner-row">
          <div class="row-name">
            <div>{{ card.detail }}</div>
            <div class="muted">{{ card.next }}</div>
          </div>
          <button class="button small" type="button" @click="emit('navigate', card.id)">{{ card.button }}</button>
        </div>
      </section>
    </div>

    <div v-if="error" class="error-banner">
      <UiIcon name="alert" :size="17" />
      <span>{{ error }}</span>
      <button class="button subtle small" type="button" @click="load()">Retry</button>
    </div>

    <div v-if="needsAuthStores.length" class="callout warning">
      <div class="callout-body">
        <strong>
          {{ needsAuthStores.length }}
          {{ needsAuthStores.length === 1 ? 'store needs' : 'stores need' }} you to sign in
        </strong>
        <p>Nothing gets claimed there until you do.</p>
        <div class="chip-row">
          <button
            v-for="store in needsAuthStores"
            :key="store.id"
            class="button small warning-action"
            type="button"
            :disabled="startingLoginStore === store.id"
            @click="loginForStore(store)"
          >
            <span v-if="startingLoginStore === store.id" class="spinner" />
            Sign in to {{ store.display_name }}
          </button>
        </div>
      </div>
    </div>

    <div v-if="otherOpenLogins.length" class="callout info">
      <div class="callout-body">
        <strong>Logins still open</strong>
        <div class="chip-row">
          <button
            v-for="session in otherOpenLogins"
            :key="session.id"
            class="button small subtle"
            type="button"
            @click="emit('open-login', session)"
          >
            Open {{ storeName(session.store_id) }} login
          </button>
        </div>
      </div>
    </div>

    <div v-if="loading" class="loading-row">
      <span class="spinner" /> Loading dashboard…
    </div>

    <div v-else class="dashboard-grid">
      <div class="dashboard-column">
        <section class="panel">
          <header class="panel-header">
            <h2>Recent runs</h2>
            <button class="text-button" type="button" @click="emit('navigate', 'runs')">
              {{ runTotal ? `All ${runTotal} runs` : 'All runs' }}
            </button>
          </header>
          <p v-if="!runs.length" class="panel-note muted">Nothing has run yet.</p>
          <button
            v-for="run in runs"
            :key="run.id"
            class="compact-row run-row"
            type="button"
            title="Open logs"
            @click="emit('open-run', run.id)"
          >
            <span class="row-name">{{ summarizeStores(run.stores.map((store) => storeName(store.store_id))) }}</span>
            <span class="status-pill" :class="`status-${run.status}`">{{ statusLabel(run.status) }}</span>
            <span class="row-time" :title="formatDateTime(run.created_at)">{{ formatRelative(run.created_at) }}</span>
          </button>
        </section>

        <section v-if="workerTotal" class="panel">
          <header class="panel-header">
            <h2>Drop workers</h2>
            <button class="text-button" type="button" @click="emit('navigate', 'drop-workers')">Manage</button>
          </header>
          <p class="panel-note">{{ runningWorkers.length }} of {{ workerTotal }} running.</p>
        </section>
      </div>

      <div class="dashboard-column">
        <section class="panel">
          <header class="panel-header">
            <h2>Latest claims</h2>
            <button class="text-button" type="button" @click="emit('navigate', 'claims')">
              {{ claimTotal ? `All ${claimTotal} claims` : 'All claims' }}
            </button>
          </header>
          <p v-if="!claims.length" class="panel-note muted">No games claimed yet.</p>
          <div v-for="claim in claims" :key="claim.id" class="compact-row">
            <span class="row-name">
              {{ claim.title }}
              <span class="cell-sub">{{ storeName(claim.store_id) }}</span>
            </span>
            <span class="row-time" :title="formatDateTime(claim.claimed_at)">{{ formatRelative(claim.claimed_at) }}</span>
          </div>
        </section>

        <section class="panel">
          <header class="panel-header">
            <h2>Notifications</h2>
            <button class="text-button" type="button" @click="emit('navigate', 'settings')">Settings</button>
          </header>
          <p v-if="notificationStatus?.active" class="panel-note">
            On, sent to {{ configuredChannels.map((channel) => channel.name).join(', ') }}.
          </p>
          <p v-else-if="notificationStatus && !notificationStatus.enabled" class="panel-note muted">
            Turned off.
          </p>
          <p v-else class="panel-note muted">
            Not set up. Add Discord, ntfy or a webhook in Settings.
          </p>
        </section>
      </div>
    </div>
  </div>
</template>
