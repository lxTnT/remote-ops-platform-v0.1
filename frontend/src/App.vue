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
  type AuthMethods,
  type CurrentUser,
} from '@/api/platform'
import companyLogo from '@/assets/company-logo.png'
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
import { useLeaseExpiryWatch } from '@/leaseExpiryWatch'
import { helpPath, navigate, routePath, useRouter } from '@/router'
import { clearPrivateFilters } from '@/privateFilters'
import { routeLabel as routeLabelFor } from '@/routeMetadata'
import { clearWorkspaceState } from '@/workspaceFlow'

const user = ref<CurrentUser | null>(null)
const platformName = '联影智能远程管理平台'
const authState = ref<
  'loading' | 'ready' | 'signed-out' | 'disabled' | 'forbidden' | 'error'
>('loading')
const authError = ref('')
const loginUsernameInput = ref<HTMLInputElement | null>(null)
const loginPasswordInput = ref<HTMLInputElement | null>(null)
const loginPasswordVisible = ref(false)
const localLoginSelected = ref(false)
const loginOptionsOpen = ref(false)
const authMethods = ref<AuthMethods>({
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
const confirmPassword = ref('')
const confirmPasswordInput = ref<HTMLInputElement | null>(null)
const confirmPasswordError = ref('')
const passwordsVisible = ref(false)
const passwordSubmitting = ref(false)
const passwordError = ref('')
const passwordHints = computed(() => [
  { label: '至少 12 个字符', met: [...newPassword.value].length >= 12 },
  { label: '大写和小写字母', met: /\p{Uppercase}/u.test(newPassword.value) && /\p{Lowercase}/u.test(newPassword.value) },
  { label: '数字和特殊符号', met: /\p{Nd}/u.test(newPassword.value) && /[^A-Za-z0-9]/.test(newPassword.value) },
])
const route = useRouter()
const sessionNavigationId = ref(0)
const compactLayout = ref(false)
const mobileNavigation = ref<HTMLDialogElement | null>(null)
const mobileMenuTrigger = ref<HTMLButtonElement | null>(null)
const mobileNavigationOpen = ref(false)
const accountActions = ref<HTMLElement | null>(null)
let compactMedia: MediaQueryList | undefined

function syncCompactLayout() {
  compactLayout.value = compactMedia?.matches ?? false
}

function openMobileNavigation() {
  const dialog = mobileNavigation.value
  if (!dialog || dialog.open) return
  closeAccountMenu()
  dialog.showModal()
  mobileNavigationOpen.value = true
}

function closeMobileNavigation() {
  if (mobileNavigation.value?.open) mobileNavigation.value.close()
  mobileNavigationOpen.value = false
}

function restoreMobileNavigationFocus() {
  mobileNavigationOpen.value = false
  mobileMenuTrigger.value?.focus()
}

function closeAccountMenu(restoreFocus = false) {
  const details = accountActions.value
  if (!(details instanceof HTMLDetailsElement) || !details.open) return
  details.open = false
  if (restoreFocus) details.querySelector('summary')?.focus()
}

function closeAccountMenuOutside(event: PointerEvent) {
  if (event.target instanceof Node && !accountActions.value?.contains(event.target)) {
    closeAccountMenu()
  }
}

watch(route, () => {
  sessionNavigationId.value += 1
  closeMobileNavigation()
  closeAccountMenu()
})

function clearLoginPassword() {
  loginPasswordVisible.value = false
  if (loginPasswordInput.value) loginPasswordInput.value.value = ''
}

function resetLoginCredentials() {
  clearLoginPassword()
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
watch([compactLayout, sidebarVisible], ([isCompact, hasSidebar]) => {
  if (!isCompact || !hasSidebar) closeMobileNavigation()
})
const { count: pendingInvitationCount, refresh: refreshInvitationCount } = useInvitationBadge(
  () => sidebarVisible.value && user.value?.role === 'OPERATOR' && user.value.status === 'ACTIVE'
    ? user.value.id
    : null,
  (signal) => {
    const collaboration = platformApi.collaboration
    return collaboration?.pendingInvitationCount?.(signal) ?? Promise.reject(new Error('邀请数暂不可用'))
  },
)
const { count: activeLeaseCount, expiring, dismiss: dismissLeaseWarning, refresh: refreshLeaseWarnings } = useLeaseExpiryWatch(
  () => sidebarVisible.value && user.value?.role === 'OPERATOR' && user.value.status === 'ACTIVE' ? user.value.id : null,
  (signal) => platformApi.listMyLeases(0, 50, 'current', undefined, signal),
)
const upcomingExpiry = computed(() => expiring.value[0])

function expiryRoute(leaseId: string) {
  return { name: 'sessions', initialLeaseId: leaseId } as const
}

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
  clearPrivateFilters()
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
  if (!login || !loginUsernameInput.value || !loginPasswordInput.value) return
  loginPasswordVisible.value = false
  loginSubmitting.value = true
  loginError.value = ''
  try {
    // Password managers can populate the native controls without an input event.
    await login(loginUsernameInput.value.value, loginPasswordInput.value.value)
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
      loginError.value = authMethods.value.ldap_direct_bind
        ? '域服务暂时无法完成认证，请稍后重试。若持续失败，请联系管理员检查 LDAP 连接。'
        : '域账号登录暂不可用，请稍后重试或使用本地账号。'
    } else {
      loginError.value = safeErrorMessage(error, '登录失败')
    }
  } finally {
    clearLoginPassword()
    loginSubmitting.value = false
  }
}

function clearPasswordChangeDraft() {
  currentPassword.value = ''
  newPassword.value = ''
  confirmPassword.value = ''
  confirmPasswordError.value = ''
  passwordsVisible.value = false
  passwordError.value = ''
}

watch([() => user.value?.id, () => user.value?.password_change_required], clearPasswordChangeDraft)
watch([newPassword, confirmPassword], () => { confirmPasswordError.value = '' })

async function submitPasswordChange() {
  if (passwordSubmitting.value) return
  if (!newPassword.value || newPassword.value !== confirmPassword.value) {
    passwordError.value = ''
    confirmPasswordError.value = '请确认两次输入的新密码一致。'
    await nextTick()
    confirmPasswordInput.value?.focus()
    return
  }
  passwordSubmitting.value = true
  passwordError.value = ''
  try {
    await platformApi.changePassword(currentPassword.value, newPassword.value)
    clearPasswordChangeDraft()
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
    () => upcomingExpiry.value?.label,
  ],
  () => {
    const prefix = upcomingExpiry.value ? `${upcomingExpiry.value.label} · ` : ''
    document.title = `${prefix}${pageTitle()} · ${platformName}`
  },
  { immediate: true },
)

onMounted(async () => {
  compactMedia = window.matchMedia?.('(max-width: 760px)')
  syncCompactLayout()
  compactMedia?.addEventListener('change', syncCompactLayout)
  document.addEventListener('pointerdown', closeAccountMenuOutside)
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
  compactMedia?.removeEventListener('change', syncCompactLayout)
  document.removeEventListener('pointerdown', closeAccountMenuOutside)
  setSessionExpiredHandler(null)
  setAccessPendingHandler(null)
})
</script>

<template>
  <div class="app-shell">
    <header
      class="app-header"
      :class="{
        'app-header--authenticated': authState === 'ready' && user,
        'app-header--signed-out': authState === 'signed-out',
      }"
    >
      <button
        v-if="compactLayout && sidebarVisible"
        ref="mobileMenuTrigger"
        class="shell-icon-button mobile-menu-trigger"
        type="button"
        aria-label="打开导航菜单"
        aria-haspopup="dialog"
        aria-controls="mobile-task-navigation"
        :aria-expanded="mobileNavigationOpen"
        @click="openMobileNavigation"
      >
        <svg viewBox="0 0 20 20" aria-hidden="true"><path d="M3.5 5h13M3.5 10h13M3.5 15h13" /></svg>
      </button>
      <a
        class="brand"
        href="/"
        :aria-label="platformName"
        @click.left.exact.prevent="navigate({ name: 'directory' })"
      >
        <span class="brand-logo" aria-hidden="true">
          <img :src="companyLogo" alt="" width="958" height="158" />
        </span>
        <strong>{{ platformName }}</strong>
      </a>
      <span v-if="compactLayout && authState === 'ready' && user" class="mobile-page-title">
        {{ pageTitle() }}
      </span>
      <component
        :is="compactLayout ? 'details' : 'div'"
        v-if="authState === 'ready' && user"
        ref="accountActions"
        :class="compactLayout ? 'user-menu' : 'user-chip'"
        @keydown.esc.stop="closeAccountMenu(true)"
      >
        <summary v-if="compactLayout" class="shell-icon-button" aria-label="用户菜单">
          <svg viewBox="0 0 20 20" aria-hidden="true">
            <path d="M10 9a2.8 2.8 0 1 0 0-5.6 2.8 2.8 0 0 0 0 5.6ZM4.5 16.5a5.5 5.5 0 0 1 11 0" />
          </svg>
        </summary>
        <div class="account-controls">
          <span>{{ user.name }}</span>
          <small>{{ user.role === 'ADMIN' ? '管理员' : '运维人员' }}</small>
          <a
            v-if="activeLeaseCount"
            href="/sessions"
            :class="['secondary-button', { 'lease-expiry-link': expiring.length }]"
            @click.left.exact.prevent="navigate({ name: 'sessions' })"
          >{{ expiring.length ? `${expiring.length} 个即将到期` : `活动会话 ${activeLeaseCount}` }}</a>
          <a
            v-if="canOpenManual"
            :href="helpPath(accessPending ? 'sign-in' : undefined)"
            :aria-current="route.name === 'help' ? 'page' : undefined"
            class="secondary-button manual-header-link"
            data-testid="app-manual-link"
            @click.left.exact.prevent="navigate({ name: 'help', chapterId: accessPending ? 'sign-in' : undefined })"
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
      </component>
    </header>

    <div
      class="app-layout"
      :class="{ 'with-sidebar': sidebarVisible, 'auth-layout': authState === 'signed-out' }"
    >
      <AppSidebar
        v-if="sidebarVisible && user && !compactLayout"
        :class="{ 'manual-sidebar-static': route.name === 'help' }"
        :user="user"
        :route="route"
        :pending-invitation-count="pendingInvitationCount"
      />
      <dialog
        v-if="sidebarVisible && user && compactLayout"
        id="mobile-task-navigation"
        ref="mobileNavigation"
        class="mobile-navigation"
        aria-labelledby="mobile-navigation-title"
        @click.self="closeMobileNavigation"
        @close="restoreMobileNavigationFocus"
      >
        <div class="mobile-navigation-heading">
          <h2 id="mobile-navigation-title">导航菜单</h2>
          <button
            class="shell-icon-button"
            type="button"
            aria-label="关闭导航菜单"
            autofocus
            @click="closeMobileNavigation"
          >
            <svg viewBox="0 0 20 20" aria-hidden="true"><path d="m5 5 10 10m0-10L5 15" /></svg>
          </button>
        </div>
        <AppSidebar
          :user="user"
          :route="route"
          :pending-invitation-count="pendingInvitationCount"
          @navigated="closeMobileNavigation"
        />
      </dialog>
      <main
        class="main-content"
        :class="{ 'without-sidebar': !sidebarVisible, 'auth-main': authState === 'signed-out' }"
      >
        <p v-if="logoutError" class="form-error" role="alert">
          {{ logoutError }}
        </p>
        <aside v-if="upcomingExpiry" class="notice warning-notice lease-expiry-banner" aria-label="租约到期提醒">
          <p role="status">
            <strong>{{ upcomingExpiry.lease.hospital_name || '医院信息待同步' }} · {{ upcomingExpiry.lease.environment_name || '远程环境' }}</strong>
            <span>{{ upcomingExpiry.label }}</span>
          </p>
          <div class="lease-expiry-actions">
            <a
              class="secondary-button"
              :href="routePath(expiryRoute(upcomingExpiry.lease.id))"
              @click.left.exact.prevent="navigate(expiryRoute(upcomingExpiry.lease.id))"
            >前往续用</a>
            <button class="ghost-button" type="button" @click="dismissLeaseWarning(upcomingExpiry.lease)">暂不提醒</button>
          </div>
        </aside>
        <StatePanel
          v-if="authState === 'loading'"
          variant="loading"
          class="state-panel--standalone"
          title="正在确认登录状态"
          message="请稍候，正在读取平台登录态。"
        />
        <StatePanel
          v-else-if="authState === 'error'"
          variant="error"
          class="state-panel--standalone"
          title="登录态读取失败"
          :message="authError"
          action-label="重试"
          @retry="loadSession"
        />
        <StatePanel
          v-else-if="authState === 'disabled'"
          variant="forbidden"
          class="state-panel--standalone"
          title="账号已被禁用"
          message="当前账号已被平台停用，请联系平台管理员。"
        />
        <StatePanel
          v-else-if="authState === 'forbidden'"
          variant="forbidden"
          class="state-panel--standalone"
          title="当前账号无访问权限"
          message="当前账号尚无平台访问权限。请联系平台管理员开通。"
          action-label="重试"
          @retry="loadSession"
        />
        <div
          v-else-if="authState === 'signed-out'"
          class="login-layout"
        >
          <div class="login-introduction">
            <img class="login-company-logo" :src="companyLogo" alt="" width="958" height="158" />
            <p class="login-platform-name">{{ platformName }}</p>
            <p>集中管理医院远程环境，在授权范围内申请工作空间。</p>
          </div>
          <section class="signed-out-panel login-panel" aria-labelledby="login-title">
            <h1 id="login-title">登录远程管理平台</h1>
            <p class="muted login-help" aria-live="polite">
              {{ loginProvider === 'LDAP' ? '可输入 Windows 短账号或完整域登录名。' : '使用已开通的本地账号登录。' }}
            </p>
            <form
              id="login-form"
              method="post"
              autocomplete="on"
              class="environment-form"
              data-testid="login-form"
              :data-provider="loginProvider"
              @submit.prevent="submitLogin"
            >
              <label class="full-width" for="login-username">
                用户名
                <input
                  id="login-username"
                  ref="loginUsernameInput"
                  name="username"
                  type="text"
                  autocomplete="username"
                  autocapitalize="none"
                  spellcheck="false"
                  placeholder="请输入用户名"
                  required
                />
              </label>
              <div class="full-width login-password">
                <label for="login-password">密码</label>
                <input
                  id="login-password"
                  ref="loginPasswordInput"
                  name="password"
                  :type="loginPasswordVisible ? 'text' : 'password'"
                  autocomplete="current-password"
                  autocapitalize="none"
                  autocorrect="off"
                  spellcheck="false"
                  required
                />
                <button
                  type="button"
                  class="login-password-toggle"
                  aria-controls="login-password"
                  :disabled="loginSubmitting"
                  @click="loginPasswordVisible = !loginPasswordVisible"
                >
                  {{ loginPasswordVisible ? '隐藏密码' : '显示密码' }}
                </button>
              </div>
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
            <p class="login-contact">登录或授权遇到问题，请联系平台管理员。</p>
          </section>
        </div>
        <section
          v-else-if="
            authState === 'ready' && user && user.password_change_required
          "
          class="signed-out-panel"
        >
          <h1>请先修改密码</h1>
          <p class="muted">
            管理员初始化或重置密码后，必须先设置新的个人密码。
          </p>
          <form class="environment-form" @submit.prevent="submitPasswordChange">
            <label class="full-width">
              当前密码
              <input
                v-model="currentPassword"
                :type="passwordsVisible ? 'text' : 'password'"
                autocomplete="current-password"
                required
              />
            </label>
            <label class="full-width">
              新密码
              <input
                v-model="newPassword"
                :type="passwordsVisible ? 'text' : 'password'"
                autocomplete="new-password"
                aria-describedby="new-password-policy"
                required
              />
            </label>
            <label class="full-width">
              确认新密码
              <input
                ref="confirmPasswordInput"
                v-model="confirmPassword"
                :type="passwordsVisible ? 'text' : 'password'"
                autocomplete="new-password"
                required
                :aria-invalid="confirmPasswordError ? 'true' : undefined"
                :aria-describedby="confirmPasswordError ? 'confirm-password-error' : undefined"
              />
              <p v-if="confirmPasswordError" id="confirm-password-error" class="field-error" role="alert">{{ confirmPasswordError }}</p>
            </label>
            <div id="new-password-policy" class="full-width muted">
              <p>密码格式参考</p>
              <ul>
                <li v-for="hint in passwordHints" :key="hint.label">
                  {{ hint.label }}<span v-if="newPassword"> · {{ hint.met ? '已满足' : '待满足' }}</span>
                </li>
              </ul>
              <p v-if="confirmPassword && !confirmPasswordError">{{ newPassword === confirmPassword ? '两次密码一致' : '两次密码不一致' }}</p>
            </div>
            <p v-if="passwordError" class="form-error" role="alert">{{ passwordError }}</p>
            <div class="form-actions">
              <button class="ghost-button" type="button" :aria-pressed="passwordsVisible" @click="passwordsVisible = !passwordsVisible">
                {{ passwordsVisible ? '隐藏密码' : '显示密码' }}
              </button>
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
            message="暂未获得医院访问权限，仍可接受同事的协作邀请。如需独立申请工作空间，请联系管理员授权。"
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
          <MySessions
            v-if="user && user.role === 'OPERATOR' && user.status === 'ACTIVE'"
            :key="`guest-${user.id}`"
            :api="platformApi"
            :user="user"
          />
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
          @leases-changed="refreshLeaseWarnings"
        />
        <SystemSettings
          v-else-if="user && route.name === 'admin-settings'"
          :key="user.id"
          :api="platformApi"
          :user="user"
          :show-https="route.showHttps"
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
          :initial-asset-section="route.initialAssetSection"
        />
      </main>
    </div>
  </div>
