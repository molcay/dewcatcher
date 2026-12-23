import { ref } from 'vue'

export type ToastKind = 'success' | 'error' | 'info'

export interface ToastMessage {
  id: number
  kind: ToastKind
  message: string
}

const toasts = ref<ToastMessage[]>([])
let nextId = 1

export function useToasts() {
  function dismiss(id: number): void {
    toasts.value = toasts.value.filter((toast) => toast.id !== id)
  }

  function push(message: string, kind: ToastKind = 'info', timeout = 5000): number {
    const id = nextId++
    toasts.value.push({ id, kind, message })
    if (timeout > 0) {
      window.setTimeout(() => dismiss(id), timeout)
    }
    return id
  }

  return { toasts, push, dismiss }
}
