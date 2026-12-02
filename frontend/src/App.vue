<script setup lang="ts">
/* eslint-disable vue/html-self-closing */
import { computed, nextTick, onBeforeUnmount, onMounted, ref, watch } from 'vue'

import {
  ApiError,
  isAuthenticationError,
  isDisabledUserError,
  isPermissionError,
  platformApi,
  safeErrorMessage,
  setAccessPendingHandler,
  setSessionExpiredHandler,
  type CurrentUser,
} from '@/api/platform'
import HospitalDetail from '@/components/HospitalDetail.vue'
import HospitalDirectory from '@/components/HospitalDirectory.vue'
import AdminUsers from '@/components/AdminUsers.vue'
import AccessManagement from '@/components/AccessManagement.vue'
import AdminDashboard from '@/components/AdminDashboard.vue'
import AdminAudit from '@/components/AdminAudit.vue'
import OpsHealth from '@/components/OpsHealth.vue'
import PortalDashboard from '@/components/PortalDashboard.vue'
import WorkspaceResources from '@/components/WorkspaceResources.vue'
import StatePanel from '@/components/StatePanel.vue'
import SyncAdmin from '@/components/SyncAdmin.vue'
import SystemSettings from '@/components/SystemSettings.vue'
import MySessions from '@/components/MySessions.vue'
import AppSidebar from '@/components/AppSidebar.vue'
import UserManual from '@/components/UserManual.vue'
import { useInvitationBadge } from '@/invitationBadge'
import { helpPath, navigate, useRouter } from '@/router'
import { routeLabel as routeLabelFor } from '@/routeMetadata'
import { clearWorkspaceState } from '@/workspaceFlow'

const user = ref<CurrentUser | null>(null)
const platformName = '联影智能远程管理平台'
const authState = ref<
  'loading' | 'ready' | 'signed-out' | 'disabled' | 'forbidden' | 'error'
>('loading')
const authError = ref('')
const loginUsername = ref('')
const loginUsernameInput = ref<HTMLInputElement | null>(null)
const loginPassword = ref('')
const localLoginSelected = ref(false)
const loginOptionsOpen = ref(false)
const authMethods = ref({
  local_enabled: true,
  ldap_enabled: false,
  ldap_configured: false,
})
const domainLoginAvailable = computed(
  () =>
    authMethods.value.ldap_enabled &&
    authMethods.value.ldap_configured &&
    typeof platformApi.loginDomain === 'function',
)
const loginProvider = computed(() =>
  domainLoginAvailable.value && !localLoginSelected.value ? 'LDAP' : 'LOCAL',
)
const canSwitchLoginProvider = computed(
  () => domainLoginAvailable.value && authMethods.value.local_enabled,
)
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
async function switchLoginProvider() {
  if (loginSubmitting.value || !canSwitchLoginProvider.value) return
  localLoginSelected.value = !localLoginSelected.value
  loginOptionsOpen.value = false
  resetLoginCredentials()
  await nextTick()
  loginUsernameInput.value?.focus()
}
const accessPending = computed(() => user.value?.access_pending === true)
const canOpenManual = computed(
  () =>
    authState.value === 'ready' &&
    user.value?.status === 'ACTIVE' &&
    !user.value.password_change_required,
)
const sidebarVisible = computed(
  () =>
    authState.value === 'ready' &&
    user.value !== null &&
    !user.value.password_change_required &&
    !accessPending.value,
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
  localLoginSelected.value = false
  loginOptionsOpen.value = false
  resetLoginCredentials()
}

function handleAccessPending() {
  if (authState.value === 'ready' && user.value?.auth_provider === 'LDAP') {
    user.value = { ...user.value, access_pending: true }
  }
}

