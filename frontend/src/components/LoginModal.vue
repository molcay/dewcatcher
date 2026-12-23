<script setup lang="ts">
import RFB from '@novnc/novnc'
import { computed, nextTick, onBeforeUnmount, onMounted, ref } from 'vue'

import {
  closeAuthSession,
  getAuthSession,
  getStore,
  type AuthSession,
  type Store,
} from '../api/client'
import { useToasts } from '../composables/useToasts'
import { formatCountdown, humanize } from '../lib/format'
import UiIcon from './UiIcon.vue'

const props = defineProps<{
  session: AuthSession
}>()

const emit = defineEmits<{
  (event: 'close'): void
  (event: 'verified', runId: string | null): void
}>()

const { push } = useToasts()

const current = ref<AuthSession>(props.session)
const store = ref<Store | null>(null)
const screenEl = ref<HTMLDivElement | null>(null)
const loading = ref(true)
const loadError = ref<string | null>(null)
const closing = ref(false)
const closeError = ref<string | null>(null)
const connectionState = ref<'connecting' | 'connected' | 'disconnected' | 'error'>('connecting')
const connectionMessage = ref('Connecting to the remote login desktop…')
const remaining = ref(formatCountdown(props.session.expires_at))
const copied = ref(false)

let rfb: RFB | null = null
let rfbClosed = false
let countdownTimer: number | undefined
let copyTimer: number | undefined
let disconnectedByUs = false

const storeName = computed(() => store.value?.display_name ?? humanize(current.value.store_id))
const isActive = computed(() => current.value.status === 'active')
const expired = computed(() => remaining.value === 'expired')

function updateCountdown(): void {
  remaining.value = formatCountdown(current.value.expires_at)
}

function cleanupRfb(): void {
  disconnectedByUs = true
  if (rfb) {
    const instance = rfb
    rfb = null
    if (!rfbClosed) {
      try {
        instance.disconnect()
      } catch {
        // The socket may already be closed.
      }
    }
  }
  if (screenEl.value) {
    screenEl.value.replaceChildren()
  }
}

function connect(): void {
  if (!screenEl.value || !isActive.value || !current.value.vnc_password) return
  cleanupRfb()
  disconnectedByUs = false
  rfbClosed = false
  connectionState.value = 'connecting'
  connectionMessage.value = 'Connecting to the remote login desktop…'
  const protocol = window.location.protocol === 'https:' ? 'wss:' : 'ws:'
  const url = `${protocol}//${window.location.host}${current.value.websockify_path}`
  try {
    const instance = new RFB(screenEl.value, url, {
      credentials: { password: current.value.vnc_password },
      wsProtocols: ['binary'],
    })
    rfb = instance
    instance.scaleViewport = true
    instance.focusOnClick = true
    instance.addEventListener('connect', () => {
      if (rfb !== instance) return
      connectionState.value = 'connected'
      connectionMessage.value = 'Connected'
    })
    instance.addEventListener('credentialsrequired', () => {
      if (rfb !== instance) return
      instance.sendCredentials({ password: current.value.vnc_password ?? '' })
    })
    instance.addEventListener('securityfailure', (event) => {
      if (rfb !== instance) return
      const detail = (event as CustomEvent<{ reason?: string }>).detail
      connectionState.value = 'error'
      connectionMessage.value = detail?.reason
        ? `VNC authentication failed: ${detail.reason}`
        : 'VNC authentication failed.'
    })
    instance.addEventListener('disconnect', (event) => {
      if (rfb !== instance) return
      rfbClosed = true
      if (disconnectedByUs) return
      const detail = (event as CustomEvent<{ clean?: boolean }>).detail
      if (detail?.clean) {
        connectionState.value = 'disconnected'
        connectionMessage.value = 'The VNC connection was closed.'
      } else {
        connectionState.value = 'error'
        connectionMessage.value =
          'The VNC connection was lost. The login session may have expired or closed.'
      }
    })
  } catch (err) {
    connectionState.value = 'error'
    connectionMessage.value = err instanceof Error ? err.message : String(err)
  }
}

// X11 key codes for Chrome's own zoom shortcuts.
const ZOOM_KEYS = {
  out: [0x2d, 'Minus'],
  reset: [0x30, 'Digit0'],
  in: [0x3d, 'Equal'],
} as const

function zoom(direction: keyof typeof ZOOM_KEYS): void {
  if (!rfb || connectionState.value !== 'connected') return
  const [keysym, code] = ZOOM_KEYS[direction]
  rfb.sendKey(0xffe3, 'ControlLeft', true)
  rfb.sendKey(keysym, code)
  rfb.sendKey(0xffe3, 'ControlLeft', false)
  rfb.focus()
}

async function loadSession(): Promise<void> {
  loading.value = true
  loadError.value = null
  try {
    const [session, storeInfo] = await Promise.all([
      getAuthSession(props.session.id),
      getStore(props.session.store_id),
    ])
    current.value = session
    store.value = storeInfo
    updateCountdown()
  } catch (err) {
    loadError.value = err instanceof Error ? err.message : String(err)
    loading.value = false
    return
  }
  loading.value = false
  if (current.value.status !== 'active' || !current.value.vnc_password) {
    loadError.value = `This login session is ${current.value.status} and can no longer be opened.`
    return
  }
  await nextTick()
  connect()
}

function hide(): void {
  if (closing.value) return
  emit('close')
}

