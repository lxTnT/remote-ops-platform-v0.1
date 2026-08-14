<script setup lang="ts">
/* eslint-disable vue/html-indent, vue/html-closing-bracket-newline, vue/html-self-closing */
import { onBeforeUnmount, onMounted, ref, watch } from 'vue'

import {
  isAuthenticationError,
  isDisabledUserError,
  isPermissionError,
  platformApi,
  safeErrorMessage,
  setSessionExpiredHandler,
  type CurrentUser,
} from '@/api/platform'
import HospitalDetail from '@/components/HospitalDetail.vue'
import HospitalDirectory from '@/components/HospitalDirectory.vue'
import AdminUsers from '@/components/AdminUsers.vue'
import AdminDashboard from '@/components/AdminDashboard.vue'
import AdminAudit from '@/components/AdminAudit.vue'
import WorkspaceResources from '@/components/WorkspaceResources.vue'
import StatePanel from '@/components/StatePanel.vue'
import SyncAdmin from '@/components/SyncAdmin.vue'
import MySessions from '@/components/MySessions.vue'
import { navigate, useRouter } from '@/router'
import { clearWorkspaceState } from '@/workspaceFlow'

const user = ref<CurrentUser | null>(null)
const authState = ref<
  'loading' | 'ready' | 'signed-out' | 'disabled' | 'forbidden' | 'error'
>('loading')
const authError = ref('')
const loginUsername = ref('')
const loginPassword = ref('')
const loginSubmitting = ref(false)
const loginError = ref('')
const logoutSubmitting = ref(false)
const logoutError = ref('')
const currentPassword = ref('')
const newPassword = ref('')
const passwordSubmitting = ref(false)
const passwordError = ref('')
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
    authError.value = safeErrorMessage(error, '登录态读取失败')
    authState.value = 'error'
  }
}

function handleSessionExpired() {
  if (authState.value === 'signed-out') return
  authState.value = 'signed-out'
  user.value = null
}

async function submitLocalLogin() {
  loginSubmitting.value = true
  loginError.value = ''
  try {
    await platformApi.loginLocal(loginUsername.value, loginPassword.value)
    loginPassword.value = ''
    await loadSession()
  } catch (error) {
    loginError.value = safeErrorMessage(error, '登录失败')
  } finally {
    loginSubmitting.value = false
  }
}

async function submitPasswordChange() {
  passwordSubmitting.value = true
  passwordError.value = ''
  try {
    await platformApi.changePassword(currentPassword.value, newPassword.value)
    currentPassword.value = ''
    newPassword.value = ''
    await loadSession()
  } catch (error) {
    passwordError.value = safeErrorMessage(error, '修改密码失败')
  } finally {
    passwordSubmitting.value = false
  }
}

async function submitLogout() {
  logoutSubmitting.value = true
  logoutError.value = ''
  try {
    await platformApi.logout()
    clearWorkspaceState()
    user.value = null
    authState.value = 'signed-out'
    loginPassword.value = ''
    navigate({ name: 'directory' })
  } catch (error) {
    logoutError.value = safeErrorMessage(error, '退出登录失败')
  } finally {
    logoutSubmitting.value = false
  }
}

function routeLabel(): string {
  if (route.value.name === 'hospital') return '医院详情'
  if (route.value.name === 'sessions') return '我的会话'
  if (route.value.name === 'sync') return '同步状态'
  if (route.value.name === 'admin-users') return '用户管理'
  if (route.value.name === 'admin-dashboard') return '工作空间看板'
  if (route.value.name === 'admin-audit') return '审计查询'
  if (route.value.name === 'admin-resources') return '工作空间资源'
  return '医院目录'
}

