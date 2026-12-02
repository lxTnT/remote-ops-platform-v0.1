import {
  inject,
  onBeforeUnmount,
  ref,
  shallowRef,
  watchEffect,
  type InjectionKey,
} from 'vue'
import type {
  AccessManagementApi,
  AccessGroup,
  HospitalAccessGrant,
} from '@/api/admin'
import {
  ApiError,
  safeErrorMessage,
  type LocalUser,
  type PlatformApi,
} from '@/api/platform'

export type ManagementClient = AccessManagementApi &
  Pick<PlatformApi, 'listHospitals' | 'listAccessUsers'>
export const denyManagement: InjectionKey<() => void> =
  Symbol('deny-management')
export const pageSize = 20

export type AccessChoice = { id: string; label: string }
export function userLabel(
  user: Pick<LocalUser, 'name' | 'username' | 'auth_provider'>,
) {
  return `${user.name}（${user.username} · ${user.auth_provider === 'LDAP' ? '域账号' : '本地账号'}）`
}
export function groupLabel(group: AccessGroup) {
  return group.name + (group.enabled ? '' : '（已停用）')
}
export function grantLabel(grant: HospitalAccessGrant) {
  if (grant.group_id)
    return '用户组 · ' + (grant.principal_name ?? grant.group_id)
  const label = grant.principal_name ?? grant.user_id
  return (
    '个人 · ' +
    (grant.principal_username
      ? `${label}（${grant.principal_username}）`
      : label)
  )
}

export function useAccessRead<T>(
  read: (signal: AbortSignal) => Promise<T> | null,
  fallback: string,
) {
  const deny = inject(denyManagement)
  const data = shallowRef<T | null>(null)
  const error = ref('')
  const loading = ref(false)
  const revision = ref(0)
  watchEffect((cleanup) => {
    void revision.value
    const request = new AbortController()
    cleanup(() => request.abort())
    data.value = null
    error.value = ''
    const task = read(request.signal)
    loading.value = task !== null
    if (!task) return
    void task
      .then((result) => {
        if (!request.signal.aborted) data.value = result
      })
      .catch((cause) => {
        if (request.signal.aborted) return
        if (cause instanceof ApiError && cause.status === 403) deny?.()
        else error.value = safeErrorMessage(cause, fallback)
      })
      .finally(() => {
        if (!request.signal.aborted) loading.value = false
      })
  })
  return { data, error, loading, reload: () => revision.value++ }
}

export function useAccessWrite() {
  const owner = new AbortController()
  const deny = inject(denyManagement)
  const saving = ref(false)
  const notice = ref('')
  const error = ref('')
  const revision = ref(0)
  onBeforeUnmount(() => owner.abort())
  const conflict = ref(false)
  async function save(
    operation: (signal: AbortSignal) => Promise<void>,
    success: string,
    after?: () => void,
  ) {
    if (saving.value) return
    saving.value = true
    notice.value = ''
    error.value = ''
    conflict.value = false
    try {
      await operation(owner.signal)
      if (owner.signal.aborted) return
      notice.value = success
      revision.value++
      after?.()
    } catch (cause) {
      if (owner.signal.aborted) return
      if (cause instanceof ApiError && cause.status === 403) deny?.()
      else if (
        cause instanceof ApiError &&
        cause.code === 'HOSPITAL_ACCESS_GRANT_CONFLICT'
      ) {
        error.value = '该医院的授权记录已存在，请查看下方已有规则。'
        conflict.value = true
        revision.value++
      } else if (
        cause instanceof ApiError &&
        cause.code === 'HOSPITAL_ACCESS_BATCH_PREVIEW_STALE'
      ) {
        error.value = '预览后已有授权发生变化，本批尚未保存。请重新预览。'
      } else if (
        cause instanceof ApiError &&
        cause.code === 'ACCESS_GROUP_NAME_CONFLICT'
      ) {
        error.value = '用户组名称已存在。'
      } else error.value = safeErrorMessage(cause, '操作未完成，请重试。')
    } finally {
      if (!owner.signal.aborted) saving.value = false
    }
  }
  return { saving, notice, error, revision, conflict, save }
}
