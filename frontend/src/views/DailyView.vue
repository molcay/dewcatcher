<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, ref, watch } from 'vue'

import {
  claimDaily,
  deleteDailyAccount,
  deleteDailySite,
  getDailyClaims,
  getSchedule,
  startDailyClaimer,
  startDailySignIn,
  stopDailyClaimer,
  type DailyAccount,
  type DailyClaims,
  type DailySite,
  type Schedule,
} from '../api/client'
import DailyAccountForm from '../components/DailyAccountForm.vue'
import DailyHistory from '../components/DailyHistory.vue'
import DailySignInWindow from '../components/DailySignInWindow.vue'
import DailySiteForm from '../components/DailySiteForm.vue'
import UiIcon from '../components/UiIcon.vue'
import { useToasts } from '../composables/useToasts'
import { dailyResult, isDailyClaimOutdated, needsDailySignIn } from '../lib/daily'
import { formatDateTime, formatRelative } from '../lib/format'
import { nextRunLabel } from '../lib/schedule'

const props = defineProps<{
  refreshToken: number
}>()

const emit = defineEmits<{
  (event: 'navigate', view: string): void
}>()

const { push } = useToasts()

const page = ref<DailyClaims | null>(null)
const schedule = ref<Schedule | null>(null)
const error = ref<string | null>(null)
/** What was just clicked: start, stop, claim, or the id of an account being opened. */
const busy = ref<string | null>(null)
const siteForm = ref<{ site: DailySite | null } | null>(null)
const accountForm = ref<{ site: DailySite; account: DailyAccount | null } | null>(null)
const history = ref<{ site: DailySite; account: DailyAccount } | null>(null)
const openSignIn = ref<string | null>(null)

let timer: number | undefined
let latestLoad = 0

const accounts = computed(() => page.value?.sites.flatMap((site) => site.accounts) ?? [])
// Its one browser is used for a claim or a sign-in, never both.
const browserBusy = computed(
  () => busy.value !== null || Boolean(page.value?.busy) || Boolean(page.value?.run_active),
)
const signIn = computed(() => {
  const current = page.value?.sign_in
  return current && current.id === openSignIn.value ? current : null
})
const status = computed(() =>
  page.value?.status === 'running'
    ? { label: 'Running', className: 'status-succeeded' }
    : { label: 'Not working', className: 'status-failed' },
)
const nextRun = computed(() => {
  if (!schedule.value) return ''
  return schedule.value.cron ? nextRunLabel(schedule.value) : 'Only when you start it'
})

function labelOf(accountId: string): string {
  const site = page.value?.sites.find((item) => item.accounts.some(({ id }) => id === accountId))
  const account = site?.accounts.find(({ id }) => id === accountId)
  return site && account ? `${site.name}, ${account.label}` : ''
}

function accountState(account: DailyAccount): [string, string] {
  const job = page.value?.busy
  if (job?.account_id === account.id) {
    return [job.kind === 'claim' ? 'Claiming' : 'Signing in', 'status-running']
  }
  if (page.value?.waiting.includes(account.id)) return ['Waiting', 'status-queued']
  if (!account.enabled) return ['Off', 'status-stopped']
  if (needsDailySignIn(account)) return ['Needs sign-in', 'status-needs_auth']
  // Signed in again since the last claim.
  if (!account.last_claim || account.last_claim.result === 'needs_sign_in') return ['Ready', 'status-stopped']
  return dailyResult(account.last_claim)
}

async function load(): Promise<void> {
  window.clearTimeout(timer)
  const id = ++latestLoad
  try {
    const [claims, plan] = await Promise.all([getDailyClaims(), getSchedule()])
    if (id !== latestLoad) return
    page.value = claims
    schedule.value = plan
    error.value = null
  } catch (err) {
    if (id !== latestLoad) return
    error.value = err instanceof Error ? err.message : String(err)
  }
  const active = page.value?.busy || page.value?.run_active
  timer = window.setTimeout(() => void load(), active ? 1500 : 15000)
}