</template>

<style scoped>
.lease-expiry-link {
  color: var(--tone-warning-fg);
  background: var(--tone-warning-bg);
}

.lease-expiry-banner,
.lease-expiry-banner p,
.lease-expiry-actions {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: var(--space-2);
}

.lease-expiry-banner { justify-content: space-between; margin-bottom: var(--space-4); }
.lease-expiry-banner p { margin: 0; overflow-wrap: anywhere; }

.brand {
  min-width: 0;
  text-decoration: none;
}

.brand-logo {
  display: block;
  flex: none;
}

.brand-logo img {
  display: block;
  width: auto;
  height: 26px;
}

.app-header--signed-out .brand-logo {
  display: none;
}

.user-chip .account-controls {
  display: contents;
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
  .app-header {
    position: sticky;
    flex-wrap: nowrap;
    gap: 8px;
    height: 56px;
    min-height: 0;
    padding: 0 12px;
  }

  .brand strong {
    display: none;
  }

  .app-header--signed-out .brand-logo {
    display: block;
  }

  .brand-logo img {
    width: 168px;
    height: auto;
  }

  .app-header--authenticated .brand {
    width: 44px;
    height: 44px;
    flex: none;
    justify-content: center;
  }

  .app-header--authenticated .brand-logo {
    position: relative;
    height: 28px;
    overflow: hidden;
    /* Only the original right-hand symbol fits beside the mobile navigation. */
    aspect-ratio: 139 / 158;
  }

  .app-header--authenticated .brand-logo img {
    position: absolute;
    inset-block-start: 0;
    inset-inline-end: 0;
    width: auto;
    max-width: none;
    height: 100%;
  }

  .mobile-page-title {
    flex: 1;
    min-width: 0;
    overflow: hidden;
    color: var(--fe-ink);
    font-size: var(--text-md, 0.875rem);
    font-weight: 600;
    text-overflow: ellipsis;
    white-space: nowrap;
  }
}

