<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, ref } from 'vue'

import {
  getTwitchCodeStatus,
  importTwitchCookies,
  removeMinerAccount,
  saveKickCookies,
  startTwitchCode,
  type DropWorkerPlatform,
  type TwitchCode,
} from '../api/client'
import UiIcon from './UiIcon.vue'

const props = defineProps<{
  platform: DropWorkerPlatform
  /** Null adds a new account. */
  accountId: string | null
}>()

const emit = defineEmits<{
  (event: 'close'): void
  (event: 'done', message: string): void
}>()

const code = ref<TwitchCode | null>(null)
const busy = ref(false)
const error = ref<string | null>(null)

let pollTimer: number | undefined
let closed = false

const platformName = computed(() => (props.platform === 'twitch' ? 'Twitch' : 'Kick'))
// Only ever link to Twitch itself.
const codeUrl = computed(() =>
  code.value?.verification_url.startsWith('https://www.twitch.tv/')
    ? code.value.verification_url
    : 'https://www.twitch.tv/activate',
)

function messageOf(err: unknown): string {
  return err instanceof Error ? err.message : String(err)
}

function finish(message: string): void {
  code.value = null
  emit('done', message)
}

/** An account that was added for this code but never signed in is of no use. */
async function dropUnusedAccount(): Promise<void> {
  const unused = props.accountId === null ? code.value?.account_id : undefined
  code.value = null
  if (!unused) return
  try {
    // The code may have been entered since the last check.
    if ((await getTwitchCodeStatus(unused)).status !== 'done') await removeMinerAccount(unused)
  } catch {
    // It stays in the list, where it can be removed.
  }
}

function schedulePoll(): void {
  window.clearTimeout(pollTimer)
  pollTimer = window.setTimeout(() => void poll(), 3000)
}

async function poll(): Promise<void> {
  const accountId = code.value?.account_id
  if (!accountId || closed) return
  try {
    const { status } = await getTwitchCodeStatus(accountId)
    if (closed || code.value?.account_id !== accountId) return
    if (status === 'done') {
      finish('Signed in to Twitch.')
      return
    }
    if (status !== 'pending') {
      error.value =
        status === 'expired' ? 'The code expired. Get a new one.' : 'Twitch refused the sign-in.'
      await dropUnusedAccount()
      return
    }
  } catch {
    // A missed check doesn't matter, the next one follows.
  }
  schedulePoll()
}

async function getCode(): Promise<void> {
  busy.value = true
  error.value = null
  try {
    const created = await startTwitchCode(props.accountId)
    code.value = created
    if (closed) await dropUnusedAccount()
    else schedulePoll()
  } catch (err) {
    error.value = messageOf(err)
  } finally {
    busy.value = false
  }
}

async function useFile(event: Event): Promise<void> {
  const input = event.target as HTMLInputElement
  const file = input.files?.[0]
  input.value = ''
  if (!file) return
  if (file.size > 300_000) {
    error.value = 'That file is too big to be a cookies file.'
    return
  }
  busy.value = true
  error.value = null
  try {
    if (props.platform === 'kick') {
      const { verified } = await saveKickCookies(await file.text(), props.accountId)
      finish(verified ? 'Signed in to Kick.' : 'Saved, but Kick hasn’t confirmed the login yet.')
      return
    }
    const bytes = new Uint8Array(await file.arrayBuffer())
    let binary = ''
    for (const byte of bytes) binary += String.fromCharCode(byte)
    await importTwitchCookies(btoa(binary), props.accountId)
    await dropUnusedAccount()
    finish('Signed in to Twitch.')
  } catch (err) {
    error.value = messageOf(err)
  } finally {
    busy.value = false
  }
}

function onKey(event: KeyboardEvent): void {
  if (event.key === 'Escape' && !busy.value) emit('close')
}

onMounted(() => window.addEventListener('keydown', onKey))

onBeforeUnmount(() => {
  closed = true
  window.removeEventListener('keydown', onKey)
  window.clearTimeout(pollTimer)
  void dropUnusedAccount()
})
</script>

<template>
  <div class="modal-backdrop">
    <section class="modal sign-in-modal" role="dialog" aria-modal="true" aria-labelledby="sign-in-title">
      <header class="modal-header">
        <h2 id="sign-in-title">Sign in to {{ platformName }}</h2>
        <button class="icon-button" type="button" aria-label="Close" :disabled="busy" @click="emit('close')">
          <UiIcon name="close" />
        </button>
      </header>

      <div class="sign-in-body">
        <p v-if="error" class="error-text" role="alert">{{ error }}</p>

        <template v-if="platform === 'twitch'">
          <template v-if="code">
            <p>
              Open
              <a :href="codeUrl" target="_blank" rel="noopener noreferrer">twitch.tv/activate</a>
              and enter this code:
            </p>
            <p class="sign-in-code">{{ code.user_code }}</p>
            <p class="muted" role="status">Waiting for Twitch. This closes by itself.</p>
          </template>
          <template v-else>
            <p>You get a short code to enter on Twitch. Dewcatcher never sees your password.</p>
            <button class="button primary" type="button" :disabled="busy" @click="getCode">
              {{ busy ? 'One moment…' : 'Get a code' }}
            </button>
          </template>
          <p class="muted small-text">
            Coming from TwitchDropsMiner? Stop it, then pick its <code>cookies.jar</code> to keep
            the same login.
          </p>
          <input type="file" aria-label="cookies.jar file" :disabled="busy" @change="useFile" />
        </template>

        <template v-else>
          <p>
            Kick has no code sign-in. Sign in on kick.com in your browser, export its cookies with
            a “cookies.txt” extension, and pick the file here.
          </p>
          <p class="muted small-text">
            The file gives full access to your Kick account, so delete it afterwards.
          </p>
          <input type="file" aria-label="cookies.txt file" :disabled="busy" @change="useFile" />
        </template>
      </div>
    </section>
  </div>
</template>
