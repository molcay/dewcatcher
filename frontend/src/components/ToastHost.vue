<script setup lang="ts">
import { useToasts } from '../composables/useToasts'
import UiIcon from './UiIcon.vue'

const { toasts, dismiss } = useToasts()
</script>

<template>
  <div class="toast-host" aria-live="polite">
    <TransitionGroup name="toast">
      <div v-for="toast in toasts" :key="toast.id" class="toast" :class="toast.kind">
        <UiIcon
          :name="toast.kind === 'success' ? 'check' : toast.kind === 'error' ? 'alert' : 'bell'"
          :size="17"
        />
        <span class="toast-message">{{ toast.message }}</span>
        <button class="icon-button toast-close" type="button" @click="dismiss(toast.id)">
          <UiIcon name="close" :size="15" />
        </button>
      </div>
    </TransitionGroup>
  </div>
</template>
