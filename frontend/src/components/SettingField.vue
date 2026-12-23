<script setup lang="ts">
import { computed, ref, useId, type PropType } from 'vue'

import type { SettingValue } from '../api/client'
import type { DraftValue } from '../composables/useSettingsForm'

const props = defineProps<{
  setting: SettingValue
  label?: string
  /** File that provides the default, for example .env. Leave out when there is none. */
  source?: string
  hint?: string
  placeholder?: string
  disabled?: boolean
}>()

// `type: null` turns off Vue's boolean casting, which would change '' into true.
const draft = defineModel<DraftValue>({ required: true, type: null as unknown as PropType<DraftValue> })

const id = useId()
const name = computed(() => props.label ?? props.setting.label)
const isSwitch = computed(() => typeof props.setting.value === 'boolean')
const replacing = ref(false)

const typing = computed(
  () => !props.setting.secret || !props.setting.is_set || replacing.value,
)
const text = computed(() => {
  if (typeof draft.value === 'string') return draft.value
  return typeof props.setting.value === 'string' ? props.setting.value : ''
})
const pending = computed(() => {
  if (draft.value === null) return `Will go back to the ${props.source ?? 'default'} value when you save.`
  if (props.setting.secret && draft.value === '') return 'Will be removed when you save.'
  return ''
})

function onInput(event: Event): void {
  const value = (event.target as HTMLInputElement | HTMLTextAreaElement).value
  const unchanged = props.setting.secret ? value === '' : value === (props.setting.value ?? '')
  draft.value = unchanged ? undefined : value
}

function onToggle(event: Event): void {
  const checked = (event.target as HTMLInputElement).checked
  draft.value = checked === props.setting.value ? undefined : checked
}

function undo(): void {
  draft.value = undefined
  replacing.value = false
}
</script>

<template>
  <div class="setting-field">
    <label v-if="isSwitch && !pending" class="checkbox-label">
      <input
        type="checkbox"
        :checked="typeof draft === 'boolean' ? draft : setting.value === true"
        :disabled="disabled"
        @change="onToggle"
      />
      {{ name }}
    </label>
    <label v-else-if="typing && !pending" :for="id">{{ name }}</label>
    <span v-else>{{ name }}</span>

    <div v-if="pending" class="setting-control">
      <span class="warning-text">{{ pending }}</span>
      <button class="text-button" type="button" :disabled="disabled" @click="undo">Undo</button>
    </div>
    <div v-else-if="typing && !isSwitch" class="setting-control">
      <textarea
        v-if="setting.names"
        :id="id"
        class="input mono"
        rows="4"
        :value="text"
        :placeholder="placeholder"
        :disabled="disabled"
        autocomplete="off"
        autocapitalize="none"
        spellcheck="false"
        @input="onInput"
      />
      <input
        v-else
        :id="id"
        class="input"
        :type="setting.secret ? 'password' : 'text'"
        :value="text"
        :placeholder="placeholder"
        :disabled="disabled"
        :autocomplete="setting.secret ? 'new-password' : 'off'"
        autocapitalize="none"
        spellcheck="false"
        @input="onInput"
      />
      <button v-if="replacing" class="text-button" type="button" :disabled="disabled" @click="undo">
        Cancel
      </button>
    </div>
    <div v-else-if="!isSwitch" class="setting-control">
      <span>{{ setting.names?.length ? setting.names.join(', ') : 'Set' }}</span>
      <template v-if="!disabled">
        <button class="text-button" type="button" @click="replacing = true">Replace</button>
        <button class="text-button" type="button" @click="draft = ''">Remove</button>
      </template>
    </div>

    <p v-if="setting.unreadable && draft === undefined" class="error-text small-text">
      The saved value can’t be read because its key file is missing or has changed. Enter it again.
    </p>
    <p v-if="hint" class="muted small-text">{{ hint }}</p>
    <p v-if="setting.saved && setting.default_is_set && !pending && !disabled" class="small-text">
      <span class="muted">Saved here.</span>
      {{ ' ' }}
      <button class="text-button" type="button" @click="draft = null">Use the {{ source ?? 'default' }} value</button>
    </p>
  </div>
</template>
