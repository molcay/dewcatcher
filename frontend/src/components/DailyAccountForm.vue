<script setup lang="ts">
import { ref } from 'vue'

import {
  addDailyAccount,
  updateDailyAccount,
  type DailyAccount,
  type DailySite,
} from '../api/client'
import DailyDialog from './DailyDialog.vue'

const props = defineProps<{
  site: DailySite
  /** Null adds a new account. */
  account: DailyAccount | null
}>()

const emit = defineEmits<{
  (event: 'close'): void
  (event: 'saved'): void
}>()

const label = ref(props.account?.label ?? '')
const enabled = ref(props.account?.enabled ?? true)
const saving = ref(false)
const error = ref<string | null>(null)

async function save(): Promise<void> {
  if (saving.value) return
  saving.value = true
  error.value = null
  try {
    if (props.account) await updateDailyAccount(props.account.id, label.value, enabled.value)
    else await addDailyAccount(props.site.id, label.value)
    emit('saved')
  } catch (err) {
    error.value = err instanceof Error ? err.message : String(err)
  } finally {
    saving.value = false
  }
}
</script>

<template>
  <DailyDialog
    :title="account ? `Edit ${account.label}` : `Add an account for ${site.name}`"
    @close="emit('close')"
  >
    <form class="sign-in-body daily-form" autocomplete="off" @submit.prevent="save">
      <div v-if="!account && site.accounts.length" class="callout warning">
        <strong>This will be another account on the same website.</strong>
        <p>Many trackers allow only one account per person and ban people who have more.</p>
      </div>
      <label>
        Label
        <input v-model="label" class="input" name="label" required maxlength="100" placeholder="Main account" />
        <span class="muted small-text">
          Only for you, to tell accounts apart. You sign in to the website afterwards.
        </span>
      </label>
      <label v-if="account" class="checkbox-label">
        <input v-model="enabled" type="checkbox" />
        Claim for this account
      </label>
      <p v-if="error" class="error-text" role="alert">{{ error }}</p>
      <div class="settings-actions">
        <button class="button primary" type="submit" :disabled="saving">Save</button>
        <button class="button" type="button" @click="emit('close')">Cancel</button>
      </div>
    </form>
  </DailyDialog>
</template>
