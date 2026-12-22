<script setup lang="ts">
import { computed, ref, watch } from 'vue'
import type { RemoteEnvironment } from '@/api/platform'

const props = defineProps<{ environment: RemoteEnvironment; admin: boolean }>()
const rows = computed(() => {
  const env = props.environment
  return [
    { label: 'VPN 厂商', value: env.vpn_vendor?.trim() },
    { label: 'VPN 认证方式', value: env.vpn_auth_type?.trim() },
    { label: 'VPN 入口', value: env.access_vpn_entry?.trim(), copy: true },
    { label: '堡垒机名称', value: env.bastion_name?.trim() },
    { label: '堡垒机地址', value: env.access_bastion_url?.trim(), copy: true },
  ].filter((row) => row.value)
})
const instructions = computed(() => props.environment.instructions?.trim())
const feedback = ref('')
let generation = 0
watch([rows, instructions], () => {
  generation++
  feedback.value = ''
})

async function copyAddress(label: string, value: string) {
  const current = ++generation
  try {
    await navigator.clipboard.writeText(value)
    if (current === generation) feedback.value = label + '已复制。'
  } catch {
    if (current === generation)
      feedback.value = '浏览器无法复制，请选中地址手动复制。'
  }
}
</script>

<template>
  <details
    v-if="rows.length || instructions"
    class="environment-connection-details"
    :open="admin || !!instructions"
  >
    <summary>医院接入信息</summary>
    <dl v-if="rows.length">
      <div v-for="row in rows" :key="row.label">
        <dt>{{ row.label }}</dt>
        <dd>
          <span>{{ row.value }}</span>
          <button
            v-if="row.copy && row.value"
            type="button"
            class="ghost-button compact-button"
            :aria-label="'复制' + row.label"
            @click="copyAddress(row.label, row.value)"
          >
            复制
          </button>
        </dd>
      </div>
    </dl>
    <p v-if="feedback" role="status" class="muted">{{ feedback }}</p>
    <div v-if="instructions" class="environment-instructions">
      <h4>接入操作说明</h4>
      <p class="instructions">{{ instructions }}</p>
    </div>
  </details>
</template>

<style scoped>
details {
  margin-top: 0.75rem;
  border-top: 1px solid var(--fe-border);
  padding-top: 0.5rem;
}
summary {
  width: fit-content;
  padding: 0.25rem 0;
  color: var(--fe-text-secondary);
  font-weight: 600;
  cursor: pointer;
}
dl {
  display: grid;
  gap: 0.65rem;
  margin: 0.6rem 0;
}
dl div {
  display: grid;
  grid-template-columns: 7rem minmax(0, 1fr);
  gap: 0.75rem;
  align-items: baseline;
}
dt,
h4 {
  font-size: 0.875rem;
  color: var(--fe-text-secondary);
  margin: 0;
}
dd {
  display: flex;
  align-items: baseline;
  gap: 0.6rem;
  margin: 0;
  min-width: 0;
}
dd span {
  overflow-wrap: anywhere;
  user-select: text;
}
dd button {
  flex: none;
}
.environment-instructions {
  margin-top: 0.6rem;
  padding: 0.75rem;
  border-radius: 8px;
  background: var(--fe-surface-soft);
}
.instructions {
  margin: 0.25rem 0 0;
  white-space: pre-wrap;
  overflow-wrap: anywhere;
}
@media (max-width: 560px) {
  dl div {
    grid-template-columns: minmax(0, 1fr);
    gap: 0.2rem;
  }
}
</style>
