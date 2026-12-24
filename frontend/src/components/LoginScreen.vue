<script setup lang="ts">
import { nextTick, onMounted, ref } from 'vue'

import { login, setUpAccount, type AuthStatus } from '../api/client'
import UiIcon from './UiIcon.vue'

const props = defineProps<{
  /** First visit: choose the username and password. */
  setup: boolean
  notice?: string | null
}>()

const emit = defineEmits<{
  (event: 'authenticated', status: AuthStatus): void
}>()

const username = ref('')
const password = ref('')
const repeated = ref('')
const acceptsRisk = ref(false)
const submitting = ref(false)
const error = ref<string | null>(null)
const usernameInput = ref<HTMLInputElement | null>(null)

async function submit(): Promise<void> {
  if (submitting.value) return
  error.value = null
  if (!username.value.trim() || !password.value) {
    error.value = 'Enter a username and password.'
    return
  }
  if (props.setup && password.value.length < 8) {
    error.value = 'Use a password of at least 8 characters.'
    return
  }
  if (props.setup && password.value !== repeated.value) {
    error.value = 'The two passwords aren’t the same.'
    return
  }
  if (props.setup && !acceptsRisk.value) {
    error.value = 'Tick the box to show that you understand the risk.'
    return
  }
  submitting.value = true
  try {
    const status = await (props.setup ? setUpAccount : login)(username.value.trim(), password.value)
    password.value = ''
    repeated.value = ''
    emit('authenticated', status)
  } catch (err) {
    error.value = err instanceof Error ? err.message : String(err)
  } finally {
    submitting.value = false
  }
}

function focusUsername(): void {
  void nextTick(() => usernameInput.value?.focus())
}

onMounted(focusUsername)
</script>

<template>
  <main class="auth-screen">
    <section class="auth-card" aria-labelledby="sign-in-title">
      <p class="wordmark">Dewcatcher</p>
      <h1 id="sign-in-title">{{ setup ? 'Welcome' : 'Sign in' }}</h1>
      <p v-if="setup" class="auth-subtitle">
        Choose a username and password for Dewcatcher. You’ll need them to open it from now on.
      </p>

      <p v-if="notice" class="auth-notice" role="status">
        {{ notice }}
      </p>

      <form class="auth-form" novalidate @submit.prevent="submit">
        <label class="auth-field">
          <span>Username</span>
          <input
            ref="usernameInput"
            v-model="username"
            class="input"
            type="text"
            name="username"
            autocomplete="username"
            autocapitalize="none"
            spellcheck="false"
            :disabled="submitting"
            required
          />
        </label>
        <label class="auth-field">
          <span>Password</span>
          <input
            v-model="password"
            class="input"
            type="password"
            name="password"
            :autocomplete="setup ? 'new-password' : 'current-password'"
            :disabled="submitting"
            required
          />
        </label>
        <label v-if="setup" class="auth-field">
          <span>Password again</span>
          <input
            v-model="repeated"
            class="input"
            type="password"
            autocomplete="new-password"
            :disabled="submitting"
            required
          />
        </label>

        <div v-if="setup" class="auth-notice auth-risk">
          <p>
            Most stores, Twitch and Kick don’t allow automated claiming or watching. They could ban
            your account, and you could lose it for good, with the games you paid for.
          </p>
          <label class="checkbox-label">
            <input v-model="acceptsRisk" type="checkbox" :disabled="submitting" />
            I understand and use Dewcatcher at my own risk
          </label>
        </div>

        <p v-if="error" class="error-banner" role="alert">
          <UiIcon name="alert" :size="16" />
          <span>{{ error }}</span>
        </p>

        <button class="button primary" type="submit" :disabled="submitting">
          <span v-if="submitting" class="spinner" />
          {{ submitting ? 'One moment…' : setup ? 'Create account' : 'Sign in' }}
        </button>
      </form>
    </section>
  </main>
</template>
