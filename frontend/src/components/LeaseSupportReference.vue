<script setup lang="ts">
/* eslint-disable vue/html-self-closing */
import { computed, ref, watch } from 'vue'

const props = defineProps<{ leaseId: string }>()

const reference = computed(() =>
  /^[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}$/i.test(props.leaseId)
    ? props.leaseId
    : '',
)
const input = ref<HTMLInputElement | null>(null)
const copyStatus = ref('')
watch(reference, () => {
  copyStatus.value = ''
})

async function copyReference(): Promise<void> {
  const id = reference.value
  if (!id) return
  copyStatus.value = ''
  try {
    await navigator.clipboard.writeText(id)
    if (reference.value === id) copyStatus.value = '已复制租约编号。'
  } catch {
    if (reference.value !== id) return
    input.value?.focus()
    input.value?.select()
    copyStatus.value = '请手动复制选中的租约编号。'
  }
}
</script>

<template>
  <div
    v-if="reference"
    class="lease-support-reference"
    data-testid="lease-support-reference"
  >
    <label>
      租约编号
      <input
        ref="input"
        type="text"
        readonly
        :value="reference"
        aria-label="租约编号"
      />
    </label>
    <button class="secondary-button" type="button" @click="copyReference">
      复制租约编号
    </button>
    <span v-if="copyStatus" role="status">{{ copyStatus }}</span>
  </div>
</template>

<style scoped>
.lease-support-reference {
  display: flex;
  flex-wrap: wrap;
  align-items: end;
  gap: 0.5rem;
}
.lease-support-reference label {
  display: grid;
  flex: 1 1 14rem;
  min-width: 0;
}
.lease-support-reference input {
  width: 100%;
}
</style>
