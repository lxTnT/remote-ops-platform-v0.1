<script setup lang="ts">
/* eslint-disable vue/html-indent, vue/html-closing-bracket-newline, vue/html-self-closing, vue/multiline-html-element-content-newline */
import { nextTick, onBeforeUnmount, reactive, ref, watch } from 'vue'

import {
  ApiError,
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
import { formatApiDateTime, parseApiDateTime } from '@/dateTime'

import StatePanel from './StatePanel.vue'
import DirectoryEnrollment from './DirectoryEnrollment.vue'

const props = defineProps<{
  api: PlatformApi
  user: CurrentUser
}>()

type ViewState = 'loading' | 'ready' | 'error' | 'forbidden'
type DialogMode = 'create' | 'edit' | 'reset' | null

const users = ref<LocalUser[]>([])
const state = ref<ViewState>('loading')
const errorMessage = ref('')
const noticeMessage = ref('')
const dialogMode = ref<DialogMode>(null)
const selectedUser = ref<LocalUser | null>(null)
const submitting = ref(false)
const dialogError = ref('')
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

function clearSecrets(): void {
  createForm.password = ''
  resetForm.password = ''
}

function clearDialog(): void {
  dialogMode.value = null
  selectedUser.value = null
  dialogError.value = ''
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
  returnFocus = document.activeElement as HTMLElement | null
  clearDialog()
  dialogMode.value = 'create'
}

function openEdit(user: LocalUser): void {
  returnFocus = document.activeElement as HTMLElement | null
  clearDialog()
  selectedUser.value = user
  editForm.name = user.name
  editForm.role = user.role
  editForm.status = user.status
  dialogMode.value = 'edit'
}

function openReset(user: LocalUser): void {
  if (user.auth_provider === 'LDAP') return
  returnFocus = document.activeElement as HTMLElement | null
  clearDialog()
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

async function load(): Promise<void> {
  if (props.user.role !== 'ADMIN') {
    state.value = 'forbidden'
    return
  }
  state.value = 'loading'
  errorMessage.value = ''
  try {
    users.value = await props.api.listLocalUsers()
    state.value = 'ready'
  } catch (error) {
    state.value = isPermissionError(error) ? 'forbidden' : 'error'
    errorMessage.value = errorText(error, '用户列表加载失败。')
  }
}

async function reloadAfterSuccess(message: string): Promise<void> {
  clearDialog()
  noticeMessage.value = message
  await load()
}

async function createUser(): Promise<void> {
  const username = createForm.username.trim()
  const name = createForm.name.trim()
  const usernameError = validateUsername(username)
  const passwordError = validatePassword(createForm.password)
  if (usernameError) {
    dialogError.value = usernameError
    clearSecrets()
    return
  }
  if (!name) {
    dialogError.value = '请填写显示名。'
    clearSecrets()
    return
  }
  if (passwordError) {
    dialogError.value = passwordError
    clearSecrets()
    return
  }
  submitting.value = true
  dialogError.value = ''
  try {
    const input: CreateLocalUserInput = {
      username,
      name,
      password: createForm.password,
      role: createForm.role,
    }
    await props.api.createLocalUser(input)
    await reloadAfterSuccess('用户已创建；首次登录必须修改临时密码。')
  } catch (error) {
    dialogError.value = errorText(error, '用户创建失败。')
  } finally {
    // Never leave a temporary password in reactive state after the request.
    clearSecrets()
    submitting.value = false
  }
}

async function updateUser(skipConfirmation = false): Promise<void> {
  const target = selectedUser.value
  if (!target) return
  const name = editForm.name.trim()
  if (!name) {
    dialogError.value = '请填写显示名。'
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
  try {
    const input: UpdateLocalUserInput = {
      name,
      role: editForm.role,
      status: editForm.status,
    }
    await props.api.updateLocalUser(target.id, input)
    await reloadAfterSuccess('用户信息已更新。')
  } catch (error) {
    dialogError.value = errorText(error, '用户信息更新失败。')
  } finally {
    submitting.value = false
  }
}

async function resetUserPassword(skipConfirmation = false): Promise<void> {
  const target = selectedUser.value
  if (!target || target.auth_provider === 'LDAP') return
  const passwordError = validatePassword(resetForm.password)
  if (passwordError) {
    dialogError.value = passwordError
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
  try {
    await props.api.resetLocalUserPassword(target.id, resetForm.password)
    await reloadAfterSuccess('密码已重置；旧会话已失效。')
  } catch (error) {
    dialogError.value = errorText(error, '密码重置失败。')
  } finally {
    clearSecrets()
    submitting.value = false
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
void load()
</script>

<template>
  <StatePanel
    v-if="user.role !== 'ADMIN' || state === 'forbidden'"
    title="无权查看用户管理"
    message="仅管理员可以查看和管理平台用户。"
    :action-label="state === 'forbidden' ? '重试' : undefined"
    @retry="load"
  />
  <section v-else-if="state === 'loading'" class="content-section">
    <StatePanel
      title="正在加载用户列表"
      message="请稍候，正在读取本地账号状态。"
    />
  </section>
  <section v-else-if="state === 'error'" class="content-section">
    <StatePanel
      title="用户列表加载失败"
      :message="errorMessage"
      action-label="重试"
      @retry="load"
    />
  </section>
  <section v-else class="content-section" aria-labelledby="users-title">
    <div class="section-heading">
      <div>
        <p class="eyebrow">管理员</p>
        <h1 id="users-title">平台用户管理</h1>
        <p class="muted">
          创建受控本地账号，管理角色、状态和临时密码。密码只在提交时使用，不会被页面保存。
        </p>
        <p class="muted">
          用户不可硬删除；请使用停用保留租约、事件和审计历史。
        </p>
      </div>
      <button class="primary-button" type="button" @click="openCreate">
        创建用户
      </button>
    </div>

    <DirectoryEnrollment
      :api="api"
      @created="reloadAfterSuccess('域用户已开通。')"
    />

    <p v-if="noticeMessage" class="notice" role="status">{{ noticeMessage }}</p>
    <p v-if="errorMessage" class="notice error-notice" role="alert">
      <span>{{ errorMessage }}</span>
      <button class="secondary-button" type="button" @click="load">重试</button>
    </p>

    <section class="panel" aria-labelledby="user-list-title">
      <div class="panel-heading">
        <h2 id="user-list-title">账号列表</h2>
        <span class="source-state">共 {{ users.length }} 个账号</span>
      </div>
      <StatePanel
        v-if="users.length === 0"
        title="暂无本地用户"
        message="请使用“创建用户”添加首批受控账号。"
      />
      <div v-else class="table-wrap">
        <table>
          <thead>
            <tr>
              <th>用户名</th>
              <th>来源</th>
              <th>显示名</th>
              <th>角色</th>
              <th>状态</th>
              <th>首次改密</th>
              <th>失败次数</th>
              <th>锁定截止</th>
              <th>操作</th>
            </tr>
          </thead>
          <tbody>
            <tr v-for="item in users" :key="item.id">
              <td>{{ item.username }}</td>
              <td>
                {{ item.auth_provider === 'LDAP' ? '域账号' : '本地账号' }}
              </td>
              <td>{{ item.name }}</td>
              <td>{{ roleLabels[item.role] }}</td>
              <td>
                <span
                  :class="[
                    'status-pill',
                    item.status === 'DISABLED' ? 'status-disabled' : '',
                  ]"
                  >{{ statusLabels[item.status] }}</span
                >
              </td>
              <td>{{ item.password_change_required ? '是' : '否' }}</td>
              <td>{{ item.failed_attempts }}</td>
              <td>
                {{ isLocked(item) ? formatDate(item.locked_until) : '未锁定' }}
              </td>
              <td>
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
    </section>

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
          @submit.prevent="createUser"
        >
          <label
            >用户名<input
              v-model="createForm.username"
              autocomplete="off"
              maxlength="128"
              required
          /></label>
          <label
            >显示名<input
              v-model="createForm.name"
              autocomplete="off"
              maxlength="255"
              required
          /></label>
          <label
            >角色<select v-model="createForm.role">
              <option value="OPERATOR">运维人员</option>
              <option value="ADMIN">管理员</option>
            </select></label
          >
          <label
            >临时密码<input
              v-model="createForm.password"
              type="password"
              autocomplete="new-password"
              required
          /></label>
          <p class="password-policy">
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
          @submit.prevent="() => updateUser()"
        >
          <label class="full-width"
            >用户名<input :value="selectedUser?.username" readonly
          /></label>
          <label class="full-width"
            >显示名<input
              v-model="editForm.name"
              autocomplete="off"
              maxlength="255"
              required
          /></label>
          <label
            >角色<select v-model="editForm.role">
              <option value="OPERATOR">运维人员</option>
              <option value="ADMIN">管理员</option>
            </select></label
          >
          <label
            >状态<select v-model="editForm.status">
              <option value="ACTIVE">启用</option>
              <option value="DISABLED">停用</option>
            </select></label
          >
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
          @submit.prevent="() => resetUserPassword()"
        >
          <label class="full-width"
            >账号<input :value="selectedUser?.username" readonly
          /></label>
          <label class="full-width"
            >新临时密码<input
              v-model="resetForm.password"
              type="password"
              autocomplete="new-password"
              required
          /></label>
          <p class="password-policy">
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
  </section>
</template>
