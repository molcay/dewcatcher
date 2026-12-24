<script setup lang="ts">
import { computed, onMounted, ref, watch } from 'vue'

import {
  getNotificationSettings,
  sendTestNotification,
  updateNotificationSettings,
} from '../api/client'
import { useSettingsForm } from '../composables/useSettingsForm'
import { useToasts } from '../composables/useToasts'
import SettingField from './SettingField.vue'
import SettingsLocked from './SettingsLocked.vue'
import UiIcon from './UiIcon.vue'

const props = defineProps<{
  refreshToken: number
}>()

const { push } = useToasts()
const { settings, draft, formVersion, loading, saving, error, saveError, locked, dirty, load, discard, save } =
  useSettingsForm(getNotificationSettings, updateNotificationSettings)

const testing = ref(false)
const fields = computed(() => settings.value?.fields)
const canTest = computed(
  () =>
    fields.value?.notifications_enabled.value === true &&
    (fields.value.ntfy_topic.is_set ||
      fields.value.discord_webhook_url.is_set ||
      fields.value.webhook_url.is_set),
)

async function sendTest(): Promise<void> {
  testing.value = true
  try {
    const result = await sendTestNotification()
    const failed = result.results.filter((item) => item.status === 'failed')
    if (failed.length) {
      push(
        failed.map((item) => `${item.channel}: ${item.error ?? 'failed'}`).join('. '),
        'error',
        8000,
      )
    } else {
      push(`Test sent to ${result.results.map((item) => item.channel).join(', ')}.`, 'success', 4000)
    }
  } catch (err) {
    push(err instanceof Error ? err.message : String(err), 'error')
  } finally {
    testing.value = false
  }
}

watch(
  () => props.refreshToken,
  () => void load(),
)

onMounted(() => void load())
</script>

<template>
  <div class="view-stack">
    <div v-if="error" class="error-banner">
      <UiIcon name="alert" :size="17" />
      <span>{{ error }}</span>
      <button class="button small" type="button" @click="load">Retry</button>
    </div>
    <div v-if="loading" class="loading-row"><span class="spinner" /> Loading settings…</div>
    <SettingsLocked v-if="settings && !settings.editable" />
    <form v-if="settings && fields" :key="formVersion" class="view-stack" autocomplete="off" @submit.prevent="save">
      <section class="panel setting-group">
        <h2>Notifications</h2>
        <SettingField
          v-model="draft.notifications_enabled"
          source=".env"
          :setting="fields.notifications_enabled"
          :disabled="locked"
        />
        <SettingField
          v-model="draft.public_url"
          source=".env"
          label="Dewcatcher address"
          hint="Used for the links inside each message."
          placeholder="https://dewcatcher.example.com"
          :setting="fields.public_url"
          :disabled="locked"
        />
      </section>

      <section class="panel setting-group">
        <h2>Discord</h2>
        <SettingField
          v-model="draft.discord_webhook_url"
          source=".env"
          label="Webhook URL"
          hint="In Discord: channel settings, Integrations, Webhooks."
          :setting="fields.discord_webhook_url"
          :disabled="locked"
        />
      </section>

      <section class="panel setting-group">
        <h2>ntfy</h2>
        <SettingField
          v-model="draft.ntfy_topic"
          source=".env"
          label="Topic"
          :hint="
            settings.editable
              ? 'On the public server, anyone who knows the topic can read it.'
              : fields.ntfy_topic.is_set
                ? 'Set, but hidden while sign-in is off.'
                : undefined
          "
          :setting="fields.ntfy_topic"
          :disabled="locked"
        />
        <SettingField
          v-model="draft.ntfy_url"
          source=".env"
          label="Server"
          :setting="fields.ntfy_url"
          :disabled="locked"
        />
        <SettingField
          v-model="draft.ntfy_token"
          source=".env"
          label="Access token (optional)"
          :setting="fields.ntfy_token"
          :disabled="locked"
        />
      </section>

      <section class="panel setting-group">
        <h2>Other webhook</h2>
        <SettingField
          v-model="draft.webhook_url"
          source=".env"
          label="URL"
          hint="Receives each event as JSON."
          :setting="fields.webhook_url"
          :disabled="locked"
        />
        <SettingField
          v-model="draft.webhook_token"
          source=".env"
          label="Bearer token (optional)"
          :setting="fields.webhook_token"
          :disabled="locked"
        />
      </section>

      <div v-if="saveError" class="error-banner" role="alert">
        <UiIcon name="alert" :size="17" />
        <span>{{ saveError }}</span>
      </div>

      <div v-if="settings.editable" class="settings-actions">
        <button class="button primary" type="submit" :disabled="!dirty || saving">
          {{ saving ? 'Saving…' : 'Save' }}
        </button>
        <button v-if="dirty" class="button" type="button" :disabled="saving" @click="discard">
          Discard changes
        </button>
        <button
          v-else
          class="button"
          type="button"
          :disabled="!canTest || testing"
          @click="sendTest"
        >
          {{ testing ? 'Sending…' : 'Send test' }}
        </button>
      </div>
    </form>
  </div>
</template>
