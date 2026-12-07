<script setup lang="ts">
import { nextTick, onBeforeUnmount, ref, shallowRef, useId } from 'vue'

interface Confirmation {
  title: string
  message: string
  confirmLabel: string
}

interface PendingConfirmation {
  options: Confirmation
  trigger: HTMLElement | null
  resolve: (accepted: boolean) => void
}

const dialog = ref<HTMLDialogElement | null>(null)
const cancelButton = ref<HTMLButtonElement | null>(null)
const pending = shallowRef<PendingConfirmation | null>(null)
const titleId = useId()
const messageId = useId()

function finish(accepted: boolean) {
  const request = pending.value
  if (!request) return
  pending.value = null
  if (dialog.value?.open) dialog.value.close()
  if (request.trigger?.isConnected) request.trigger.focus()
  request.resolve(accepted)
}

function confirm(options: Confirmation): Promise<boolean> {
  if (pending.value) return Promise.resolve(false)
  return new Promise((resolve) => {
    const trigger = document.activeElement
    const request = { options, resolve, trigger: trigger instanceof HTMLElement ? trigger : null }
    pending.value = request
    void nextTick(() => {
      if (pending.value !== request) return
      try {
        if (!dialog.value) {
          finish(false)
          return
        }
        dialog.value.showModal()
        cancelButton.value?.focus()
      } catch {
        finish(false)
      }
    })
  })
}

function cancel() {
  finish(false)
}

defineExpose({ confirm, cancel })
onBeforeUnmount(cancel)
</script>

<template>
  <dialog
    v-if="pending"
    ref="dialog"
    class="modal-card danger-confirm-dialog"
    :aria-labelledby="titleId"
    :aria-describedby="messageId"
    @cancel.prevent="cancel"
  >
    <h2 :id="titleId">{{ pending.options.title }}</h2>
    <p :id="messageId">{{ pending.options.message }}</p>
    <div class="form-actions">
      <button ref="cancelButton" class="secondary-button" type="button" @click="cancel">取消</button>
      <button class="secondary-button danger-button" type="button" @click="finish(true)">
        {{ pending.options.confirmLabel }}
      </button>
    </div>
  </dialog>
</template>

<style scoped>
.danger-confirm-dialog {
  max-width: min(30rem, 100%);
}
</style>
