<script setup lang="ts">
import { onMounted, watch } from 'vue'

import { getFgcSettings, updateFgcSettings, type SettingsSection } from '../api/client'
import { useSettingsForm } from '../composables/useSettingsForm'
import SettingField from './SettingField.vue'
import SettingsLocked from './SettingsLocked.vue'
import UiIcon from './UiIcon.vue'

const props = defineProps<{
  refreshToken: number
}>()

const { settings, draft, formVersion, loading, saving, error, saveError, locked, dirty, load, discard, save } =
  useSettingsForm(getFgcSettings, updateFgcSettings)

function hint(key: string): string | undefined {
  if (key === 'TZ') return 'Used by the store browsers, for example Europe/Warsaw.'
  if (key.endsWith('_OTP_KEY')) {
    return 'The setup key from the store’s authenticator page, not a 6-digit code.'
  }
  if (key === 'FGC_EXTRA') {
    return 'For options of FGC that have no field here. One KEY=value per line; saving replaces them all.'
  }
  return undefined
}

function summary(section: SettingsSection): string {
  const keys = Object.keys(section.fields)
  if (keys.some((key) => draft.value[key] !== undefined)) return 'Not saved yet'
  if (keys.some((key) => section.fields[key].unreadable)) return 'Needs entering again'
  const login = keys.find((key) => key.endsWith('_EMAIL') || key.endsWith('_USERNAME'))
  const password = keys.find((key) => key.endsWith('_PASSWORD'))
  if (!login || !password) return ''
  const count = Number(section.fields[login].is_set) + Number(section.fields[password].is_set)
  return ['No account', 'Account incomplete', 'Account set'][count]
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
    <div v-if="settings?.imported_file" class="callout">
      Your store accounts and options from <code>config/{{ settings.imported_file }}</code> were
      imported and are now saved here. Dewcatcher no longer reads that file, so you can delete it.
    </div>
    <SettingsLocked v-if="settings && !settings.editable" />
    <form
      v-if="settings"
      class="view-stack"
      autocomplete="off"
      @submit.prevent="save"
    >
      <p>
        Accounts are optional. FGC uses them to sign in again when a store has signed you out.
        Without one, use <strong>Sign in</strong> on the Stores page. Changes apply from the next run.
      </p>

      <div class="panel">
        <details v-for="section in settings.sections" :key="section.id" class="settings-store">
          <summary>
            <span class="row-name">{{ section.title }}</span>
            <span class="row-time">{{ summary(section) }}</span>
          </summary>
          <div class="setting-group">
            <SettingField
              v-for="(setting, key) in section.fields"
              :key="`${formVersion}-${key}`"
              v-model="draft[key]"
              :placeholder="key === 'FGC_EXTRA' ? 'PUID=1000' : undefined"
              :hint="hint(key)"
              :setting="setting"
              :disabled="locked"
            />
          </div>
        </details>
      </div>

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
      </div>
    </form>
  </div>
</template>
