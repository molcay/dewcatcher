<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, ref, watch } from 'vue'

import {
  getAuthStatus,
  getHealth,
  listAuthSessions,
  listDropWorkers,
  logout,
  startStoreLogin,
  type AuthSession,
  type AuthStatus,
  type Health,
} from './api/client'
import LoginModal from './components/LoginModal.vue'
import LoginScreen from './components/LoginScreen.vue'
import RunLogModal from './components/RunLogModal.vue'
import ToastHost from './components/ToastHost.vue'
import { useToasts } from './composables/useToasts'
import ClaimsView from './views/ClaimsView.vue'
import DailyView from './views/DailyView.vue'
import DashboardView from './views/DashboardView.vue'
import DropWorkersView from './views/DropWorkersView.vue'
import MinerView from './views/MinerView.vue'
import RunsView from './views/RunsView.vue'
import SettingsView from './views/SettingsView.vue'
import StoresView from './views/StoresView.vue'

type ViewId =
  | 'dashboard'
  | 'stores'
  | 'runs'
  | 'claims'
  | 'miner'
  | 'daily'
  | 'drop-workers'
  | 'settings'

interface NavItem {
  id: ViewId
  label: string
}

const navItems: NavItem[] = [
  { id: 'dashboard', label: 'Overview' },
  { id: 'stores', label: 'Stores' },
  { id: 'miner', label: 'Miner' },
  { id: 'daily', label: 'Daily' },
  { id: 'runs', label: 'Runs' },
  { id: 'claims', label: 'Claims' },
  { id: 'drop-workers', label: 'Drop workers' },
  { id: 'settings', label: 'Settings' },
]

// Pages that moved, for old bookmarks.
const movedViews: Record<string, ViewId> = {
  'auth-sessions': 'stores',
  notifications: 'settings',
}

const validViews = new Set<string>(navItems.map((item) => item.id))

// Drop workers come from a config file most people don't have.
const hasDropWorkers = ref(false)
const visibleNavItems = computed(() =>
  navItems.filter(
    (item) =>
      item.id !== 'drop-workers' || hasDropWorkers.value || activeView.value === 'drop-workers',
  ),
)

const { push } = useToasts()

const activeView = ref<ViewId>('dashboard')
const authStatus = ref<AuthStatus | null>(null)
const authLoading = ref(true)
const authError = ref<string | null>(null)
const sessionNotice = ref<string | null>(null)
const signingOut = ref(false)
const health = ref<Health | null>(null)
const healthError = ref<string | null>(null)
const healthChecking = ref(false)
const refreshToken = ref(0)
const loginSession = ref<AuthSession | null>(null)
const openRunId = ref<string | null>(null)
const claimsStoreFilter = ref('')

let healthTimer: number | undefined

function normalizeView(value: string | null): ViewId {
  if (value && movedViews[value]) return movedViews[value]
  return value && validViews.has(value) ? (value as ViewId) : 'dashboard'
}

function syncUrl(mode: 'push' | 'replace' = 'push'): void {
  const params = new URLSearchParams()
  if (activeView.value !== 'dashboard') params.set('view', activeView.value)
  if (activeView.value === 'claims' && claimsStoreFilter.value) {
    params.set('store', claimsStoreFilter.value)
  }
  const query = params.toString()
  const url = query ? `/?${query}` : '/'
  if (mode === 'push') {
    window.history.pushState({}, '', url)
  } else {
    window.history.replaceState({}, '', url)
  }
}

function navigate(view: string): void {
  if (!validViews.has(view)) return
  activeView.value = view as ViewId
  claimsStoreFilter.value = ''
  syncUrl('push')
}

function refreshAll(): void {
  refreshToken.value += 1
  void loadHealth()
}

function startHealthPolling(): void {
  if (healthTimer === undefined) {
    healthTimer = window.setInterval(() => void loadHealth(), 30000)
  }
  void loadHealth()
  void loadDropWorkers()
}

function stopHealthPolling(): void {
  if (healthTimer !== undefined) {
    window.clearInterval(healthTimer)
    healthTimer = undefined
  }
}

