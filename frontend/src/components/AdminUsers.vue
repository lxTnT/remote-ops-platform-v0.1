<script setup lang="ts">
/* eslint-disable vue/html-indent, vue/html-closing-bracket-newline, vue/html-self-closing, vue/multiline-html-element-content-newline */
import { computed, nextTick, onBeforeUnmount, reactive, ref, useId, watch } from 'vue'
import { readFilters, writeFilters } from '@/privateFilters'

import {
  ApiError,
  type AccessUser,
  type CreateLocalUserInput,
  type CurrentUser,
  type LocalUser,
  type PlatformApi,
  type UpdateLocalUserInput,
  type UserRole,
  type UserStatus,
  isPermissionError,
  safeErrorMessage,
} from '@/api/platform'
import { validationField } from '@/api/validationField'
import { formatApiDateTime, parseApiDateTime } from '@/dateTime'
import { navigate, routePath } from '@/router'
import { statusTone } from '@/statusTone'

import AccessPagination from './AccessPagination.vue'
import StatePanel from './StatePanel.vue'
import DirectoryEnrollment from './DirectoryEnrollment.vue'

const props = defineProps<{
  api: PlatformApi
  user: CurrentUser
}>()

type ViewState = 'loading' | 'ready' | 'error' | 'forbidden'
type DialogMode = 'create' | 'edit' | 'reset' | null
type AccountField = 'username' | 'name' | 'role' | 'status' | 'password'

interface UserListQuery {
  q: string
  pendingOnly: boolean
  offset: number
}

const pageSize = 20
const firstPage: UserListQuery = { q: '', pendingOnly: false, offset: 0 }
const users = ref<AccessUser[]>([])
const total = ref(0)
const applied = ref(firstPage)
const searchDraft = ref('')
const pendingDraft = ref(false)
let lastRequest = firstPage
let listRequest: AbortController | null = null
const state = ref<ViewState>('loading')
const canManage = computed(() => props.user.role === 'ADMIN' && props.user.status === 'ACTIVE' && state.value !== 'forbidden')
const errorMessage = ref('')
const noticeMessage = ref('')
const dialogMode = ref<DialogMode>(null)
const selectedUser = ref<LocalUser | null>(null)
const submitting = ref(false)
const dialogError = ref('')
const fieldIssue = ref<{ field: AccountField; message: string } | null>(null)
const fieldIdPrefix = useId()
let dialogRevision = 0
const dialog = ref<HTMLElement | null>(null)
const confirmationDialog = ref<HTMLElement | null>(null)
let returnFocus: HTMLElement | null = null
let confirmationReturnFocus: HTMLElement | null = null
const confirmationMessage = ref('')
const confirmationAction = ref<(() => Promise<void>) | null>(null)
const unlockingUserId = ref<string | null>(null)

const createForm = reactive<{
  username: string
  name: string
  password: string
  role: UserRole
}>({ username: '', name: '', password: '', role: 'OPERATOR' })

const editForm = reactive<{
  name: string
  role: UserRole
  status: UserStatus
}>({ name: '', role: 'OPERATOR', status: 'ACTIVE' })

const resetForm = reactive({ password: '' })

const roleLabels: Record<UserRole, string> = {
  ADMIN: '管理员',
  OPERATOR: '运维人员',
}
const statusLabels: Record<UserStatus, string> = {
  ACTIVE: '启用',
  DISABLED: '停用',
}
const accountFields: Record<Exclude<DialogMode, null>, readonly (AccountField | 'new_password')[]> = {
  create: ['username', 'name', 'role', 'password'],
  edit: ['name', 'role', 'status'],
  reset: ['new_password', 'password'],
}
const accountFieldLabels: Record<AccountField, string> = {
  username: '用户名',
  name: '显示名',
  role: '角色',
  status: '账号状态',
  password: '密码',
}

function formatDate(value: string | null): string {
  return value ? formatApiDateTime(value) : '—'
}

function isLocked(user: LocalUser): boolean {
  if (!user.locked_until) return false
  const timestamp = parseApiDateTime(user.locked_until)
  return timestamp === null || timestamp.getTime() > Date.now()
}