watch(
  () => route.value.name,
  () => {
    document.title = `${routeLabel()} · 医院远程运维`
  },
  { immediate: true },
)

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
        <span
          ><strong>医院远程运维</strong><small>受控工作空间入口</small></span
        >
      </button>
      <nav
        v-if="authState === 'ready' && user"
        class="main-nav"
        aria-label="主导航"
      >
        <button
          :class="['nav-link', { active: route.name === 'directory' }]"
          :aria-current="route.name === 'directory' ? 'page' : undefined"
          type="button"
          @click="navigate({ name: 'directory' })"
        >
          医院目录
        </button>
        <button
          :class="['nav-link', { active: route.name === 'sessions' }]"
          :aria-current="route.name === 'sessions' ? 'page' : undefined"
          type="button"
          @click="navigate({ name: 'sessions' })"
        >
          我的会话
        </button>
        <button
          v-if="user.role === 'ADMIN'"
          :class="['nav-link', { active: route.name === 'sync' }]"
          :aria-current="route.name === 'sync' ? 'page' : undefined"
          type="button"
          @click="navigate({ name: 'sync' })"
        >
          同步状态
        </button>
        <button
          v-if="user.role === 'ADMIN'"
          :class="['nav-link', { active: route.name === 'admin-users' }]"
          :aria-current="route.name === 'admin-users' ? 'page' : undefined"
          type="button"
          @click="navigate({ name: 'admin-users' })"
        >
          用户管理
        </button>
        <button
          v-if="user.role === 'ADMIN'"
          :class="['nav-link', { active: route.name === 'admin-dashboard' }]"
          :aria-current="route.name === 'admin-dashboard' ? 'page' : undefined"
          type="button"
          @click="navigate({ name: 'admin-dashboard' })"
        >
          工作空间看板
        </button>
        <button
          v-if="user.role === 'ADMIN'"
          :class="['nav-link', { active: route.name === 'admin-audit' }]"
          :aria-current="route.name === 'admin-audit' ? 'page' : undefined"
          type="button"
          @click="navigate({ name: 'admin-audit' })"
        >
          审计查询
        </button>
        <button
          v-if="user.role === 'ADMIN'"
          :class="['nav-link', { active: route.name === 'admin-resources' }]"
          :aria-current="route.name === 'admin-resources' ? 'page' : undefined"
          type="button"
          @click="navigate({ name: 'admin-resources' })"
        >
          工作空间资源
        </button>
      </nav>
      <div v-if="authState === 'ready' && user" class="user-chip">
        <span>{{ user.name }}</span>
        <small>{{ user.role === 'ADMIN' ? '管理员' : '运维人员' }}</small>
        <button
          class="secondary-button"
          type="button"
          :disabled="logoutSubmitting"
          @click="submitLogout"
        >
          {{ logoutSubmitting ? '退出中…' : '退出登录' }}
        </button>
      </div>
    </header>

    <main class="main-content">
      <div v-if="authState === 'ready' && user" class="breadcrumb">
        远程运维平台 <span>/</span> {{ routeLabel() }}
      </div>
      <p v-if="logoutError" class="form-error" role="alert">
        {{ logoutError }}
      </p>
      <StatePanel
        v-if="authState === 'loading'"
        title="正在确认登录状态"
        message="请稍候，正在读取平台登录态。"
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
        <p class="eyebrow">本地账号登录</p>
        <h1>进入远程运维平台</h1>
        <p class="muted">
          使用管理员创建的本地账号登录。飞书 OAuth 和域账号将在后续版本接入。
        </p>
        <form class="environment-form" @submit.prevent="submitLocalLogin">
          <label class="full-width">
            用户名
            <input v-model="loginUsername" autocomplete="username" required />
          </label>
          <label class="full-width">
            密码
            <input
              v-model="loginPassword"
              type="password"
              autocomplete="current-password"
              required
            />
          </label>
          <p v-if="loginError" class="form-error">{{ loginError }}</p>
          <div class="form-actions">
            <button
              class="primary-button"
              type="submit"
              :disabled="loginSubmitting"
            >
              {{ loginSubmitting ? '登录中…' : '账号密码登录' }}
            </button>
          </div>
        </form>
      </section>
      <section
        v-else-if="
          authState === 'ready' && user && user.password_change_required
        "
        class="signed-out-panel"
      >
        <p class="eyebrow">首次登录</p>
        <h1>请先修改密码</h1>
        <p class="muted">管理员初始化或重置密码后，必须先设置新的个人密码。</p>
        <form class="environment-form" @submit.prevent="submitPasswordChange">
          <label class="full-width">
            当前密码
            <input
              v-model="currentPassword"
              type="password"
              autocomplete="current-password"
              required
            />
          </label>
          <label class="full-width">
            新密码
            <input
              v-model="newPassword"
              type="password"
              autocomplete="new-password"
              required
            />
          </label>
          <p v-if="passwordError" class="form-error">{{ passwordError }}</p>
          <div class="form-actions">
            <button
              class="primary-button"
              type="submit"
              :disabled="passwordSubmitting"
            >
              {{ passwordSubmitting ? '保存中…' : '保存新密码' }}
            </button>
          </div>
        </form>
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
      <MySessions
        v-else-if="user && route.name === 'sessions'"
        :api="platformApi"
        :user="user"
      />
      <SyncAdmin
        v-else-if="user && route.name === 'sync'"
        :api="platformApi"
        :user="user"
      />
      <AdminUsers
        v-else-if="user && route.name === 'admin-users'"
        :api="platformApi"
        :user="user"
      />
      <AdminDashboard
        v-else-if="user && route.name === 'admin-dashboard'"
        :api="platformApi"
        :user="user"
      />
      <AdminAudit
        v-else-if="user && route.name === 'admin-audit'"
        :api="platformApi"
        :user="user"
      />
      <WorkspaceResources
        v-else-if="user && route.name === 'admin-resources'"
        :api="platformApi"
        :user="user"
      />
    </main>
  </div>
</template>