async function initializeAuth(): Promise<void> {
  authLoading.value = true
  authError.value = null
  try {
    const status = await getAuthStatus()
    authStatus.value = status
    if (status.authenticated) {
      applyLocation()
      startHealthPolling()
    } else {
      stopHealthPolling()
      health.value = null
      healthError.value = null
    }
  } catch (err) {
    authStatus.value = null
    authError.value = err instanceof Error ? err.message : String(err)
    stopHealthPolling()
  } finally {
    authLoading.value = false
  }
}

function handleAuthenticated(status: AuthStatus): void {
  authStatus.value = status
  authError.value = null
  sessionNotice.value = null
  applyLocation()
  startHealthPolling()
}

function handleUnauthorized(): void {
  const current = authStatus.value
  if (!current?.auth_enabled || !current.authenticated) return
  authStatus.value = {
    ...current,
    authenticated: false,
    username: null,
    auth_method: null,
    session_expires_at: null,
  }
  sessionNotice.value =
    'You were signed out. Sign in again to carry on.'
  stopHealthPolling()
  health.value = null
  healthError.value = null
  loginSession.value = null
  openRunId.value = null
}

async function handleLogout(): Promise<void> {
  if (signingOut.value) return
  signingOut.value = true
  try {
    const status = await logout()
    authStatus.value = status
    sessionNotice.value = null
    stopHealthPolling()
    health.value = null
    healthError.value = null
    loginSession.value = null
    openRunId.value = null
  } catch (err) {
    push(err instanceof Error ? err.message : String(err), 'error', 7000)
  } finally {
    signingOut.value = false
  }
}

function openLogin(session: AuthSession): void {
  loginSession.value = session
}

function openRun(runId: string): void {
  openRunId.value = runId
}

function handleLoginClosed(): void {
  loginSession.value = null
  refreshAll()
}

function handleLoginVerified(runId: string | null): void {
  loginSession.value = null
  refreshAll()
  if (runId) {
    openRunId.value = runId
  }
}

async function handleLoginLink(storeId: string): Promise<void> {
  try {
    const active = await listAuthSessions({ status: 'active', limit: 200 })
    const existing = active.items.find((session) => session.store_id === storeId)
    if (existing) {
      loginSession.value = existing
      return
    }
    loginSession.value = await startStoreLogin(storeId)
  } catch (err) {
    push(err instanceof Error ? err.message : String(err), 'error', 7000)
  }
}

function applyLocation(): void {
  const params = new URLSearchParams(window.location.search)
  const view = normalizeView(params.get('view'))
  activeView.value = view
  claimsStoreFilter.value = view === 'claims' ? (params.get('store') ?? '') : ''

  const runId = params.get('run')
  const loginStore = params.get('login')
  if (runId || loginStore) {
    syncUrl('replace')
  }
  if (runId) {
    openRunId.value = runId
  }
  if (loginStore) {
    void handleLoginLink(loginStore)
  }
}

async function loadDropWorkers(): Promise<void> {
  try {
    hasDropWorkers.value = (await listDropWorkers({ limit: 1 })).total > 0
  } catch {
    // The page is still reachable by its address.
  }
}

async function loadHealth(): Promise<void> {
  healthChecking.value = true
  try {
    health.value = await getHealth()
    healthError.value = null
  } catch (err) {
    health.value = null
    healthError.value = err instanceof Error ? err.message : String(err)
  } finally {
    healthChecking.value = false
  }
}

watch(
  () => activeView.value,
  (view) => {
    const item = navItems.find((candidate) => candidate.id === view)
    document.title = item ? `${item.label} · Dewcatcher` : 'Dewcatcher'
  },
)

onMounted(() => {
  window.addEventListener('popstate', applyLocation)
  window.addEventListener('dewcatcher:unauthorized', handleUnauthorized)
  void initializeAuth()
})

onBeforeUnmount(() => {
  window.removeEventListener('popstate', applyLocation)
  window.removeEventListener('dewcatcher:unauthorized', handleUnauthorized)
  stopHealthPolling()
})
</script>