function errorText(error: unknown, fallback: string): string {
  if (error instanceof ApiError) {
    const messages: Record<string, string> = {
      LAST_ADMIN_PROTECTED: '操作被拒绝：系统必须保留至少一个启用管理员。',
      LAST_LOCAL_ADMIN_PROTECTED:
        '操作被拒绝：必须保留至少一个可用的本地维护管理员。',
      LOCAL_AUTH_ONLY: '此操作仅适用于本地账号，不能修改域密码或目录锁定状态。',
      SELF_MODIFICATION_PROTECTED: '操作被拒绝：不能停用或降级当前登录管理员。',
      SELF_ADMIN_PROTECTED: '操作被拒绝：不能修改当前登录管理员的关键状态。',
      USERNAME_CONFLICT: '用户名已存在，请更换后重试。',
      USERNAME_INVALID: '用户名不能包含空白字符，长度不能超过 128 位。',
      PASSWORD_POLICY_VIOLATION:
        '密码不符合规则：至少 12 位，且包含大写、小写、数字和特殊符号。',
      AUTH_USER_DISABLED: '该用户已停用，无法继续操作。',
      FORBIDDEN: '当前账号没有用户管理权限。',
    }
    return messages[error.code] ?? safeErrorMessage(error, fallback)
  }
  return safeErrorMessage(error, fallback)
}

function fieldErrorId(field: AccountField): string {
  return `${fieldIdPrefix}-${field}-error`
}

function descriptionIds(field: AccountField, other?: string): string | undefined {
  if (fieldIssue.value?.field !== field) return other
  return other ? `${other} ${fieldErrorId(field)}` : fieldErrorId(field)
}

function showFieldIssue(field: AccountField, message: string): void {
  dialogError.value = ''
  fieldIssue.value = { field, message }
  const revision = dialogRevision
  void nextTick(() => {
    if (revision === dialogRevision && fieldIssue.value?.field === field) {
      dialog.value?.querySelector<HTMLElement>(`[data-user-field="${field}"]`)?.focus()
    }
  })
}

function clearFieldIssue(field: AccountField): void {
  if (fieldIssue.value?.field === field) fieldIssue.value = null
}

function showDialogError(error: unknown, mode: Exclude<DialogMode, null>, fallback: string): void {
  const allowed = accountFields[mode]
  const code = error instanceof ApiError ? error.code : undefined
  const codeField = code === 'USERNAME_INVALID' || code === 'USERNAME_CONFLICT' ? 'username'
    : code === 'PASSWORD_POLICY_VIOLATION' ? 'password' : undefined
  const field = validationField(error, allowed) ?? (codeField && allowed.includes(codeField) ? codeField : undefined)
  if (!field) {
    dialogError.value = errorText(error, fallback)
    return
  }
  const visibleField = field === 'new_password' ? 'password' : field
  showFieldIssue(visibleField, codeField === visibleField
    ? errorText(error, fallback) : `请核对${accountFieldLabels[visibleField]}后重试。`)
}

function clearSecrets(): void {
  createForm.password = ''
  resetForm.password = ''
}

function clearDialog(): void {
  dialogRevision += 1
  dialogMode.value = null
  selectedUser.value = null
  dialogError.value = ''
  fieldIssue.value = null
  submitting.value = false
  createForm.username = ''
  createForm.name = ''
  createForm.role = 'OPERATOR'
  editForm.name = ''
  editForm.role = 'OPERATOR'
  editForm.status = 'ACTIVE'
  clearSecrets()
  const target = returnFocus
  returnFocus = null
  if (target) void nextTick(() => target.focus())
}

function requestConfirmation(
  message: string,
  action: () => Promise<void>,
): void {
  confirmationReturnFocus = document.activeElement as HTMLElement | null
  confirmationMessage.value = message
  confirmationAction.value = action
}

function cancelConfirmation(): void {
  if (submitting.value) return
  confirmationMessage.value = ''
  confirmationAction.value = null
  const target = confirmationReturnFocus
  confirmationReturnFocus = null
  void nextTick(() => target?.focus())
}