async function act(key: string, action: () => Promise<unknown>): Promise<void> {
  if (busy.value) return
  busy.value = key
  try {
    await action()
  } catch (err) {
    push(err instanceof Error ? err.message : String(err), 'error', 7000)
  } finally {
    await load()
    busy.value = null
  }
}

function startSignIn(account: DailyAccount): void {
  const clamp = (value: number, min: number, max: number) =>
    Math.round(Math.min(max, Math.max(min, value)))
  void act(account.id, async () => {
    const started = await startDailySignIn(account.id, {
      // The browser can't be narrower than 500. A phone shows it scaled down a little.
      width: clamp(window.innerWidth - 32, 500, 1600),
      height: clamp(window.innerHeight - 190, 450, 1100),
    })
    openSignIn.value = started.id
  })
}

function removeAccount(site: DailySite, account: DailyAccount): void {
  if (window.confirm(`Remove ${account.label} from ${site.name}, along with its saved sign-in?`)) {
    void act('remove', () => deleteDailyAccount(account.id))
  }
}

function removeSite(site: DailySite): void {
  if (window.confirm(`Remove ${site.name}, along with all its accounts and saved sign-ins?`)) {
    void act('remove', () => deleteDailySite(site.id))
  }
}

function handleSaved(): void {
  siteForm.value = null
  accountForm.value = null
  void load()
}

watch(
  () => props.refreshToken,
  () => void load(),
)
onMounted(() => void load())
onBeforeUnmount(() => {
  latestLoad += 1
  window.clearTimeout(timer)
})
</script>

