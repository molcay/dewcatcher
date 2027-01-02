<script setup lang="ts">
import { reactive, ref } from 'vue'

import { saveDailySite, type DailySite, type DailySiteFields } from '../api/client'
import DailyDialog from './DailyDialog.vue'

const props = defineProps<{
  /** Null adds a new site. */
  site: DailySite | null
}>()

const emit = defineEmits<{
  (event: 'close'): void
  (event: 'saved'): void
}>()

const fields = reactive<DailySiteFields>({
  name: props.site?.name ?? '',
  address: props.site?.address ?? 'https://',
  button_kind: props.site?.button_kind ?? 'text',
  button: props.site?.button ?? 'Claim',
  claimed_texts: props.site?.claimed_texts ?? '',
  already_claimed_texts: props.site?.already_claimed_texts ?? '',
  signed_out_texts: props.site?.signed_out_texts ?? '',
  extra_button: props.site?.extra_button ?? '',
})
const saving = ref(false)
const error = ref<string | null>(null)

async function save(): Promise<void> {
  if (saving.value) return
  saving.value = true
  error.value = null
  try {
    await saveDailySite(fields, props.site?.id)
    emit('saved')
  } catch (err) {
    error.value = err instanceof Error ? err.message : String(err)
  } finally {
    saving.value = false
  }
}
</script>

<template>
  <DailyDialog :title="site ? `Edit ${site.name}` : 'Add a website'" @close="emit('close')">
    <form class="sign-in-body daily-form" autocomplete="off" @submit.prevent="save">
      <div v-if="!site" class="callout warning">
        <strong>Check the website’s rules first.</strong>
        <p>
          Many trackers ban automation, more than one account per person, or VPN use. You could lose
          your account.
        </p>
      </div>
      <label>
        Name
        <input v-model="fields.name" class="input" name="name" required maxlength="100" />
      </label>
      <label>
        Address of the page with the claim button
        <input v-model="fields.address" class="input" name="address" type="url" required maxlength="2000" />
      </label>
      <label>
        Find the claim button by
        <select v-model="fields.button_kind" class="input select-input">
          <option value="text">its text</option>
          <option value="css">a CSS selector</option>
        </select>
      </label>
      <label>
        {{ fields.button_kind === 'text' ? 'Text on the button' : 'CSS selector of the button' }}
        <input
          v-model="fields.button"
          class="input"
          name="button"
          required
          maxlength="500"
          :placeholder="fields.button_kind === 'text' ? 'Claim' : '#claim-button'"
        />
      </label>
      <p class="muted">
        Below, copy words from the website. Write one text per line, and put <strong>*</strong> where
        something changes, like a random number.
      </p>
      <label>
        What it says when you are signed out
        <textarea
          v-model="fields.signed_out_texts"
          class="input"
          name="signed_out_texts"
          rows="2"
          required
          maxlength="2000"
          placeholder="Please log in"
        />
      </label>
      <label>
        What it says after claiming
        <textarea
          v-model="fields.claimed_texts"
          class="input"
          name="claimed_texts"
          rows="3"
          maxlength="2000"
          placeholder="You received * bonus points"
        />
        <span class="muted small-text">
          Don’t know yet? Leave it empty. The first claim then shows a screenshot to copy it from.
        </span>
      </label>
      <label>
        What it says if you already claimed today (optional)
        <textarea
          v-model="fields.already_claimed_texts"
          class="input"
          name="already_claimed_texts"
          rows="2"
          maxlength="2000"
          placeholder="Come back tomorrow"
        />
      </label>
      <label>
        Another button to click (optional)
        <input v-model="fields.extra_button" class="input" name="extra_button" maxlength="500" />
        <span class="muted small-text">
          For a second reward on the same page, such as a pop-up. Write some of its words that are
          nowhere else on the page.
        </span>
      </label>
      <p v-if="error" class="error-text" role="alert">{{ error }}</p>
      <div class="settings-actions">
        <button class="button primary" type="submit" :disabled="saving">Save</button>
        <button class="button" type="button" @click="emit('close')">Cancel</button>
      </div>
    </form>
  </DailyDialog>
</template>