function trapTab(event: KeyboardEvent, target: HTMLElement | null): void {
  if (event.key !== 'Tab' || !target) return
  const controls = Array.from(
    target.querySelectorAll<HTMLElement>(
      'button:not([disabled]), input:not([disabled]), textarea:not([disabled]), select:not([disabled])',
    ),
  )
  if (!controls.length) return
  const first = controls[0]
  const last = controls[controls.length - 1]
  if (event.shiftKey && document.activeElement === first) {
    event.preventDefault()
    last.focus()
  } else if (!event.shiftKey && document.activeElement === last) {
    event.preventDefault()
    first.focus()
  }
}

function handleDialogKeydown(event: KeyboardEvent): void {
  if (event.key === 'Escape') {
    event.preventDefault()
    closeDialog()
    return
  }
  trapTab(event, dialog.value)
}

function handleConfirmationKeydown(event: KeyboardEvent): void {
  if (event.key === 'Escape') {
    event.preventDefault()
    cancelConfirmation()
    return
  }
  trapTab(event, confirmationDialog.value)
}

async function confirmRequested(): Promise<void> {
  const action = confirmationAction.value
  if (!action) return
  confirmationMessage.value = ''
  confirmationAction.value = null
  confirmationReturnFocus = null
  await action()
}

function openCreate(): void {
  const trigger = document.activeElement as HTMLElement | null
  clearDialog()
  returnFocus = trigger
  dialogMode.value = 'create'
}

function openEdit(user: LocalUser): void {
  const trigger = document.activeElement as HTMLElement | null
  clearDialog()
  returnFocus = trigger
  selectedUser.value = user
  editForm.name = user.name
  editForm.role = user.role
  editForm.status = user.status
  dialogMode.value = 'edit'
}

function openReset(user: LocalUser): void {
  if (user.auth_provider === 'LDAP') return
  const trigger = document.activeElement as HTMLElement | null
  clearDialog()
  returnFocus = trigger
  selectedUser.value = user
  dialogMode.value = 'reset'
}

function validatePassword(password: string): string {
  if (password.length < 12) return '密码至少需要 12 位。'
  if (!/[a-z]/.test(password)) return '密码必须包含小写字母。'
  if (!/[A-Z]/.test(password)) return '密码必须包含大写字母。'
  if (!/[0-9]/.test(password)) return '密码必须包含数字。'
  if (!/[^A-Za-z0-9]/.test(password)) return '密码必须包含特殊符号。'
  return ''
}

function validateUsername(username: string): string {
  const normalized = username.trim()
  if (!normalized) return '请填写用户名。'
  if (normalized.length > 128) return '用户名长度不能超过 128 位。'
  if (/\s/.test(normalized)) return '用户名不能包含空白字符。'
  return ''
}

function restoredQuery(): UserListQuery {
  if (window.location.pathname !== '/admin/users') return firstPage
  const params = readFilters(props.user.id)
  const saved = window.history.state?.adminUsersList
  const q = params.get('q') ?? ''
  if (
    saved?.ownerId === props.user.id && saved.hasQuery === Boolean(q) &&
    q.length <= 128 && typeof saved.pendingOnly === 'boolean' &&
    Number.isInteger(saved.offset) && saved.offset >= 0 && saved.offset <= 100_000
  ) {
    return { q, pendingOnly: saved.pendingOnly, offset: saved.offset }
  }
  return firstPage
}

async function load(query: UserListQuery = applied.value): Promise<void> {
  listRequest?.abort()
  users.value = []
  total.value = 0
  if (props.user.role !== 'ADMIN' || props.user.status !== 'ACTIVE') {
    state.value = 'forbidden'
    return
  }
  const request = new AbortController()
  listRequest = request
  lastRequest = query
  state.value = 'loading'
  errorMessage.value = ''
  try {
    if (!props.api.listAccessUsers) throw new Error('Access user query unavailable')
    const page = await props.api.listAccessUsers({
      q: query.q || undefined,
      pendingOnly: query.pendingOnly || undefined,
      offset: query.offset,
      limit: pageSize,
    }, request.signal)
    if (request.signal.aborted) return
    if (query.offset > 0 && !page.items.length && page.total > 0) {
      await load({ ...query, offset: 0 })
      return
    }
    users.value = page.items
    total.value = page.total
    applied.value = { ...query, offset: page.total ? page.offset : 0 }
    if (window.location.pathname === '/admin/users') {
      const { q, pendingOnly, offset } = applied.value
      writeFilters('/admin/users', new URLSearchParams(q ? { q } : {}), props.user.id, false)
      window.history.replaceState({
        ...window.history.state,
        adminUsersList: { pendingOnly, offset, hasQuery: Boolean(q), ownerId: props.user.id },
      }, '')
    }
    state.value = 'ready'
  } catch (error) {
    if (request.signal.aborted) return
    state.value = isPermissionError(error) ? 'forbidden' : 'error'
    errorMessage.value = errorText(error, '用户列表加载失败。')
  }
}