<template>
  <div class="view-stack">
    <div class="view-heading">
      <div>
        <h1>Daily</h1>
        <p class="view-subtitle">Visits your websites once a day and clicks their “Claim” button.</p>
      </div>
      <div v-if="page && !['off', 'no_image'].includes(page.status)" class="heading-actions">
        <span class="status-pill" :class="status.className">{{ status.label }}</span>
        <button
          class="button"
          type="button"
          :disabled="busy !== null"
          @click="act('stop', stopDailyClaimer)"
        >
          {{ busy === 'stop' ? 'Turning off…' : 'Turn off' }}
        </button>
      </div>
    </div>

    <div v-if="error || page?.error" class="error-banner" role="alert">
      <UiIcon name="alert" :size="17" />
      <span>{{ error ?? page?.error }}</span>
      <button class="button small" type="button" @click="load">Retry</button>
    </div>

    <div v-if="!page && !error" class="loading-row"><span class="spinner" /> Loading…</div>

    <section v-if="page?.status === 'no_image'" class="panel empty-panel">
      <h2>Daily claims aren’t set up</h2>
      <p class="muted">
        Add the image of Daily Claimer to <code>.env</code>, then run <code>docker compose up -d</code>:
      </p>
      <p><code>DAILY_CLAIMER_IMAGE=registry.example.com/daily-claimer:0.1</code></p>
    </section>

    <section v-if="page?.status === 'off'" class="panel empty-panel">
      <h2>Daily claims are off</h2>
      <p class="muted">
        Turning them on downloads Daily Claimer and starts it on this server. Then you add your
        websites and sign in to them in a browser window here. Passwords are never saved.
      </p>
      <p class="muted">
        Many websites, above all torrent trackers, ban automation or more than one account per
        person. Check their rules first: you could lose your account.
      </p>
      <div class="chip-row">
        <button
          class="button primary"
          type="button"
          :disabled="busy !== null"
          @click="act('start', startDailyClaimer)"
        >
          {{ busy === 'start' ? 'Starting, this can take a few minutes…' : 'Turn on' }}
        </button>
      </div>
    </section>

    <template v-if="page?.status === 'running'">
      <section v-if="!page.sites.length" class="panel empty-panel">
        <h2>No websites yet</h2>
        <p class="muted">Add a website, then an account, and sign in to it.</p>
        <div class="chip-row">
          <button class="button primary" type="button" @click="siteForm = { site: null }">Add a website</button>
        </div>
      </section>

      <section v-else class="panel">
        <header class="panel-header">
          <h2>{{ nextRun }}</h2>
          <button class="text-button" type="button" @click="emit('navigate', 'stores')">Change</button>
        </header>
        <div class="miner-row">
          <div class="row-name muted">
            The stores and daily claims share one schedule. It claims each account once a day at most.
            <template v-if="page.vpn">Websites are only opened through the VPN.</template>
          </div>
          <div class="row-actions">
            <button class="button small" type="button" @click="siteForm = { site: null }">Add a website</button>
            <button
              class="button small"
              type="button"
              :disabled="browserBusy || !accounts.length"
              @click="act('claim', () => claimDaily())"
            >
              {{ page.run_active ? 'Claiming…' : 'Claim all now' }}
            </button>
          </div>
        </div>
      </section>

      <section v-for="site in page.sites" :key="site.id" class="panel">
        <header class="panel-header">
          <h2>{{ site.name }}</h2>
          <div class="row-actions">
            <button
              class="button small"
              type="button"
              :aria-label="`Add an account for ${site.name}`"
              @click="accountForm = { site, account: null }"
            >
              Add account
            </button>
            <button class="button small" type="button" :aria-label="`Edit ${site.name}`" @click="siteForm = { site }">
              Edit
            </button>
            <button
              class="button small"
              type="button"
              :aria-label="`Remove ${site.name}`"
              :disabled="busy !== null"
              @click="removeSite(site)"
            >
              Remove
            </button>
          </div>
        </header>
        <p v-if="!site.accounts.length" class="panel-note muted">No accounts yet.</p>
        <div v-for="account in site.accounts" :key="account.id" class="miner-row" :data-account="account.label">
          <div class="row-name">
            <div class="cell-title">{{ account.label }}</div>
            <div v-if="account.last_claim && !isDailyClaimOutdated(account)" class="cell-sub">
              <span :title="formatDateTime(account.last_claim.started_at)">
                {{ formatRelative(account.last_claim.started_at) }}
              </span>
              <template v-if="account.last_claim.message"> · {{ account.last_claim.message }}</template>
            </div>
          </div>
          <span class="status-pill" :class="accountState(account)[1]">{{ accountState(account)[0] }}</span>
          <div class="row-actions">
            <button
              v-if="page.sign_in && page.busy?.kind === 'sign_in' && page.busy.account_id === account.id"
              class="button small"
              type="button"
              @click="openSignIn = page.sign_in.id"
            >
              Show window
            </button>
            <button
              v-else
              class="button small"
              :class="{ 'warning-action': needsDailySignIn(account) }"
              type="button"
              :disabled="browserBusy"
              @click="startSignIn(account)"
            >
              {{ busy === account.id ? 'Opening…' : 'Sign in' }}
            </button>
            <button
              class="button small"
              type="button"
              :disabled="browserBusy || !account.enabled || needsDailySignIn(account)"
              @click="act('claim', () => claimDaily(account.id))"
            >
              Claim now
            </button>
            <button
              v-if="account.last_claim"
              class="button small"
              type="button"
              @click="history = { site, account }"
            >
              History
            </button>
            <button class="button small" type="button" @click="accountForm = { site, account }">Edit</button>
            <button
              class="button small"
              type="button"
              :disabled="busy !== null"
              @click="removeAccount(site, account)"
            >
              Remove
            </button>
          </div>
        </div>
      </section>
    </template>

    <DailySiteForm v-if="siteForm" :site="siteForm.site" @close="siteForm = null" @saved="handleSaved" />
    <DailyAccountForm
      v-if="accountForm"
      :site="accountForm.site"
      :account="accountForm.account"
      @close="accountForm = null"
      @saved="handleSaved"
    />
    <DailyHistory
      v-if="history"
      :account="history.account"
      :site-name="history.site.name"
      @close="history = null"
    />
    <DailySignInWindow
      v-if="signIn"
      :key="signIn.id"
      :sign-in="signIn"
      :label="labelOf(signIn.account_id)"
      @close="openSignIn = null"
      @changed="load"
    />
  </div>
</template>