<template>
  <div v-if="authLoading" class="auth-screen">
    <section class="auth-card">
      <p class="wordmark">Dewcatcher</p>
      <p class="muted">Loading…</p>
    </section>
  </div>

  <div v-else-if="!authStatus && authError" class="auth-screen">
    <section class="auth-card">
      <p class="wordmark">Dewcatcher</p>
      <h1>Can’t reach the server</h1>
      <p class="auth-subtitle">{{ authError }}</p>
      <button class="button primary" type="button" @click="initializeAuth">Try again</button>
    </section>
  </div>

  <LoginScreen
    v-else-if="authStatus?.auth_enabled && !authStatus.authenticated"
    :setup="authStatus.setup_needed"
    :notice="sessionNotice"
    @authenticated="handleAuthenticated"
  />

  <div v-else class="app-shell">
    <header class="site-header">
      <div class="site-header-inner">
        <span class="wordmark">Dewcatcher</span>
        <nav class="site-nav" aria-label="Main navigation">
          <button
            v-for="item in visibleNavItems"
            :key="item.id"
            class="nav-item"
            :class="{ active: activeView === item.id }"
            type="button"
            :aria-current="activeView === item.id ? 'page' : undefined"
            @click="navigate(item.id)"
          >
            {{ item.label }}
          </button>
        </nav>
        <div class="header-side">
          <button
            v-if="healthError || (health && health.status !== 'ok')"
            class="api-down"
            type="button"
            :disabled="healthChecking"
            :title="healthError ?? undefined"
            @click="refreshAll"
          >
            {{ healthError ? 'Server unreachable' : `Server ${health?.status}` }}, retry
          </button>
          <template v-if="authStatus?.auth_enabled">
            <span>{{ authStatus.username }}</span>
            <button type="button" :disabled="signingOut" @click="handleLogout">Sign out</button>
          </template>
        </div>
      </div>
    </header>

    <main class="content">
      <DashboardView
        v-if="activeView === 'dashboard'"
        :refresh-token="refreshToken"
        @navigate="navigate"
        @open-login="openLogin"
        @open-run="openRun"
      />
      <StoresView
        v-else-if="activeView === 'stores'"
        :refresh-token="refreshToken"
        @open-login="openLogin"
        @open-run="openRun"
      />
      <RunsView
        v-else-if="activeView === 'runs'"
        :refresh-token="refreshToken"
        @open-run="openRun"
      />
      <ClaimsView
        v-else-if="activeView === 'claims'"
        :refresh-token="refreshToken"
        :initial-store="claimsStoreFilter"
        @open-run="openRun"
      />
      <MinerView v-else-if="activeView === 'miner'" :refresh-token="refreshToken" />
      <DailyView
        v-else-if="activeView === 'daily'"
        :refresh-token="refreshToken"
        @navigate="navigate"
      />
      <DropWorkersView
        v-else-if="activeView === 'drop-workers'"
        :refresh-token="refreshToken"
      />
      <SettingsView
        v-else-if="activeView === 'settings'"
        :refresh-token="refreshToken"
        :auth="authStatus"
        @open-run="openRun"
      />
    </main>

    <footer class="site-footer">
      <template v-if="health">
        <span>Dewcatcher {{ health.version }}</span>
        <span>Server {{ health.status }}</span>
        <span>Database {{ health.database }}</span>
        <span>Scheduler {{ health.scheduler_running ? 'running' : 'off' }}</span>
      </template>
      <span v-else-if="healthError">{{ healthError }}</span>
      <span v-else>Checking server…</span>
      <a href="/docs" target="_blank" rel="noreferrer">API docs</a>
    </footer>

    <LoginModal
      v-if="loginSession"
      :session="loginSession"
      @close="handleLoginClosed"
      @verified="handleLoginVerified"
    />
    <RunLogModal v-if="openRunId" :run-id="openRunId" @close="openRunId = null" />
  </div>

  <ToastHost />
</template>
