<script setup lang="ts">
import { onBeforeUnmount, onMounted, ref } from 'vue'

import { fetchHealth } from '@/api/health'

type ViewState = 'loading' | 'online' | 'offline'

const state = ref<ViewState>('loading')
const serviceVersion = ref('')
const checkedAt = ref('')
const controller = new AbortController()

async function refreshHealth() {
  state.value = 'loading'
  try {
    const health = await fetchHealth(controller.signal)
    state.value = health.status === 'ok' ? 'online' : 'offline'
    serviceVersion.value = health.version
    checkedAt.value = new Date(health.timestamp).toLocaleString('zh-CN')
  } catch {
    state.value = 'offline'
    serviceVersion.value = ''
    checkedAt.value = ''
  }
}

onMounted(refreshHealth)
onBeforeUnmount(() => controller.abort())
</script>

<template>
  <main class="page-shell">
    <section class="hero" aria-labelledby="page-title">
      <p class="eyebrow">Phase 1 · 基础工程</p>
      <h1 id="page-title">医院远程运维接入平台</h1>
      <p class="description">
        统一的医院远程工作空间入口，保留医院现有 VPN、MFA 和堡垒机安全链路。
      </p>

      <div class="status-card" aria-live="polite">
        <div>
          <span class="status-label">API 健康状态</span>
          <strong :class="['status-value', `status-${state}`]">
            {{
              state === 'loading'
                ? '检查中'
                : state === 'online'
                  ? '正常'
                  : '不可达'
            }}
          </strong>
        </div>
        <div v-if="serviceVersion" class="status-meta">
          <span>API v{{ serviceVersion }}</span>
          <span>{{ checkedAt }}</span>
        </div>
        <button
          type="button"
          :disabled="state === 'loading'"
          @click="refreshHealth"
        >
          重新检查
        </button>
      </div>
    </section>
  </main>
</template>
