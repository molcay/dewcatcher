<script setup lang="ts">
import { onBeforeUnmount, onMounted } from 'vue'

import UiIcon from './UiIcon.vue'

defineProps<{ title: string }>()

const emit = defineEmits<{ (event: 'close'): void }>()

function onKey(event: KeyboardEvent): void {
  if (event.key === 'Escape') emit('close')
}

onMounted(() => window.addEventListener('keydown', onKey))
onBeforeUnmount(() => window.removeEventListener('keydown', onKey))
</script>

<template>
  <div class="modal-backdrop">
    <section class="modal sign-in-modal" role="dialog" aria-modal="true" :aria-label="title">
      <header class="modal-header">
        <h2>{{ title }}</h2>
        <button class="icon-button" type="button" aria-label="Close" @click="emit('close')">
          <UiIcon name="close" />
        </button>
      </header>
      <slot />
    </section>
  </div>
</template>