.shell-icon-button {
  display: grid;
  width: 44px;
  height: 44px;
  flex: none;
  place-items: center;
  padding: 0;
  border: 0;
  border-radius: var(--fe-control-radius);
  color: var(--fe-ink);
  background: transparent;
  cursor: pointer;
}

.shell-icon-button:hover,
.user-menu[open] .shell-icon-button {
  background: var(--fe-surface-soft);
}

.shell-icon-button svg {
  width: 20px;
  height: 20px;
  fill: none;
  stroke: currentColor;
  stroke-width: 1.6;
  stroke-linecap: round;
}

.user-menu {
  position: relative;
  margin-inline-start: auto;
}

.user-menu summary {
  list-style: none;
}

.user-menu summary::-webkit-details-marker {
  display: none;
}

.user-menu .account-controls {
  position: absolute;
  inset-block-start: calc(100% + 4px);
  inset-inline-end: 0;
  display: grid;
  width: min(15rem, calc(100vw - 24px));
  gap: 8px;
  padding: 12px;
  border: 1px solid var(--fe-border);
  border-radius: 10px;
  background: var(--fe-surface);
  box-shadow: 0 12px 26px rgb(20 42 59 / 14%);
}

.user-menu .account-controls span {
  overflow-wrap: anywhere;
  font-weight: 600;
}

