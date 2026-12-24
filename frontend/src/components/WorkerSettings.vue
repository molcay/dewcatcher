<script setup lang="ts">
import { onMounted, watch } from 'vue'

import { getDropWorkerSettings, updateDropWorkerSettings } from '../api/client'
import { useSettingsForm } from '../composables/useSettingsForm'
import SettingField from './SettingField.vue'
import SettingsLocked from './SettingsLocked.vue'
import UiIcon from './UiIcon.vue'

const props = defineProps<{
  refreshToken: number
}>()

const { settings, draft, formVersion, loading, saving, error, saveError, locked, dirty, load, discard, save } =
  useSettingsForm(getDropWorkerSettings, updateDropWorkerSettings)

function hint(key: string): string {
  return key.endsWith(':TZ')
    ? 'For example Europe/Warsaw.'
    : 'How long the worker gets to finish before it is forced to stop.'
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

    <div v-if="settings && !settings.sections.length" class="panel empty-panel">
      <h2>No drop workers yet</h2>
      <p class="muted">
        Add one to <code>config/drop_workers.json</code> and restart Dewcatcher. Its options will show
        up here.
      </p>
    </div>
    <template v-else-if="settings">
      <SettingsLocked v-if="!settings.editable" />
      <form class="view-stack" autocomplete="off" @submit.prevent="save">
        <p>
          Changes apply the next time you start or restart a worker. Images, folders and ports are set
          in <code>config/drop_workers.json</code>.
        </p>

        <section v-for="section in settings.sections" :key="section.id" class="panel setting-group">
          <h2>{{ section.title }}</h2>
          <SettingField
            v-for="(setting, key) in section.fields"
            :key="`${formVersion}-${key}`"
            v-model="draft[key]"
            source="drop_workers.json"
            :hint="hint(key)"
            :setting="setting"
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
        </div>
      </form>
    </template>
  </div>
</template>