function search(): void {
  void load({ q: searchDraft.value.trim(), pendingOnly: pendingDraft.value, offset: 0 })
}

async function reloadAfterSuccess(message: string): Promise<void> {
  clearDialog()
  noticeMessage.value = message
  await load()
}

async function createUser(): Promise<void> {
  if (submitting.value || dialogMode.value !== 'create') return
  const username = createForm.username.trim()
  const name = createForm.name.trim()
  const usernameError = validateUsername(username)
  const passwordError = validatePassword(createForm.password)
  if (usernameError) {
    showFieldIssue('username', usernameError)
    clearSecrets()
    return
  }
  if (!name) {
    showFieldIssue('name', '请填写显示名。')
    clearSecrets()
    return
  }
  if (passwordError) {
    showFieldIssue('password', passwordError)
    clearSecrets()
    return
  }
  submitting.value = true
  dialogError.value = ''
  fieldIssue.value = null
  const revision = dialogRevision
  try {
    const input: CreateLocalUserInput = {
      username,
      name,
      password: createForm.password,
      role: createForm.role,
    }
    await props.api.createLocalUser(input)
    if (revision === dialogRevision) await reloadAfterSuccess('用户已创建；首次登录必须修改临时密码。')
  } catch (error) {
    if (revision === dialogRevision) showDialogError(error, 'create', '用户创建失败。')
  } finally {
    // Never leave a temporary password in reactive state after the request.
    if (revision === dialogRevision) {
      clearSecrets()
      submitting.value = false
    }
  }
}

async function updateUser(skipConfirmation = false): Promise<void> {
  const target = selectedUser.value
  if (!target || submitting.value || dialogMode.value !== 'edit') return
  const name = editForm.name.trim()
  if (!name) {
    showFieldIssue('name', '请填写显示名。')
    return
  }
  const sensitiveChange =
    (target.status !== 'DISABLED' && editForm.status === 'DISABLED') ||
    (target.role === 'ADMIN' && editForm.role === 'OPERATOR')
  if (sensitiveChange && !skipConfirmation) {
    requestConfirmation('停用或降级可能立即影响账号权限，确认继续吗？', () =>
      updateUser(true),
    )
    return
  }
  submitting.value = true
  dialogError.value = ''
  fieldIssue.value = null
  const revision = dialogRevision
  try {
    const input: UpdateLocalUserInput = {
      name,
      role: editForm.role,
      status: editForm.status,
    }
    await props.api.updateLocalUser(target.id, input)
    if (revision === dialogRevision) await reloadAfterSuccess('用户信息已更新。')
  } catch (error) {
    if (revision === dialogRevision) showDialogError(error, 'edit', '用户信息更新失败。')
  } finally {
    if (revision === dialogRevision) submitting.value = false
  }
}

async function resetUserPassword(skipConfirmation = false): Promise<void> {
  const target = selectedUser.value
  if (!target || target.auth_provider === 'LDAP' || submitting.value || dialogMode.value !== 'reset') return
  const passwordError = validatePassword(resetForm.password)
  if (passwordError) {
    showFieldIssue('password', passwordError)
    clearSecrets()
    return
  }
  if (!skipConfirmation) {
    requestConfirmation(
      `确认重置“${target.username}”的密码吗？旧会话会失效，用户下次登录必须修改密码。`,
      () => resetUserPassword(true),
    )
    return
  }
  submitting.value = true
  dialogError.value = ''
  fieldIssue.value = null
  const revision = dialogRevision
  try {
    await props.api.resetLocalUserPassword(target.id, resetForm.password)
    if (revision === dialogRevision) await reloadAfterSuccess('密码已重置；旧会话已失效。')
  } catch (error) {
    if (revision === dialogRevision) showDialogError(error, 'reset', '密码重置失败。')
  } finally {
    if (revision === dialogRevision) {
      clearSecrets()
      submitting.value = false
    }
  }
}

