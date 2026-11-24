<script setup lang="ts">
/* eslint-disable vue/html-indent, vue/html-closing-bracket-newline, vue/html-self-closing */
import { computed, onBeforeUnmount, onMounted, ref, watch } from 'vue'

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
import OpsHealth from '@/components/OpsHealth.vue'
import WorkspaceResources from '@/components/WorkspaceResources.vue'
import StatePanel from '@/components/StatePanel.vue'
import SyncAdmin from '@/components/SyncAdmin.vue'
import MySessions from '@/components/MySessions.vue'
import AppSidebar from '@/components/AppSidebar.vue'
import { useInvitationBadge } from '@/invitationBadge'
import { navigate, useRouter } from '@/router'
import { routeLabel as routeLabelFor } from '@/routeMetadata'
import { clearWorkspaceState } from '@/workspaceFlow'

const user = ref<CurrentUser | null>(null)
const authState = ref<
  'loading' | 'ready' | 'signed-out' | 'disabled' | 'forbidden' | 'error'
>('loading')
const authError = ref('')
const loginUsername = ref('')
const loginPassword = ref('')
const loginProvider = ref<'LOCAL' | 'LDAP'>('LOCAL')
const authMethods = ref({
  local_enabled: true,
  ldap_enabled: false,
  ldap_configured: false,
})
const loginSubmitting = ref(false)
const loginError = ref('')
const logoutSubmitting = ref(false)
const logoutError = ref('')
const currentPassword = ref('')
const newPassword = ref('')
const passwordSubmitting = ref(false)
const passwordError = ref('')
const route = useRouter()
const sessionNavigationId = ref(0)
watch(route, () => { sessionNavigationId.value += 1 })
function resetLoginCredentials() {
  loginPassword.value = ''
  loginError.value = ''
}
const sidebarVisible = computed(
  () =>
    authState.value === 'ready' &&
    user.value !== null &&
    !user.value.password_change_required,
)
const { count: pendingInvitationCount, refresh: refreshInvitationCount } = useInvitationBadge(
  () => sidebarVisible.value && user.value?.role === 'OPERATOR' && user.value.status === 'ACTIVE'
    ? user.value.id
    : null,
  (signal) => {
    const collaboration = platformApi.collaboration
    return collaboration?.pendingInvitationCount?.(signal) ?? Promise.reject(new Error('邀请数暂不可用'))
  },
)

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
  if (loginSubmitting.value) return
  loginSubmitting.value = true
  loginError.value = ''
  try {
    if (loginProvider.value === 'LDAP') {
      if (!authMethods.value.ldap_configured || !platformApi.loginDomain) {
        loginError.value = '域登录暂不可用，请使用本地维护账号。'
        return
      }
      await platformApi.loginDomain(loginUsername.value, loginPassword.value)
    } else {
      await platformApi.loginLocal(loginUsername.value, loginPassword.value)
    }
    loginPassword.value = ''
    await loadSession()
  } catch (error) {
    loginError.value = safeErrorMessage(error, '登录失败')
  } finally {
    loginPassword.value = ''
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
  return routeLabelFor(route.value.name)
}

function pageTitle(): string {
  if (authState.value === 'signed-out') return '登录'
  if (authState.value === 'ready' && user.value?.password_change_required) {
    return '修改密码'
  }
  if (authState.value !== 'ready') return '登录'
  return routeLabel()
}

watch(
  [
    () => route.value.name,
    authState,
    () => user.value?.password_change_required,
  ],
  () => {
    document.title = `${pageTitle()} · 医院远程运维`
  },
  { immediate: true },
)

onMounted(async () => {
  if (platformApi.getAuthMethods) {
    try {
      authMethods.value = await platformApi.getAuthMethods()
    } catch {
      /* Local maintenance remains available. */
    }
  }
  await loadSession()
})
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

    <div class="app-layout" :class="{ 'with-sidebar': sidebarVisible }">
      <AppSidebar
        v-if="sidebarVisible && user"
        :user="user"
        :route-name="route.name"
        :pending-invitation-count="pendingInvitationCount"
      />
      <main
        class="main-content"
        :class="{ 'without-sidebar': !sidebarVisible }"
      >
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
        <section
          v-else-if="authState === 'signed-out'"
          class="signed-out-panel"
        >
          <p class="eyebrow">
            {{ loginProvider === 'LDAP' ? '域账号登录' : '本地账号登录' }}
          </p>
          <h1>进入远程运维平台</h1>
          <p class="muted">
            使用已开通的账号登录。目录不可用时，本地维护账号仍可使用。
          </p>
          <form class="environment-form" @submit.prevent="submitLocalLogin">
            <label v-if="authMethods.ldap_enabled" class="full-width">
              登录方式
              <select
                v-model="loginProvider"
                :disabled="loginSubmitting"
                @change="resetLoginCredentials"
              >
                <option value="LOCAL">本地账号</option>
                <option value="LDAP" :disabled="!authMethods.ldap_configured">
                  域账号
                </option>
              </select>
            </label>
            <label class="full-width">
              用户名
              <input
                v-model="loginUsername"
                type="text"
                autocomplete="username"
                placeholder="请输入用户名"
                required
              />
            </label>
            <label class="full-width">
              密码
              <input
                v-model="loginPassword"
                type="password"
                :autocomplete="
                  loginProvider === 'LDAP' ? 'off' : 'current-password'
                "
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
          <p class="muted">
            管理员初始化或重置密码后，必须先设置新的个人密码。
          </p>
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
          :initial-environment-id="route.initialEnvironmentId"
          :api="platformApi"
          :user="user"
        />
        <MySessions
          v-else-if="user && route.name === 'sessions'"
          :initial-lease-id="route.initialLeaseId"
          :initial-section="route.showInvitations ? 'invitations' : route.showHistory ? 'history' : undefined"
          :section-navigation-id="route.showInvitations || route.showHistory ? sessionNavigationId : undefined"
          :api="platformApi"
          :user="user"
          @invitations-changed="refreshInvitationCount"
        />
        <SyncAdmin
          v-else-if="user && route.name === 'sync'"
          :api="platformApi"
          :user="user"
          :initial-run-id="route.initialRunId"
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
          :initial-lease-id="route.initialLeaseId"
          :show-transfer-settings="route.showTransferSettings"
        />
        <OpsHealth
          v-else-if="user && route.name === 'admin-ops-health'"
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
          :initial-hospital-id="route.initialHospitalId"
          :initial-environment-id="route.initialEnvironmentId"
          :initial-asset-id="route.initialAssetId"
        />
      </main>
    </div>
  </div>
</template>