.user-menu .account-controls small {
  margin-bottom: 4px;
  color: var(--fe-muted);
  font-size: var(--text-xs, 0.75rem);
}

.user-menu .account-controls a,
.user-menu .account-controls button {
  min-height: 44px;
  justify-content: flex-start;
}

.mobile-navigation {
  position: fixed;
  inset: 0 auto 0 0;
  width: min(19rem, calc(100vw - 44px));
  height: 100dvh;
  max-width: none;
  max-height: none;
  margin: 0;
  padding: 0;
  overflow: auto;
  overscroll-behavior: contain;
  border: 0;
  color: var(--fe-ink);
  background: var(--fe-surface);
}

.mobile-navigation::backdrop {
  background: rgb(20 42 59 / 42%);
}

.mobile-navigation-heading {
  position: sticky;
  z-index: 1;
  top: 0;
  display: flex;
  min-height: 56px;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
  padding: 6px 12px 6px 16px;
  border-bottom: 1px solid var(--fe-border);
  background: var(--fe-surface);
}

.mobile-navigation-heading h2 {
  margin: 0;
  font-size: var(--text-lg, 1rem);
}

.mobile-navigation :deep(.app-sidebar) {
  position: static;
  z-index: auto;
  display: block;
  padding: 12px 12px 24px;
  border: 0;
}

