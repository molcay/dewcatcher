<script setup lang="ts">
import RFB from '@novnc/novnc'
import { computed, nextTick, onBeforeUnmount, onMounted, ref, watch } from 'vue'

import { finishDailySignIn, type DailySignIn } from '../api/client'
import { formatCountdown } from '../lib/format'
import UiIcon from './UiIcon.vue'

const props = defineProps<{
  signIn: DailySignIn
  label: string
}>()

const emit = defineEmits<{
  (event: 'close'): void
  (event: 'changed'): void
}>()

const screen = ref<HTMLDivElement | null>(null)
const typing = ref<HTMLInputElement | null>(null)
const showTyping = ref(false)
const connection = ref<'connecting' | 'connected' | 'lost'>('connecting')
const finishing = ref(false)
const error = ref<string | null>(null)
const remaining = ref(formatCountdown(props.signIn.expires_at))

let rfb: RFB | null = null
const timer = window.setInterval(() => {
  remaining.value = formatCountdown(props.signIn.expires_at)
}, 1000)

const isOpen = computed(() => props.signIn.status === 'open' && !finishing.value)

function disconnect(): void {
  const old = rfb
  rfb = null
  if (old && connection.value !== 'lost') old.disconnect()
}

function connect(): void {
  if (!screen.value) return
  disconnect()
  screen.value.replaceChildren()
  connection.value = 'connecting'
  const scheme = window.location.protocol === 'https:' ? 'wss' : 'ws'
  const address = `${scheme}://${window.location.host}/vnc/daily/${encodeURIComponent(props.signIn.id)}/screen`
  const view = new RFB(screen.value, address, { wsProtocols: ['binary'] })
  view.scaleViewport = true
  view.focusOnClick = true
  view.addEventListener('connect', () => {
    if (rfb !== view) return
    connection.value = 'connected'
    view.focus()
  })
  view.addEventListener('disconnect', () => {
    if (rfb !== view) return
    connection.value = 'lost'
    emit('changed')
  })
  rfb = view
}

// X11 key codes.
const BACKSPACE = 0xff08
const TAB = 0xff09
const ENTER = 0xff0d
const CONTROL = 0xffe3

function zoom(key: '-' | '='): void {
  if (!rfb) return
  rfb.sendKey(CONTROL, 'ControlLeft', true)
  rfb.sendKey(key.charCodeAt(0), key === '-' ? 'Minus' : 'Equal')
  rfb.sendKey(CONTROL, 'ControlLeft', false)
}

// Phones only open their keyboard for a real field. It always holds one space, so that the
// backspace key has something to delete.
function onType(): void {
  const field = typing.value
  if (!field || !rfb) return
  if (field.value === '') rfb.sendKey(BACKSPACE, 'Backspace')
  for (const character of field.value.replace(' ', '')) {
    const code = character.codePointAt(0) as number
    // Latin-1 characters are their own key code. The rest have a Unicode marker added.
    rfb.sendKey(code < 0x100 ? code : 0x1000000 + code, '')
  }
  field.value = ' '
}

function onInput(event: Event): void {
  if (!(event as InputEvent).isComposing) onType()
}

function onKey(event: KeyboardEvent): void {
  if (event.isComposing) return
  if (event.key === 'Enter') rfb?.sendKey(ENTER, 'Enter')
  else if (event.key === 'Tab') rfb?.sendKey(TAB, 'Tab')
  else return
  event.preventDefault()
}

async function toggleTyping(): Promise<void> {
  showTyping.value = !showTyping.value
  if (!showTyping.value) return
  await nextTick()
  if (typing.value) typing.value.value = ' '
  typing.value?.focus()
}

async function done(): Promise<void> {
  finishing.value = true
  error.value = null
  try {
    await finishDailySignIn(props.signIn.id)
    disconnect()
    emit('changed')
  } catch (err) {
    error.value = err instanceof Error ? err.message : String(err)
    finishing.value = false
    await nextTick()
    connect()
  }
}

watch(
  () => props.signIn.status,
  (status) => {
    if (status !== 'open') disconnect()
  },
)
onMounted(() => {
  if (isOpen.value) connect()
})
onBeforeUnmount(() => {
  window.clearInterval(timer)
  disconnect()
})
</script>

<template>
  <div class="modal-backdrop">
    <section
      class="modal"
      :class="isOpen ? 'login-modal' : 'sign-in-modal'"
      role="dialog"
      aria-modal="true"
      :aria-label="`Sign in to ${label}`"
    >
      <header class="modal-header">
        <h2>Sign in to {{ label }}</h2>
        <button class="icon-button" type="button" aria-label="Hide" @click="emit('close')">
          <UiIcon name="close" />
        </button>
      </header>

      <template v-if="isOpen">
        <div class="login-toolbar">
          <span class="muted">Closes in {{ remaining }}</span>
          <div class="toolbar-spacer" />
          <div class="row-actions">
            <button class="button small" type="button" aria-label="Smaller" @click="zoom('-')">−</button>
            <button class="button small" type="button" aria-label="Larger" @click="zoom('=')">+</button>
            <button class="button small" type="button" :aria-pressed="showTyping" @click="toggleTyping">
              Keyboard
            </button>
          </div>
        </div>
        <label v-if="showTyping" class="daily-typing">
          <span class="muted small-text">Type or paste here. It goes straight to the website and isn’t saved.</span>
          <input
            ref="typing"
            class="input"
            aria-label="Type into the website"
            autocomplete="off"
            autocapitalize="off"
            autocorrect="off"
            spellcheck="false"
            @input="onInput"
            @compositionend="onType"
            @keydown="onKey"
          />
        </label>
        <div class="vnc-stage">
          <div ref="screen" class="vnc-screen" />
          <div v-if="connection !== 'connected'" class="vnc-overlay">
            <span v-if="connection === 'connecting'" class="spinner large" />
            <p>{{ connection === 'connecting' ? 'Opening the browser…' : 'The connection was lost.' }}</p>
            <button v-if="connection === 'lost'" class="button" type="button" @click="connect">
              Connect again
            </button>
          </div>
        </div>
        <footer class="modal-footer">
          <div class="login-note">
            <p>Sign in to the website above. If it offers “Remember me”, tick it. Then choose Done.</p>
            <p v-if="error" class="error-text" role="alert">{{ error }}</p>
          </div>
          <div class="modal-actions">
            <button class="button" type="button" @click="emit('close')">Hide</button>
            <button class="button primary" type="button" @click="done">Done</button>
          </div>
        </footer>
      </template>

      <div v-else class="sign-in-body" role="status">
        <p v-if="signIn.status !== 'finished'">
          <span class="spinner" /> Saving your sign-in and checking that it works…
        </p>
        <p v-else-if="signIn.outcome === 'saved'">You’re signed in, and it was saved.</p>
        <p v-else-if="signIn.outcome === 'needed'" class="warning-text">
          The website still asks to sign in. Try again, and tick “Remember me” if it offers that.
        </p>
        <p v-else class="warning-text">
          Dewcatcher couldn’t tell whether you’re signed in. Check the website’s button and texts, or
          try “Claim now”.
        </p>
        <button
          class="button primary"
          type="button"
          :disabled="signIn.status !== 'finished'"
          @click="emit('close')"
        >
          Close
        </button>
      </div>
    </section>
  </div>
</template>