async function unlockUser(
  user: LocalUser,
  skipConfirmation = false,
): Promise<void> {
  // The action is not rendered for a user that is not currently locked. Keep
  // this guard as a second line of defence for stale DOM/event references.
  if (!isLocked(user)) return
  if (!skipConfirmation) {
    requestConfirmation(`确认解锁“${user.username}”吗？`, () =>
      unlockUser(user, true),
    )
    return
  }
  noticeMessage.value = ''
  unlockingUserId.value = user.id
  try {
    await props.api.unlockLocalUser(user.id)
    await reloadAfterSuccess('用户已解锁。')
  } catch (error) {
    errorMessage.value = errorText(error, '用户解锁失败。')
  } finally {
    unlockingUserId.value = null
  }
}

function closeDialog(): void {
  if (submitting.value) return
  clearDialog()
}

onBeforeUnmount(() => {
  listRequest?.abort()
  returnFocus = null
  confirmationReturnFocus = null
  clearDialog()
  cancelConfirmation()
})

watch(dialogMode, (open) => {
  if (open) {
    void nextTick(() =>
      dialog.value
        ?.querySelector<HTMLElement>('input, select, textarea, button')
        ?.focus(),
    )
  }
})
watch(confirmationAction, (open) => {
  if (open) {
    void nextTick(() =>
      confirmationDialog.value?.querySelector('button')?.focus(),
    )
  }
})
watch(
  () => [props.api, props.user.id, props.user.role, props.user.status] as const,
  () => {
    clearDialog()
    cancelConfirmation()
    noticeMessage.value = ''
    const query = restoredQuery()
    searchDraft.value = query.q
    pendingDraft.value = query.pendingOnly
    applied.value = query
    void load(query)
  },
  { immediate: true, flush: 'sync' },
)
</script>

