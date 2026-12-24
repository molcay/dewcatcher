<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, ref, watch } from 'vue'

import {
  addMinerGame,
  getMiner,
  removeMinerAccount,
  searchMinerGames,
  setMinerAccountEnabled,
  setMinerGames,
  startMiner,
  stopMiner,
  type DropWorkerPlatform,
  type Miner,
  type MinerAccount,
  type MinerGame,
} from '../api/client'
import MinerSignIn from '../components/MinerSignIn.vue'
import UiIcon from '../components/UiIcon.vue'
import { useToasts } from '../composables/useToasts'
import { formatDateTime, formatRelative, humanize } from '../lib/format'

const props = defineProps<{
  refreshToken: number
}>()

const { push } = useToasts()

const miner = ref<Miner | null>(null)
const error = ref<string | null>(null)
const busy = ref<string | null>(null)
const signIn = ref<{ platform: DropWorkerPlatform; accountId: string | null } | null>(null)
const newGame = ref('')
const suggestions = ref<string[]>([])

let pollTimer: number | undefined
let searchTimer: number | undefined
let latestLoad = 0

const running = computed(() => miner.value?.status === 'running')
const status = computed(() => {
  switch (miner.value?.status) {
    case 'running':
      return { label: 'Running', className: 'status-succeeded' }
    case 'unavailable':
      return { label: 'Not answering', className: 'status-needs_auth' }
    case 'failed':
      return { label: 'Failed', className: 'status-failed' }
    default:
      return { label: 'Off', className: 'status-stopped' }
  }
})

const STATES: Record<string, [string, string]> = {
  picking: ['Looking for a drop', 'status-running'],
  starting: ['Starting', 'status-running'],
  watching: ['Watching', 'status-succeeded'],
  force_watching: ['Watching', 'status-succeeded'],
  claiming: ['Claiming', 'status-succeeded'],
  awaiting_connect: ['Needs a linked game account', 'status-needs_auth'],
  no_games: ['No games to mine', 'status-stopped'],
  no_channels: ['No live channel', 'status-stopped'],
}

function accountState(account: MinerAccount): [string, string] {
  if (account.needs_login) return ['Needs sign-in', 'status-needs_auth']
  if (!account.enabled) return ['Paused', 'status-stopped']
  return STATES[account.state] ?? ['Waiting for drops', 'status-stopped']
}

function gameNote(game: MinerGame): string {
  if (!game.campaigns.length) {
    return miner.value?.accounts.length ? 'No drops found right now' : 'Add an account to find drops'
  }
  const platforms = [...new Set(game.campaigns.map((item) => humanize(item.platform)))]
  return `Drops on ${platforms.join(' and ')}`
}

async function load(): Promise<void> {
  const id = ++latestLoad
  try {
    const result = await getMiner()
    if (id !== latestLoad) return
    miner.value = result
    error.value = null
  } catch (err) {
    if (id === latestLoad) error.value = err instanceof Error ? err.message : String(err)
  }
}

async function run(key: string, action: () => Promise<unknown>): Promise<boolean> {
  if (busy.value) return false
  busy.value = key
  try {
    await action()
    return true
  } catch (err) {
    push(err instanceof Error ? err.message : String(err), 'error', 7000)
    return false
  } finally {
    await load()
    busy.value = null
  }
}

function removeAccount(account: MinerAccount): void {
  if (window.confirm(`Remove ${account.name || 'this account'} and its saved login?`)) {
    void run('account', () => removeMinerAccount(account.id))
  }
}

function moveGame(index: number, offset: number): void {
  const ids = miner.value!.games.map((game) => game.id)
  ids.splice(index + offset, 0, ...ids.splice(index, 1))
  void run('games', () => setMinerGames(ids))
}

function removeGame(id: string): void {
  const ids = miner.value!.games.map((game) => game.id).filter((other) => other !== id)
  void run('games', () => setMinerGames(ids))
}