.mobile-navigation :deep(.sidebar-nav) {
  grid-template-columns: minmax(0, 1fr);
  gap: 16px;
}

.mobile-navigation :deep(.sidebar-group) {
  display: grid;
}

.mobile-navigation :deep(.audit-sidebar-group:not([open]) > .audit-sidebar-sections) {
  display: none;
}

.mobile-navigation :deep(.sidebar-group h2),
.mobile-navigation :deep(.sidebar-role) {
  display: block;
}

.mobile-navigation :deep(.sidebar-role) {
  display: flex;
}

.mobile-navigation :deep(.sidebar-link) {
  width: 100%;
  min-width: 0;
  min-height: 44px;
}

.mobile-navigation :deep(.audit-sidebar-summary) {
  min-height: 44px;
}

.mobile-navigation :deep(.audit-sidebar-link) {
  padding-inline-start: 28px;
}

:global(body:has(.mobile-navigation[open])) {
  overflow: hidden;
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
  min-height: calc(100svh - 72px);
  padding: 24px 16px;
}

.login-layout {
  display: grid;
  width: min(100%, 58rem);
  grid-template-columns: minmax(0, 1fr) minmax(0, 26rem);
  align-items: center;
  gap: clamp(24px, 6vw, 80px);
}

.login-introduction {
  color: var(--fe-muted);
  font-size: var(--text-lg, 1rem);
  line-height: 1.65;
}

