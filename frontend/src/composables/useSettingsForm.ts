import { computed, ref, type Ref } from 'vue'

import { useToasts } from './useToasts'

/** undefined: unchanged, null: back to the default from the file, '' removes the value. */
export type DraftValue = boolean | string | null | undefined

export function useSettingsForm<T extends { editable: boolean }>(
  fetchSettings: () => Promise<T>,
  saveSettings: (changes: Record<string, DraftValue>) => Promise<T>,
) {
  const { push } = useToasts()

  const settings = ref(null) as Ref<T | null>
  const draft = ref<Record<string, DraftValue>>({})
  // Changing the key rebuilds the fields, which closes any open "Replace" box.
  const formVersion = ref(0)
  const loading = ref(true)
  const saving = ref(false)
  const error = ref<string | null>(null)
  const saveError = ref<string | null>(null)

  const locked = computed(() => !settings.value?.editable || saving.value)
  const dirty = computed(() => Object.values(draft.value).some((value) => value !== undefined))

  function message(err: unknown): string {
    return err instanceof Error ? err.message : String(err)
  }

  async function load(): Promise<void> {
    error.value = null
    try {
      settings.value = await fetchSettings()
    } catch (err) {
      error.value = message(err)
    } finally {
      loading.value = false
    }
  }

  function discard(): void {
    draft.value = {}
    saveError.value = null
    formVersion.value += 1
  }

  async function save(): Promise<void> {
    if (!dirty.value || locked.value) return
    saving.value = true
    saveError.value = null
    try {
      settings.value = await saveSettings(draft.value)
      discard()
      push('Settings saved.', 'success', 3000)
    } catch (err) {
      saveError.value = message(err)
    } finally {
      saving.value = false
    }
  }

  return { settings, draft, formVersion, loading, saving, error, saveError, locked, dirty, load, discard, save }
}