async function addGame(): Promise<void> {
  const name = newGame.value.trim()
  if (name && (await run('games', () => addMinerGame(name)))) newGame.value = ''
}

function handleSignedIn(message: string): void {
  signIn.value = null
  push(message, 'success')
  void load()
}

function handleSignInClosed(): void {
  signIn.value = null
  void load()
}

watch(newGame, (value) => {
  window.clearTimeout(searchTimer)
  const query = value.trim()
  if (query.length < 2 || suggestions.value.includes(query)) return
  searchTimer = window.setTimeout(async () => {
    try {
      const found = await searchMinerGames(query)
      if (newGame.value.trim() === query) suggestions.value = found
    } catch {
      // Suggestions are a convenience, the name can still be typed.
    }
  }, 300)
})

watch(
  () => props.refreshToken,
  () => void load(),
)

onMounted(() => {
  void load()
  pollTimer = window.setInterval(() => {
    if (!busy.value) void load()
  }, 10000)
})

onBeforeUnmount(() => {
  window.clearInterval(pollTimer)
  window.clearTimeout(searchTimer)
})
</script>

<template>
  <div class="view-stack">
    <div class="view-heading">
      <div>
        <h1>Miner</h1>
        <p class="view-subtitle">
          Watches Twitch and Kick streams for you and claims the drops, around the clock.
        </p>
      </div>
      <div v-if="miner && miner.status !== 'off'" class="heading-actions">
        <span class="status-pill" :class="status.className">{{ status.label }}</span>
        <button class="button" type="button" :disabled="busy !== null" @click="run('stop', stopMiner)">
          {{ busy === 'stop' ? 'Turning off…' : 'Turn off' }}
        </button>
      </div>
    </div>

    <div v-if="error || miner?.error" class="error-banner" role="alert">
      <UiIcon name="alert" :size="17" />
      <span>{{ error ?? miner?.error }}</span>
      <button class="button small" type="button" @click="load">Retry</button>
    </div>

    <div v-if="!miner && !error" class="loading-row"><span class="spinner" /> Loading…</div>

    <section v-if="miner?.status === 'off'" class="panel empty-panel">
      <h2>The miner is off</h2>
      <p class="muted">
        Turning it on downloads GrubDrops and starts it on this server. Then you add your accounts
        and the games you want. If another miner uses the same accounts, stop that one first.
      </p>
      <p class="muted">
        Automated watching is against the rules of Twitch and Kick. They could ban your account, and
        you could lose it for good.
      </p>
      <div class="chip-row">
        <button
          class="button primary"
          type="button"
          :disabled="busy !== null"
          @click="run('start', startMiner)"
        >
          {{ busy === 'start' ? 'Starting, this can take a minute…' : 'Turn on' }}
        </button>
      </div>
    </section>

    <template v-if="miner && running">
      <section class="panel">
        <header class="panel-header">
          <h2>Accounts</h2>
          <div class="row-actions">
            <button class="button small" type="button" @click="signIn = { platform: 'twitch', accountId: null }">
              Add Twitch
            </button>
            <button class="button small" type="button" @click="signIn = { platform: 'kick', accountId: null }">
              Add Kick
            </button>
          </div>
        </header>
        <p v-if="!miner.accounts.length" class="panel-note muted">
          No accounts yet. Add one to start collecting drops.
        </p>
        <div v-for="account in miner.accounts" :key="account.id" class="miner-row">
          <div class="row-name">
            <div class="cell-title">{{ account.name || 'New account' }}</div>
            <div class="cell-sub">
              {{ humanize(account.platform) }}
              <template v-if="account.channel"> · watching {{ account.channel }}</template>
            </div>
            <template v-if="account.current">
              <progress
                class="miner-progress"
                :value="account.current.minutes"
                :max="account.current.required_minutes || 1"
                :aria-label="`Progress of ${account.current.reward}`"
              />
              <div class="cell-sub">
                {{ account.current.reward }} ({{ account.current.game }}),
                {{ account.current.minutes }} of {{ account.current.required_minutes }} min
              </div>
            </template>
          </div>
          <span class="status-pill" :class="accountState(account)[1]">{{ accountState(account)[0] }}</span>
          <div class="row-actions">
            <button
              v-if="account.needs_login"
              class="button small warning-action"
              type="button"
              @click="signIn = { platform: account.platform, accountId: account.id }"
            >
              Sign in
            </button>
            <button
              v-else
              class="button small"
              type="button"
              :disabled="busy !== null"
              @click="run('account', () => setMinerAccountEnabled(account.id, !account.enabled))"
            >
              {{ account.enabled ? 'Pause' : 'Resume' }}
            </button>
            <button class="button small" type="button" :disabled="busy !== null" @click="removeAccount(account)">
              Remove
            </button>
          </div>
        </div>
      </section>

      <section class="panel">
        <header class="panel-header">
          <div>
            <h2>Games</h2>
            <p class="panel-subtitle">The miner starts at the top of this list.</p>
          </div>
        </header>
        <p v-if="!miner.games.length" class="panel-note muted">No games yet. Add the ones you play.</p>
        <div v-for="(game, index) in miner.games" :key="game.id" class="miner-row">
          <div class="row-name">
            <div class="cell-title">{{ game.name }}</div>
            <div class="cell-sub">{{ gameNote(game) }}</div>
            <div
              v-for="link in game.needs_link"
              :key="`${link.account_name}:${link.url}`"
              class="cell-sub warning-text"
            >
              {{ link.account_name }} must be linked to the game first.
              <a v-if="link.url" :href="link.url" target="_blank" rel="noopener noreferrer">Link it</a>
            </div>
          </div>
          <div class="row-actions">
            <button
              class="button small"
              type="button"
              :aria-label="`Move ${game.name} up`"
              :disabled="busy !== null || index === 0"
              @click="moveGame(index, -1)"
            >
              Up
            </button>
            <button
              class="button small"
              type="button"
              :aria-label="`Move ${game.name} down`"
              :disabled="busy !== null || index === miner.games.length - 1"
              @click="moveGame(index, 1)"
            >
              Down
            </button>
            <button
              class="button small"
              type="button"
              :aria-label="`Remove ${game.name}`"
              :disabled="busy !== null"
              @click="removeGame(game.id)"
            >
              Remove
            </button>
          </div>
        </div>
        <form class="miner-add" @submit.prevent="addGame">
          <input
            v-model="newGame"
            class="input"
            list="miner-game-suggestions"
            placeholder="Game name"
            aria-label="Game to add"
            maxlength="200"
            autocomplete="off"
          />
          <datalist id="miner-game-suggestions">
            <option v-for="name in suggestions" :key="name" :value="name" />
          </datalist>
          <button class="button" type="submit" :disabled="busy !== null || !newGame.trim()">Add game</button>
        </form>
      </section>

      <section class="panel">
        <header class="panel-header">
          <h2>Claimed drops</h2>
          <span v-if="miner.drop_total" class="panel-subtitle">{{ miner.drop_total }} in total</span>
        </header>
        <p v-if="!miner.drops.length" class="panel-note muted">Nothing claimed yet.</p>
        <div v-for="(drop, index) in miner.drops" :key="index" class="compact-row">
          <span class="row-name">
            {{ drop.name }}
            <span class="cell-sub">{{ drop.game }} · {{ drop.account_name }}</span>
            <code v-if="drop.code"> {{ drop.code }}</code>
            <span v-else-if="drop.has_code" class="cell-sub"> · has a code, turn on sign-in to see it</span>
          </span>
          <span class="row-time" :title="formatDateTime(drop.claimed_at)">
            {{ formatRelative(drop.claimed_at) }}
          </span>
        </div>
      </section>
    </template>

    <MinerSignIn
      v-if="signIn"
      :platform="signIn.platform"
      :account-id="signIn.accountId"
      @close="handleSignInClosed"
      @done="handleSignedIn"
    />
  </div>
</template>
