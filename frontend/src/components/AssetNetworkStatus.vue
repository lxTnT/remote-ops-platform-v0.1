<script setup lang="ts">
import { onBeforeUnmount, ref } from 'vue'
import type { AssetNetwork, PlatformApi } from '@/api/platform'
import { addressLabel, networkHint, networkIssue, networkLabel } from '@/assetNetwork'
import { formatApiDateTime } from '@/dateTime'

const props = defineProps<{ assetId: string; network: AssetNetwork; api: PlatformApi }>()
const emit = defineEmits<{ checked: [network: AssetNetwork] }>()
const checking = ref(false)
const error = ref('')
let request: AbortController | undefined
async function check() {
  if (!props.api.checkAssetNetwork || checking.value) return
  const owner = new AbortController()
  request = owner
  checking.value = true
  error.value = ''
  try {
    const result = await props.api.checkAssetNetwork(props.assetId, owner.signal)
    if (owner.signal.aborted) return
    if (result.revision < props.network.revision) throw new Error()
    emit('checked', result)
  } catch {
    if (!owner.signal.aborted) error.value = '此次检测未确认，仍显示上次记录。请刷新资产列表。'
  } finally {
    if (request === owner) checking.value = false
  }
}
onBeforeUnmount(() => request?.abort())
</script>

<template>
  <section class="network-panel" aria-label="资产网络">
    <header>
      <strong>网络 · {{ network.mode === 'AUTO' ? '自动获取' : '手动指定' }}</strong>
      <button
        v-if="api.checkAssetNetwork"
        type="button"
        class="secondary-button compact-button"
        :disabled="checking"
        @click="check"
      >
        {{ checking ? '检测中…' : '重新检测' }}
      </button>
    </header>
    <div role="status">
      <span :class="{ 'form-error': networkIssue(network) }">{{ networkLabel(network) }}</span>
      <span v-if="network.mode === 'AUTO' || network.ipv4">{{ addressLabel(network) }}</span>
      <span>Guest Agent 配置：{{ network.agent_enabled == null ? '未确认' : network.agent_enabled ? '已启用' : '未启用' }}</span>
      <span v-if="network.subnet">允许网段：{{ network.subnet }}</span>
      <span v-if="network.failures > 0">连续失败 {{ network.failures }} 次</span>
    </div>
    <p v-if="network.reason && networkHint(network) !== networkLabel(network)">{{ networkHint(network) }}</p>
    <p v-if="network.observed_at" class="muted">最近检测：{{ formatApiDateTime(network.observed_at) }}</p>
    <p v-if="error" class="form-error" role="alert">{{ error }}</p>
  </section>
</template>

<style scoped>
.network-panel { display: grid; gap: 8px; padding: 14px 0; overflow-wrap: anywhere; }
.network-panel > header, .network-panel > div { display: flex; flex-wrap: wrap; gap: 8px 18px; align-items: center; }
.network-panel > header { justify-content: space-between; }
.network-panel p { margin: 0; }
</style>
