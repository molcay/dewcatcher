<script setup lang="ts">
import { ref } from 'vue'

import { changePassword, type AuthStatus } from '../api/client'
import { useToasts } from '../composables/useToasts'

defineProps<{
  auth: AuthStatus | null
}>()

const { push } = useToasts()

const current = ref('')
const replacement = ref('')
const repeated = ref('')
const saving = ref(false)
const error = ref<string | null>(null)

async function save(): Promise<void> {
  error.value = null
  if (replacement.value.length < 8) {
    error.value = 'Use a password of at least 8 characters.'
    return
  }
  if (replacement.value !== repeated.value) {
    error.value = 'The two new passwords aren’t the same.'
    return
  }
  saving.value = true
  try {
    await changePassword(current.value, replacement.value)
    current.value = replacement.value = repeated.value = ''
    push('Password changed. Other browsers were signed out.', 'success')
  } catch (err) {
    error.value = err instanceof Error ? err.message : String(err)
  } finally {
    saving.value = false
  }
}
</script>

<template>
  <section v-if="!auth?.auth_enabled" class="panel empty-panel">
    <h2>Sign-in is off</h2>
    <p>
      Anyone who can open this address controls Dewcatcher. To turn sign-in on, remove
      <code>AUTH_ENABLED=false</code> from <code>.env</code> and run
      <code>docker compose up -d</code>. The next visit asks you to choose a password.
    </p>
  </section>
  <section v-else-if="auth.password_in_env" class="panel empty-panel">
    <h2>Password</h2>
    <p>
      Your password comes from <code>.env</code>. To manage it here instead, remove the
      <code>AUTH_PASSWORD</code> lines and run <code>docker compose up -d</code>. The next visit asks
      you to choose one.
    </p>
  </section>
  <form v-else class="panel setting-group" @submit.prevent="save">
    <h2>Change your password</h2>
    <input type="text" autocomplete="username" :value="auth.username" hidden />
    <label class="auth-field setting-field">
      <span>Current password</span>
      <input v-model="current" class="input" type="password" autocomplete="current-password" required :disabled="saving" />
    </label>
    <label class="auth-field setting-field">
      <span>New password</span>
      <input v-model="replacement" class="input" type="password" autocomplete="new-password" required :disabled="saving" />
    </label>
    <label class="auth-field setting-field">
      <span>New password again</span>
      <input v-model="repeated" class="input" type="password" autocomplete="new-password" required :disabled="saving" />
    </label>
    <p v-if="error" class="error-text" role="alert">{{ error }}</p>
    <button class="button primary" type="submit" :disabled="saving">
      {{ saving ? 'Saving…' : 'Change password' }}
    </button>
  </form>
</template>