async function copyPassword(): Promise<void> {
  if (!current.value.vnc_password) return
  try {
    await navigator.clipboard.writeText(current.value.vnc_password)
    copied.value = true
    if (copyTimer !== undefined) window.clearTimeout(copyTimer)
    copyTimer = window.setTimeout(() => {
      copied.value = false
    }, 2000)
  } catch {
    push('Could not copy the VNC password from this browser.', 'error')
  }
}

async function closeAndVerify(): Promise<void> {
  if (closing.value || !isActive.value) return
  closing.value = true
  closeError.value = null
  connectionMessage.value = 'Saving browser cookies and closing the login container…'
  try {
    const result = await closeAuthSession(current.value.id)
    current.value = result
    cleanupRfb()
    if (result.verification_run_id) {
      push('Login saved. A verification run has been queued.', 'success')
      emit('verified', result.verification_run_id)
    } else {
      push('Login session closed.', 'success')
      emit('verified', null)
    }
  } catch (err) {
    closeError.value = err instanceof Error ? err.message : String(err)
    closing.value = false
    try {
      current.value = await getAuthSession(current.value.id)
    } catch {
      // Keep the last known session state if the refresh fails.
    }
    if (isActive.value && !rfb) {
      await nextTick()
      connect()
    }
  }
}

function onKeydown(event: KeyboardEvent): void {
  if (event.key === 'Escape') hide()
}

onMounted(() => {
  window.addEventListener('keydown', onKeydown)
  countdownTimer = window.setInterval(updateCountdown, 1000)
  void loadSession()
})

onBeforeUnmount(() => {
  window.removeEventListener('keydown', onKeydown)
  if (countdownTimer !== undefined) window.clearInterval(countdownTimer)
  if (copyTimer !== undefined) window.clearTimeout(copyTimer)
  cleanupRfb()
})
</script>

<template>
  <div class="modal-backdrop" role="presentation" @mousedown.self="hide">
    <section
      class="modal modal-xl login-modal"
      role="dialog"
      aria-modal="true"
      aria-label="Interactive login"
    >
      <header class="modal-header">
        <div>
          <h2>Sign in to {{ storeName }}</h2>
        </div>
        <button
          class="icon-button"
          type="button"
          aria-label="Hide login window"
          :disabled="closing"
          @click="hide"
        >
          <UiIcon name="close" />
        </button>
      </header>

      <div class="login-toolbar">
        <span class="connection-chip" :class="connectionState">
          <span class="dot" />
          <template v-if="connectionState === 'connected'">Connected</template>
          <template v-else-if="connectionState === 'connecting'">Connecting…</template>
          <template v-else-if="connectionState === 'disconnected'">Disconnected</template>
          <template v-else>Connection error</template>
        </span>
        <span class="muted">
          Expires in <strong class="mono">{{ remaining }}</strong>
        </span>
        <div class="toolbar-spacer" />
        <div v-if="connectionState === 'connected'" class="row-actions" role="group" aria-label="Page size">
          <button class="button subtle small" type="button" aria-label="Smaller" @click="zoom('out')">−</button>
          <button class="button subtle small" type="button" title="Normal size" @click="zoom('reset')">100%</button>
          <button class="button subtle small" type="button" aria-label="Larger" @click="zoom('in')">+</button>
        </div>
        <button
          v-if="current.vnc_password && isActive"
          class="button subtle small"
          type="button"
          @click="copyPassword"
        >
          {{ copied ? 'Copied' : 'Copy VNC password' }}
        </button>
        <button
          v-if="isActive && !closing && ['disconnected', 'error'].includes(connectionState)"
          class="button subtle small"
          type="button"
          @click="connect"
        >
          Reconnect
        </button>
      </div>

      <div class="vnc-stage">
        <div ref="screenEl" class="vnc-screen" />

        <div v-if="loading" class="vnc-overlay">
          <span class="spinner large" />
          <p>Loading the login desktop…</p>
        </div>
        <div v-else-if="loadError" class="vnc-overlay error-state">
          <UiIcon name="alert" :size="28" />
          <p>{{ loadError }}</p>
          <button class="button subtle" type="button" @click="hide">Close</button>
        </div>
        <div v-else-if="!isActive" class="vnc-overlay">
          <UiIcon name="clock" :size="28" />
          <p>The login session is {{ current.status }}.</p>
          <button class="button subtle" type="button" @click="hide">Close</button>
        </div>
        <div v-else-if="connectionState !== 'connected'" class="vnc-overlay soft">
          <span v-if="connectionState === 'connecting'" class="spinner large" />
          <UiIcon v-else name="alert" :size="28" />
          <p>{{ connectionMessage }}</p>
          <button
            v-if="connectionState === 'error' || connectionState === 'disconnected'"
            class="button subtle"
            type="button"
            @click="connect"
          >
            Reconnect
          </button>
        </div>
      </div>

      <footer class="modal-footer login-footer">
        <div class="login-note">
          <p>
            Log in using the browser above. When you’re done, choose
            <strong>Finish login &amp; verify</strong> to save it and check that it worked.
          </p>
          <p v-if="expired" class="warning-text">
            This login has expired and will close shortly.
          </p>
          <p v-if="closeError" class="error-banner">
            <UiIcon name="alert" :size="16" />
            {{ closeError }}
          </p>
        </div>
        <div class="modal-actions">
          <button class="button subtle" type="button" :disabled="closing" @click="hide">
            Hide
          </button>
          <button
            class="button primary"
            type="button"
            :disabled="closing || !isActive || expired"
            @click="closeAndVerify"
          >
            <span v-if="closing" class="spinner" />
            {{ closing ? 'Saving cookies…' : 'Finish login & verify' }}
          </button>
        </div>
      </footer>
    </section>
  </div>
</template>