<template>
  <section class="content-section" aria-labelledby="users-title">
    <div class="section-heading">
      <div>
        <h1 id="users-title">平台用户管理</h1>
        <p v-if="canManage" class="muted">
          创建受控本地账号，管理角色、状态和临时密码。密码只在提交时使用，不会被页面保存。
        </p>
        <p v-if="canManage" class="muted">
          用户不可硬删除；请使用停用保留租约、事件和审计历史。
        </p>
      </div>
      <button v-if="canManage" class="primary-button" type="button" @click="openCreate">
        创建用户
      </button>
    </div>

    <StatePanel
      v-if="!canManage"
      variant="forbidden"
      :heading-level="3"
      title="无权查看用户管理"
      message="请联系平台管理员开通用户管理权限。"
      :action-label="user.role === 'ADMIN' && user.status === 'ACTIVE' ? '重新检查权限' : undefined"
      @retry="load(lastRequest)"
    />
    <template v-else>
    <p v-if="noticeMessage" class="notice" role="status">{{ noticeMessage }}</p>
    <p v-if="errorMessage && state === 'ready'" class="notice error-notice" role="alert">
      <span>{{ errorMessage }}</span>
      <button class="secondary-button" type="button" @click="load()">重试</button>
    </p>

    <section class="panel" aria-labelledby="user-list-title">
      <div class="panel-heading">
        <h2 id="user-list-title">账号列表</h2>
        <span v-if="state === 'ready'" class="source-state">共 {{ total }} 个账号</span>
      </div>
      <form class="filter-form account-filters" role="search" aria-label="查找平台账号" @submit.prevent="search">
        <label class="control-field">
          <span>姓名或登录名</span>
          <input v-model="searchDraft" type="search" maxlength="128" />
        </label>
        <label class="control-field">
          <span>医院授权筛选</span>
          <select v-model="pendingDraft" @change="search">
            <option :value="false">全部账号</option>
            <option :value="true">等待授权</option>
          </select>
        </label>
        <button class="secondary-button" type="submit">搜索</button>
      </form>
      <StatePanel
        v-if="state === 'loading'"
        title="正在加载用户列表"
        :heading-level="3"
        loading
      />
      <StatePanel
        v-else-if="state === 'error'"
        title="用户列表加载失败"
        :heading-level="3"
        severity="error"
        :message="errorMessage"
        action-label="重试"
        @retry="load(lastRequest)"
      />
      <StatePanel
        v-else-if="users.length === 0"
        :title="applied.q || applied.pendingOnly ? '没有匹配的账号' : '暂无用户'"
        :heading-level="3"
        :message="applied.q || applied.pendingOnly ? '请调整搜索词或授权状态筛选。' : '可新增本地账号，或让员工使用域账号首次登录。'"
      />
      <div v-else class="table-wrap">
        <table class="responsive-table" role="table">
          <thead>
            <tr>
              <th>用户名</th>
              <th>来源</th>
              <th>显示名</th>
              <th>角色</th>
              <th>账号状态</th>
              <th>医院权限</th>
              <th>首次改密</th>
              <th>失败次数</th>
              <th>锁定截止</th>
              <th>操作</th>
            </tr>
          </thead>
          <tbody>
            <tr v-for="item in users" :key="item.id">
              <th scope="row">{{ item.username }}</th>
              <td data-label="来源">
                {{ item.auth_provider === 'LDAP' ? '域账号' : '本地账号' }}
              </td>
              <td data-label="显示名">{{ item.name }}</td>
              <td data-label="角色">{{ roleLabels[item.role] }}</td>
              <td data-label="账号状态">
                <span
                  :class="[
                    'status-pill',
                    statusTone(item.status),
                  ]"
                  >{{ statusLabels[item.status] }}</span
                >
              </td>
              <td data-label="医院权限">
                <template v-if="item.role === 'OPERATOR' && item.status === 'ACTIVE'">
                  <span v-if="item.access_pending" class="pending-label">等待授权</span>
                  <a
                    class="ghost-button compact-button"
                    :href="routePath({ name: 'admin-access', userId: item.id })"
                    :aria-label="`查看 ${item.username} 的医院权限`"
                    @click.left.exact.prevent="navigate({ name: 'admin-access', userId: item.id })"
                  >医院权限</a>
                </template>
                <span v-else>{{ item.status === 'DISABLED' ? '账号已停用' : '全局管理员' }}</span>
              </td>
              <td data-label="首次改密">{{ item.password_change_required ? '是' : '否' }}</td>
              <td data-label="失败次数" class="table-numeric">{{ item.failed_attempts }}</td>
              <td data-label="锁定截止" class="table-numeric">
                {{ isLocked(item) ? formatDate(item.locked_until) : '未锁定' }}
              </td>
              <td data-label="操作">
                <div class="table-actions">
                  <button
                    class="secondary-button compact-button"
                    type="button"
                    @click="openEdit(item)"
                  >
                    编辑
                  </button>
                  <button
                    v-if="item.auth_provider !== 'LDAP'"
                    class="secondary-button compact-button"
                    type="button"
                    @click="openReset(item)"
                  >
                    重置密码
                  </button>
                  <button
                    v-if="isLocked(item) && item.auth_provider !== 'LDAP'"
                    class="secondary-button compact-button"
                    type="button"
                    :disabled="unlockingUserId !== null"
                    @click="unlockUser(item)"
                  >
                    {{ unlockingUserId === item.id ? '解锁中…' : '解锁' }}
                  </button>
                </div>
              </td>
            </tr>
          </tbody>
        </table>
      </div>
      <AccessPagination
        v-if="state === 'ready'"
        :offset="applied.offset"
        :limit="pageSize"
        :total="total"
        label="用户列表分页"
        @update:offset="load({ ...applied, offset: $event })"
      />
    </section>

    <DirectoryEnrollment
      :key="user.id"
      :api="api"
      @created="reloadAfterSuccess('域账号已创建，可在账号列表办理医院权限。')"
    />

    <div v-if="dialogMode" class="modal-backdrop" role="presentation">
      <section
        ref="dialog"
        class="modal-card"
        role="dialog"
        aria-modal="true"
        aria-labelledby="user-dialog-title"
        @keydown="handleDialogKeydown"
      >
        <div class="panel-heading">
          <div>
            <h2 id="user-dialog-title">
              {{
                dialogMode === 'create'
                  ? '创建本地用户'
                  : dialogMode === 'edit'
                    ? '编辑用户'
                    : '重置用户密码'
              }}
            </h2>
            <p class="muted">
              {{
                dialogMode === 'reset'
                  ? '新密码提交后不会再次显示，旧会话会被服务端失效。'
                  : '服务端会再次校验管理员权限、角色和状态保护规则。'
              }}
            </p>
          </div>
          <button
            class="icon-button"
            type="button"
            :disabled="submitting"
            aria-label="关闭"
            @click="closeDialog"
          >
            ×
          </button>
        </div>

        <form
          v-if="dialogMode === 'create'"
          class="environment-form"
          novalidate
          @submit.prevent="createUser"
        >
          <div>
            <label>用户名<input
                v-model="createForm.username"
                data-user-field="username"
                autocomplete="off"
                maxlength="128"
                :aria-invalid="fieldIssue?.field === 'username' ? 'true' : undefined"
                :aria-describedby="descriptionIds('username')"
                required
                @input="clearFieldIssue('username')"
            /></label>
            <p v-if="fieldIssue?.field === 'username'" :id="fieldErrorId('username')" class="field-error" role="alert">{{ fieldIssue.message }}</p>
          </div>
          <div>
            <label>显示名<input
                v-model="createForm.name"
                data-user-field="name"
                autocomplete="off"
                maxlength="255"
                :aria-invalid="fieldIssue?.field === 'name' ? 'true' : undefined"
                :aria-describedby="descriptionIds('name')"
                required
                @input="clearFieldIssue('name')"
            /></label>
            <p v-if="fieldIssue?.field === 'name'" :id="fieldErrorId('name')" class="field-error" role="alert">{{ fieldIssue.message }}</p>
          </div>
          <div>
            <label>角色<select
                v-model="createForm.role"
                data-user-field="role"
                :aria-invalid="fieldIssue?.field === 'role' ? 'true' : undefined"
                :aria-describedby="descriptionIds('role')"
                @change="clearFieldIssue('role')"
              >
                <option value="OPERATOR">运维人员</option>
                <option value="ADMIN">管理员</option>
              </select></label>
            <p v-if="fieldIssue?.field === 'role'" :id="fieldErrorId('role')" class="field-error" role="alert">{{ fieldIssue.message }}</p>
          </div>
          <div>
            <label>临时密码<input
                v-model="createForm.password"
                data-user-field="password"
                type="password"
                autocomplete="new-password"
                :aria-invalid="fieldIssue?.field === 'password' ? 'true' : undefined"
                :aria-describedby="descriptionIds('password', 'create-password-policy')"
                required
                @input="clearFieldIssue('password')"
            /></label>
            <p v-if="fieldIssue?.field === 'password'" :id="fieldErrorId('password')" class="field-error" role="alert">{{ fieldIssue.message }}</p>
          </div>
          <p id="create-password-policy" class="password-policy">
            密码规则：至少 12
            位，且包含大写、小写、数字和特殊符号。创建后首次登录必须改密。
          </p>
          <p v-if="dialogError" class="form-error" role="alert">
            {{ dialogError }}
          </p>
          <div class="form-actions">
            <button
              class="secondary-button"
              type="button"
              :disabled="submitting"
              @click="closeDialog"
            >
              取消</button
            ><button
              class="primary-button"
              type="submit"
              :disabled="submitting"
            >
              {{ submitting ? '创建中…' : '创建用户' }}
            </button>
          </div>
        </form>

        <form
          v-else-if="dialogMode === 'edit'"
          class="environment-form"
          novalidate
          @submit.prevent="() => updateUser()"
        >
          <label class="full-width"
            >用户名<input :value="selectedUser?.username" readonly
          /></label>
          <div class="full-width">
            <label>显示名<input
                v-model="editForm.name"
                data-user-field="name"
                autocomplete="off"
                maxlength="255"
                :aria-invalid="fieldIssue?.field === 'name' ? 'true' : undefined"
                :aria-describedby="descriptionIds('name')"
                required
                @input="clearFieldIssue('name')"
            /></label>
            <p v-if="fieldIssue?.field === 'name'" :id="fieldErrorId('name')" class="field-error" role="alert">{{ fieldIssue.message }}</p>
          </div>
          <div>
            <label>角色<select
                v-model="editForm.role"
                data-user-field="role"
                :aria-invalid="fieldIssue?.field === 'role' ? 'true' : undefined"
                :aria-describedby="descriptionIds('role')"
                @change="clearFieldIssue('role')"
              >
                <option value="OPERATOR">运维人员</option>
                <option value="ADMIN">管理员</option>
              </select></label>
            <p v-if="fieldIssue?.field === 'role'" :id="fieldErrorId('role')" class="field-error" role="alert">{{ fieldIssue.message }}</p>
          </div>
          <div>
            <label>状态<select
                v-model="editForm.status"
                data-user-field="status"
                :aria-invalid="fieldIssue?.field === 'status' ? 'true' : undefined"
                :aria-describedby="descriptionIds('status')"
                @change="clearFieldIssue('status')"
              >
                <option value="ACTIVE">启用</option>
                <option value="DISABLED">停用</option>
              </select></label>
            <p v-if="fieldIssue?.field === 'status'" :id="fieldErrorId('status')" class="field-error" role="alert">{{ fieldIssue.message }}</p>
          </div>
          <p v-if="dialogError" class="form-error" role="alert">
            {{ dialogError }}
          </p>
          <div class="form-actions">
            <button
              class="secondary-button"
              type="button"
              :disabled="submitting"
              @click="closeDialog"
            >
              取消</button
            ><button
              class="primary-button"
              type="submit"
              :disabled="submitting"
            >
              {{ submitting ? '保存中…' : '保存修改' }}
            </button>
          </div>
        </form>

        <form
          v-else
          class="environment-form"
          novalidate
          @submit.prevent="() => resetUserPassword()"
        >
          <label class="full-width"
            >账号<input :value="selectedUser?.username" readonly
          /></label>
          <div class="full-width">
            <label>新临时密码<input
                v-model="resetForm.password"
                data-user-field="password"
                type="password"
                autocomplete="new-password"
                :aria-invalid="fieldIssue?.field === 'password' ? 'true' : undefined"
                :aria-describedby="descriptionIds('password', 'reset-password-policy')"
                required
                @input="clearFieldIssue('password')"
            /></label>
            <p v-if="fieldIssue?.field === 'password'" :id="fieldErrorId('password')" class="field-error" role="alert">{{ fieldIssue.message }}</p>
          </div>
          <p id="reset-password-policy" class="password-policy">
            密码规则：至少 12
            位，且包含大写、小写、数字和特殊符号。提交后旧会话失效。
          </p>
          <p v-if="dialogError" class="form-error" role="alert">
            {{ dialogError }}
          </p>
          <div class="form-actions">
            <button
              class="secondary-button"
              type="button"
              :disabled="submitting"
              @click="closeDialog"
            >
              取消</button
            ><button
              class="primary-button"
              type="submit"
              :disabled="submitting"
            >
              {{ submitting ? '重置中…' : '确认重置' }}
            </button>
          </div>
        </form>
      </section>
    </div>
    <div v-if="confirmationAction" class="modal-backdrop" role="presentation">
      <section
        ref="confirmationDialog"
        class="modal-card confirmation-dialog"
        role="alertdialog"
        aria-modal="true"
        aria-labelledby="user-confirm-title"
        @keydown="handleConfirmationKeydown"
      >
        <h2 id="user-confirm-title">请确认操作</h2>
        <p class="muted">{{ confirmationMessage }}</p>
        <div class="form-actions">
          <button
            class="secondary-button"
            type="button"
            :disabled="submitting"
            @click="cancelConfirmation"
          >
            取消
          </button>
          <button
            class="primary-button"
            type="button"
            :disabled="submitting"
            @click="confirmRequested"
          >
            确认
          </button>
        </div>
      </section>
    </div>
    </template>
  </section>
</template>

<style scoped>
.account-filters {
  display: flex;
  align-items: end;
  flex-wrap: wrap;
  gap: 12px;
  margin-block: 12px;
}
.account-filters input {
  width: min(20rem, 100%);
}
.pending-label {
  display: block;
  margin-bottom: 4px;
}
.enrollment-options summary {
  cursor: pointer;
}
</style>