async function submitLogin() {
  if (loginSubmitting.value) return
  const provider = loginProvider.value
  const login = provider === 'LDAP' ? platformApi.loginDomain : platformApi.loginLocal
  if (!login) return
  loginSubmitting.value = true
  loginError.value = ''
  try {
    await login(loginUsername.value, loginPassword.value)
    loginPassword.value = ''
    await loadSession()
  } catch (error) {
    if (error instanceof ApiError && error.code === 'AUTHENTICATION_FAILED') {
      loginError.value =
        provider === 'LDAP'
          ? '域账号登录失败。请核对 Windows 短账号或完整域登录名，以及域账号密码。'
          : '登录失败，请确认账号和密码。'
    } else if (
      provider === 'LDAP' &&
      error instanceof ApiError &&
      error.code === 'DIRECTORY_UNAVAILABLE'
    ) {
      loginError.value = '域账号登录暂不可用，请稍后重试或使用本地账号。'
    } else {
      loginError.value = safeErrorMessage(error, '登录失败')
    }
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
    handleSessionExpired()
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
  if (authState.value !== 'ready') return '登录'
  if (user.value?.password_change_required) return '修改密码'
  if (route.value.name === 'help' && canOpenManual.value) return routeLabel()
  if (accessPending.value) return '等待授权'
  return routeLabel()
}

watch(
  [
    () => route.value.name,
    authState,
    accessPending,
    () => user.value?.password_change_required,
  ],
  () => {
    document.title = `${pageTitle()} · ${platformName}`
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
setAccessPendingHandler(handleAccessPending)
onBeforeUnmount(() => {
  setSessionExpiredHandler(null)
  setAccessPendingHandler(null)
})
</script>

<template>
  <div class="app-shell">
    <header class="app-header">
      <button
        class="brand"
        type="button"
        @click="navigate({ name: 'directory' })"
      >
        <span class="brand-mark" aria-hidden="true">远</span>
        <strong>{{ platformName }}</strong>
      </button>
      <div v-if="authState === 'ready' && user" class="user-chip">
        <span>{{ user.name }}</span>
        <small>{{ user.role === 'ADMIN' ? '管理员' : '运维人员' }}</small>
        <a
          v-if="canOpenManual"
          :href="helpPath(accessPending ? 'sign-in' : undefined)"
          :aria-current="route.name === 'help' ? 'page' : undefined"
          class="secondary-button manual-header-link"
          data-testid="app-manual-link"
          @click.exact.prevent="navigate({ name: 'help', chapterId: accessPending ? 'sign-in' : undefined })"
        >
          使用手册
        </a>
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

    <div
      class="app-layout"
      :class="{ 'with-sidebar': sidebarVisible, 'auth-layout': authState === 'signed-out' }"
    >
      <AppSidebar
        v-if="sidebarVisible && user"
        :class="{ 'manual-sidebar-static': route.name === 'help' }"
        :user="user"
        :route="route"
        :pending-invitation-count="pendingInvitationCount"
      />
      <main
        class="main-content"
        :class="{ 'without-sidebar': !sidebarVisible, 'auth-main': authState === 'signed-out' }"
      >
        <div v-if="authState === 'ready' && user && !accessPending" class="breadcrumb">
          {{ platformName }} <span>/</span> {{ routeLabel() }}
        </div>
        <p v-if="logoutError" class="form-error" role="alert">
          {{ logoutError }}
        </p>
        <StatePanel
          v-if="authState === 'loading'"
          class="state-panel--standalone"
          title="正在确认登录状态"
          message="请稍候，正在读取平台登录态。"
        />
        <StatePanel
          v-else-if="authState === 'error'"
          class="state-panel--standalone"
          title="登录态读取失败"
          :message="authError"
          action-label="重试"
          @retry="loadSession"
        />
        <StatePanel
          v-else-if="authState === 'disabled'"
          class="state-panel--standalone"
          title="账号已被禁用"
          message="当前飞书账号已被平台禁用，请联系管理员处理。"
        />
        <StatePanel
          v-else-if="authState === 'forbidden'"
          class="state-panel--standalone"
          title="当前账号无访问权限"
          message="登录身份已确认，但平台拒绝了当前账号的访问请求。"
          action-label="重试"
          @retry="loadSession"
        />
        <section
          v-else-if="authState === 'signed-out'"
          class="signed-out-panel login-panel"
          aria-labelledby="login-title"
        >
          <h1 id="login-title">登录</h1>
          <p class="muted login-help" aria-live="polite">
            {{ loginProvider === 'LDAP' ? '可输入 Windows 短账号或完整域登录名。' : '使用已开通的本地账号登录。' }}
          </p>
          <form
            class="environment-form"
            data-testid="login-form"
            :data-provider="loginProvider"
            @submit.prevent="submitLogin"
          >
            <label class="full-width">
              用户名
              <input
                ref="loginUsernameInput"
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
            <p v-if="loginError" class="form-error full-width" role="alert">
              {{ loginError }}
            </p>
            <div class="form-actions">
              <button
                class="primary-button login-submit"
                type="submit"
                :disabled="loginSubmitting"
              >
                {{ loginSubmitting ? '登录中…' : '登录' }}
              </button>
            </div>
          </form>
          <div v-if="canSwitchLoginProvider" class="login-provider-options">
            <button
              v-if="loginProvider === 'LDAP'"
              type="button"
              class="login-provider-disclosure"
              data-testid="login-provider-disclosure"
              aria-controls="login-provider-options"
              :aria-expanded="loginOptionsOpen"
              :disabled="loginSubmitting"
              @click="loginOptionsOpen = !loginOptionsOpen"
            >
              其他登录方式
            </button>
            <div id="login-provider-options">
              <button
                v-if="loginOptionsOpen || loginProvider === 'LOCAL'"
                type="button"
                class="login-provider-switch"
                data-testid="login-provider-switch"
                :disabled="loginSubmitting"
                @click="switchLoginProvider"
              >
                {{ loginProvider === 'LDAP' ? '本地账号登录' : '返回域账号登录' }}
              </button>
            </div>
          </div>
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
        <UserManual
          v-else-if="canOpenManual && user && route.name === 'help'"
          :audience="accessPending ? 'OPERATOR' : user.role"
          :chapter-id="route.chapterId"
        />
        <template v-else-if="authState === 'ready' && accessPending">
          <StatePanel
            class="state-panel--standalone"
            title="已登录，等待授权"
            message="当前没有可访问的医院，请联系管理员。授权完成后可刷新权限。"
            action-label="刷新权限"
            @retry="loadSession"
          />
          <p v-if="canOpenManual" class="pending-manual-actions">
            <a
              :href="helpPath('sign-in')"
              class="secondary-button compact-button"
              data-testid="pending-manual-link"
              @click.exact.prevent="navigate({ name: 'help', chapterId: 'sign-in' })"
            >
              查看登录与授权指南
            </a>
          </p>
        </template>
        <HospitalDirectory
          v-else-if="user && route.name === 'directory'"
          :api="platformApi"
          :user="user"
        />
        <PortalDashboard
          v-else-if="user && route.name === 'dashboard'"
          :key="user.id"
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
        <SystemSettings
          v-else-if="user && route.name === 'admin-settings'"
          :key="user.id"
          :api="platformApi"
          :user="user"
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
        <AccessManagement
          v-else-if="user && (route.name === 'admin-access' || route.name === 'admin-groups')"
          :key="JSON.stringify([user.id, user.role, user.status, route])"
          :api="platformApi"
          :user="user"
          :module="route.name === 'admin-groups' ? 'groups' : 'grants'"
          :user-id="route.name === 'admin-access' ? route.userId : undefined"
          :group-id="route.groupId"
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
          :show-lease-releases="route.showLeaseReleases"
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

<style scoped>
.brand-mark {
  flex: 0 0 38px;
}

.manual-header-link {
  white-space: nowrap;
}

.manual-header-link[aria-current='page'] {
  color: var(--fe-brand-strong);
  background: var(--fe-surface-soft);
}

.pending-manual-actions {
  margin: 12px auto 0;
  text-align: center;
}

@media (max-width: 760px) {
  .user-chip {
    max-width: 100%;
    flex-wrap: wrap;
    justify-content: flex-end;
  }

  .manual-sidebar-static {
    position: static;
  }
}

.app-layout.auth-layout {
  display: grid;
  grid-template-columns: minmax(0, 1fr);
}

.auth-main {
  display: grid;
  align-content: center;
  justify-items: center;
  box-sizing: border-box;
  gap: 12px;
  padding: clamp(24px, 7vh, 72px) 18px;
}

.login-panel {
  width: min(420px, 100%);
  margin: 0;
  padding: clamp(22px, 5vw, 36px);
}

.login-panel h1 {
  margin-bottom: 8px;
}

.login-help {
  margin: 0;
}

.login-submit {
  width: 100%;
}

.login-provider-options {
  margin-top: 16px;
  padding-top: 10px;
  text-align: center;
  border-top: 1px solid var(--fe-border);
}

.login-provider-disclosure,
.login-provider-switch {
  min-height: 32px;
  max-width: 100%;
  padding: 5px 8px;
  border: 0;
  border-radius: var(--fe-control-radius);
  background: transparent;
  font: inherit;
  font-size: 0.85rem;
  font-weight: 600;
}

.login-provider-disclosure {
  color: var(--fe-muted);
}

.login-provider-switch {
  color: var(--fe-brand-strong);
}

.login-provider-switch:hover:not(:disabled),
.login-provider-disclosure:hover:not(:disabled) {
  background: var(--fe-brand-soft);
}
</style>