.login-company-logo {
  display: block;
  width: min(100%, 240px);
  height: auto;
  margin-bottom: var(--space-5);
}

.login-platform-name {
  margin-bottom: 12px;
  color: var(--fe-ink);
  font-size: var(--text-3xl, 1.75rem);
  font-weight: 600;
  line-height: 1.3;
}

.login-panel {
  width: 100%;
  margin: 0;
  padding: clamp(20px, 4vw, 32px);
}

.login-panel h1 {
  margin-bottom: 8px;
  font-size: 1.25rem;
}

.login-help {
  margin: 0;
}

.login-submit {
  width: 100%;
}

.login-password {
  display: grid;
  grid-template-columns: minmax(0, 1fr) auto;
  align-items: center;
}

.login-password input {
  grid-column: 1 / -1;
  grid-row: 2;
  margin-top: 2px;
}

.login-password input::-ms-reveal {
  display: none;
}

.login-password-toggle {
  grid-column: 2;
  grid-row: 1;
  min-height: 32px;
  padding: 4px 6px;
  margin-right: -6px;
  border: 0;
  border-radius: var(--fe-control-radius);
  background: transparent;
  color: var(--fe-brand-strong);
  font: inherit;
  font-size: var(--text-sm);
  font-weight: 500;
}

.login-password-toggle:hover:not(:disabled) {
  background: var(--fe-brand-soft);
}

.login-contact {
  margin: 16px 0 0;
  color: var(--fe-muted);
  font-size: var(--text-sm, 0.8125rem);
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

@media (max-width: 760px) {
  .auth-main {
    min-height: calc(100svh - 56px);
    align-content: start;
    padding: 24px 16px;
  }

  .login-layout {
    max-width: 26rem;
    grid-template-columns: minmax(0, 1fr);
  }

  .login-introduction {
    display: none;
  }
}
</style>
