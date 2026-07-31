<script setup lang="ts">
import { onBeforeUnmount, onMounted, ref } from 'vue'

import {
  getLoginUrl,
  isAuthenticationError,
  isDisabledUserError,
  isPermissionError,
  platformApi,
  setSessionExpiredHandler,
  type CurrentUser,
} from '@/api/platform'
import HospitalDetail from '@/components/HospitalDetail.vue'
import HospitalDirectory from '@/components/HospitalDirectory.vue'
import StatePanel from '@/components/StatePanel.vue'
import SyncAdmin from '@/components/SyncAdmin.vue'
import { navigate, useRouter } from '@/router'

const user = ref<CurrentUser | null>(null)
const authState = ref<
  'loading' | 'ready' | 'signed-out' | 'disabled' | 'forbidden' | 'error'
>('loading')
const authError = ref('')
const route = useRouter()

async function loadSession() {
  authState.value = 'loading'
  try {
    user.value = await platformApi.getCurrentUser()
    authState.value = 'ready'
  } catch (error) {
    if (isAuthenticationError(error)) {
      handleSessionExpired()
      return
    }
    if (isDisabledUserError(error)) {
      authState.value = 'disabled'
      return
    }
    if (isPermissionError(error)) {
      authState.value = 'forbidden'
      return
    }
    authError.value = error instanceof Error ? error.message : '登录态读取失败'
    authState.value = 'error'
  }
}

function handleSessionExpired() {
  if (authState.value === 'signed-out') return
  authState.value = 'signed-out'
  window.location.assign(getLoginUrl())
}

function routeLabel(): string {
  if (route.value.name === 'hospital') return '医院详情'
  if (route.value.name === 'sync') return '同步状态'
  return '医院目录'
}

onMounted(loadSession)
setSessionExpiredHandler(handleSessionExpired)
onBeforeUnmount(() => setSessionExpiredHandler(null))
</script>

<template>
  <div class="app-shell">
    <header class="app-header">
      <button
        class="brand"
        type="button"
        @click="navigate({ name: 'directory' })"
      >
        <span class="brand-mark">远</span>
        <span><strong>医院远程运维</strong><small>受控工作空间入口</small></span>
      </button>
      <nav
        v-if="authState === 'ready' && user"
        class="main-nav"
        aria-label="主导航"
      >
        <button
          :class="['nav-link', { active: route.name === 'directory' }]"
          type="button"
          @click="navigate({ name: 'directory' })"
        >
          医院目录
        </button>
        <button
          v-if="user.role === 'ADMIN'"
          :class="['nav-link', { active: route.name === 'sync' }]"
          type="button"
          @click="navigate({ name: 'sync' })"
        >
          同步状态
        </button>
      </nav>
      <div v-if="authState === 'ready' && user" class="user-chip">
        <span>{{ user.name }}</span>
        <small>{{ user.role === 'ADMIN' ? '管理员' : '运维人员' }}</small>
      </div>
    </header>

    <main class="main-content">
      <div v-if="authState === 'ready' && user" class="breadcrumb">
        远程运维平台 <span>/</span> {{ routeLabel() }}
      </div>
      <StatePanel
        v-if="authState === 'loading'"
        title="正在确认登录状态"
        message="请稍候，正在读取飞书登录态。"
      />
      <StatePanel
        v-else-if="authState === 'error'"
        title="登录态读取失败"
        :message="authError"
        action-label="重试"
        @retry="loadSession"
      />
      <StatePanel
        v-else-if="authState === 'disabled'"
        title="账号已被禁用"
        message="当前飞书账号已被平台禁用，请联系管理员处理。"
      />
      <StatePanel
        v-else-if="authState === 'forbidden'"
        title="当前账号无访问权限"
        message="登录身份已确认，但平台拒绝了当前账号的访问请求。"
        action-label="重试"
        @retry="loadSession"
      />
      <section v-else-if="authState === 'signed-out'" class="signed-out-panel">
        <p class="eyebrow">需要登录</p>
        <h1>正在跳转到飞书登录</h1>
        <p class="muted">如果页面没有自动跳转，请重新打开登录入口。</p>
        <a class="primary-button inline-button" :href="getLoginUrl()">打开飞书登录</a>
      </section>
      <HospitalDirectory
        v-else-if="user && route.name === 'directory'"
        :api="platformApi"
        :user="user"
      />
      <HospitalDetail
        v-else-if="user && route.name === 'hospital'"
        :id="route.id"
        :api="platformApi"
        :user="user"
      />
      <SyncAdmin
        v-else-if="user && route.name === 'sync'"
        :api="platformApi"
        :user="user"
      />
    </main>
  </div>
</template>
