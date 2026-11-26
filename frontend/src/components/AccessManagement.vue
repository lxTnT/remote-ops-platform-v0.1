<script setup lang="ts">
import {
  computed,
  onBeforeUnmount,
  reactive,
  ref,
  shallowRef,
  watch,
} from 'vue'

import type {
  AccessGroup,
  AccessGroupMember,
  AccessManagementApi,
  AccessPage,
  HospitalAccessGrant,
  HospitalAccessPreview,
  HospitalGrantInput,
} from '@/api/admin'
import {
  ApiError,
  type CurrentUser,
  type Hospital,
  type HospitalPage,
  type LocalUser,
  type PlatformApi,
  safeErrorMessage,
} from '@/api/platform'
import { formatApiDateTime } from '@/dateTime'

import AccessPagination from './AccessPagination.vue'
import StatePanel from './StatePanel.vue'

const props = defineProps<{
  api: AccessManagementApi &
    Pick<PlatformApi, 'listLocalUsers' | 'listHospitals'>
  user: CurrentUser
}>()

const sections = {
  groups: '用户组',
  grants: '医院授权',
  preview: '授权预览',
} as const
type Section = keyof typeof sections

const pageSize = 20
const section = ref<Section>('groups')
const allowed = computed(
  () =>
    props.user.role === 'ADMIN' &&
    props.user.status === 'ACTIVE' &&
    !props.user.password_change_required,
)
const session = shallowRef<AbortController | null>(null)
const accessDenied = ref(false)
const optionsLoading = ref(false)
const optionsError = ref('')
const saving = ref(false)
const writeError = ref('')
const notice = ref('')
const groups = ref<AccessGroup[]>([])
const scopeEnforced = ref<boolean | null>(null)
const users = ref<LocalUser[]>([])
const operators = computed(() =>
  users.value.filter((user) => user.role === 'OPERATOR'),
)
const activeOperators = computed(() =>
  operators.value.filter((user) => user.status === 'ACTIVE'),
)

const groupOffset = ref(0)
const shownGroups = computed(() =>
  groups.value.slice(groupOffset.value, groupOffset.value + pageSize),
)
const selectedGroupId = ref('')
const selectedGroup = computed(() =>
  groups.value.find((group) => group.id === selectedGroupId.value),
)
const editGroup = reactive({ id: '', name: '', description: '' })
const groupNameInput = ref<HTMLInputElement | null>(null)
const memberId = ref('')
const members = ref<AccessPage<AccessGroupMember> | null>(null)
const memberOffset = ref(0)

const grants = ref<AccessPage<HospitalAccessGrant> | null>(null)
const grantOffset = ref(0)
const grantFilter = ref('')
const principalType = ref<'group' | 'user'>('group')
const principalId = ref('')
const startsAt = ref('')
const expiresAt = ref('')
const selectedHospital = ref<Hospital | null>(null)
const hospitalInput = ref('')
const hospitalSearch = ref('')
const hospitalOffset = ref(0)
const hospitalRevision = ref(0)
const hospitals = ref<HospitalPage | null>(null)
const hospitalsLoading = ref(false)
const hospitalError = ref('')

const previewUserId = ref('')
const preview = ref<HospitalAccessPreview | null>(null)
const previewOffset = ref(0)
const panelLoading = ref(false)
const panelError = ref('')
const panelRevision = ref(0)

function labelUser(user: LocalUser): string {
  return `${user.name}（${user.username} · ${user.auth_provider === 'LDAP' ? '域账号' : '本地账号'}）`
}

function memberLabel(member: AccessGroupMember): string {
  const user = users.value.find((item) => item.id === member.id)
  return user ? labelUser(user) : `${member.name}（${member.id}）`
}

function hospitalCode(hospital: Hospital): string {
  return hospital.external_hospital_id || hospital.id
}

function selectedHospitalLabel(): string {
  const hospital = selectedHospital.value
  return hospital
    ? `${hospital.name}（${hospitalCode(hospital)}）`
    : '请选择医院'
}

function grantPrincipal(grant: HospitalAccessGrant): string {
  if (grant.group_id) {
    return (
      groups.value.find((group) => group.id === grant.group_id)?.name ??
      '用户组'
    )
  }
  const user = users.value.find((item) => item.id === grant.user_id)
  return user ? labelUser(user) : '个人'
}

function setSection(next: Section): void {
  if (saving.value) return
  section.value = next
  notice.value = ''
  writeError.value = ''
}

function resetGroupEditor(): void {
  Object.assign(editGroup, { id: '', name: '', description: '' })
}

function clearGroupDraft(): void {
  resetGroupEditor()
  groupNameInput.value?.focus()
}

function selectGroup(group: AccessGroup): void {
  selectedGroupId.value = group.id
  Object.assign(editGroup, {
    id: group.id,
    name: group.name,
    description: group.description ?? '',
  })
  memberOffset.value = 0
  memberId.value = ''
}

function clearSelections(): void {
  groups.value = []
  scopeEnforced.value = null
  users.value = []
  groupOffset.value = 0
  memberOffset.value = 0
  grantOffset.value = 0
  previewOffset.value = 0
  selectedGroupId.value = ''
  resetGroupEditor()
  memberId.value = ''
  grantFilter.value = ''
  principalType.value = 'group'
  principalId.value = ''
  startsAt.value = ''
  expiresAt.value = ''
  selectedHospital.value = null
  hospitalInput.value = ''
  hospitalSearch.value = ''
  hospitalOffset.value = 0
  previewUserId.value = ''
  optionsError.value = ''
  writeError.value = ''
  notice.value = ''
  optionsLoading.value = false
  saving.value = false
}

function errorText(error: unknown, fallback: string): string {
  if (error instanceof ApiError) {
    if (error.code === 'ACCESS_GROUP_NAME_CONFLICT') return '用户组名称已存在。'
    if (error.code === 'HOSPITAL_ACCESS_GRANT_CONFLICT')
      return '该对象已有这家医院的授权。'
    if (error.code === 'ACCESS_OPERATOR_REQUIRED')
      return '请选择有效的运维账号。'
  }
  return safeErrorMessage(error, fallback)
}

function denyAccess(error: unknown): boolean {
  if (!(error instanceof ApiError && error.status === 403)) return false
  accessDenied.value = true
  session.value?.abort()
  session.value = null
  clearSelections()
  return true
}

async function readGroups(signal: AbortSignal): Promise<{
  items: AccessGroup[]
  enforced: boolean
}> {
  const result: AccessGroup[] = []
  let enforced = false
  for (let offset = 0; offset <= 100_000;) {
    const page = await props.api.listAccessGroups(
      { offset, limit: 100 },
      signal,
    )
    result.push(...page.items)
    enforced = page.enforced === true
    const next = page.offset + page.limit
    if (
      signal.aborted ||
      page.items.length === 0 ||
      next >= page.total ||
      next <= offset
    )
      break
    offset = next
  }
  return { items: result, enforced }
}

async function loadOptions(owner: AbortController): Promise<void> {
  optionsLoading.value = true
  optionsError.value = ''
  try {
    const [groupList, userList] = await Promise.all([
      readGroups(owner.signal),
      props.api.listLocalUsers(owner.signal),
    ])
    if (owner !== session.value) return
    groups.value = groupList.items
    scopeEnforced.value = groupList.enforced
    users.value = userList
  } catch (error) {
    if (owner !== session.value || denyAccess(error)) return
    optionsError.value = errorText(error, '用户和用户组加载失败。')
  } finally {
    if (owner === session.value) optionsLoading.value = false
  }
}

function refresh(): void {
  if (saving.value || optionsLoading.value || !session.value) return
  void loadOptions(session.value)
  panelRevision.value++
  if (section.value === 'grants') hospitalRevision.value++
}

async function mutate(
  request: (signal: AbortSignal) => Promise<() => string>,
  fallback: string,
): Promise<void> {
  const owner = session.value
  if (!owner || saving.value || optionsLoading.value) return
  saving.value = true
  writeError.value = ''
  notice.value = ''
  try {
    const apply = await request(owner.signal)
    if (owner !== session.value) return
    notice.value = apply()
    panelRevision.value++
    await loadOptions(owner)
  } catch (error) {
    if (owner !== session.value || denyAccess(error)) return
    writeError.value = errorText(error, fallback)
  } finally {
    if (owner === session.value) saving.value = false
  }
}

async function saveGroup(): Promise<void> {
  const name = editGroup.name.trim()
  if (!name) {
    writeError.value = '请输入用户组名称。'
    return
  }
  const input = { name, description: editGroup.description.trim() || null }
  const id = editGroup.id
  await mutate(async (signal) => {
    const group = id
      ? await props.api.updateAccessGroup(id, input, signal)
      : await props.api.createAccessGroup(input, signal)
    return () => {
      selectGroup(group)
      return id ? '用户组已保存。' : '用户组已创建。'
    }
  }, '用户组保存失败。')
}

async function toggleGroup(group: AccessGroup): Promise<void> {
  const enabled = !group.enabled
  await mutate(async (signal) => {
    await props.api.updateAccessGroup(group.id, { enabled }, signal)
    return () => (enabled ? '用户组已启用。' : '用户组已停用。')
  }, '用户组状态更新失败。')
}

async function changeMember(userId: string, add: boolean): Promise<void> {
  const groupId = selectedGroupId.value
  if (!groupId || !userId) return
  await mutate(
    async (signal) => {
      const result = add
        ? await props.api.addAccessGroupMember(groupId, userId, signal)
        : await props.api.removeAccessGroupMember(groupId, userId, signal)
      return () => {
        memberId.value = ''
        if (!add) memberOffset.value = 0
        if (add) return result.changed ? '组成员已添加。' : '该用户已在组中。'
        return result.changed ? '组成员已移除。' : '该用户已移除。'
      }
    },
    add ? '组成员添加失败。' : '组成员移除失败。',
  )
}

function normalizedDate(value: string): string | null | undefined {
  if (!value) return null
  const parsed = new Date(value)
  return Number.isNaN(parsed.getTime()) ? undefined : parsed.toISOString()
}

async function saveGrant(): Promise<void> {
  if (!selectedHospital.value || !principalId.value) return
  const groupId = principalType.value === 'group' ? principalId.value : null
  const principal = groupId
    ? { group_id: groupId }
    : { user_id: principalId.value }
  const starts = normalizedDate(startsAt.value)
  const expires = normalizedDate(expiresAt.value)
  if (
    starts === undefined ||
    expires === undefined ||
    (starts && expires && starts >= expires)
  ) {
    writeError.value = '请检查有效期。到期时间应晚于生效时间。'
    return
  }
  const input: HospitalGrantInput = {
    ...principal,
    hospital_id: selectedHospital.value.id,
    starts_at: starts,
    expires_at: expires,
  }
  await mutate(async (signal) => {
    await props.api.createHospitalGrant(input, signal)
    return () => {
      grantOffset.value = 0
      grantFilter.value = ''
      selectedHospital.value = null
      startsAt.value = ''
      expiresAt.value = ''
      return '医院授权已保存。'
    }
  }, '医院授权保存失败。')
}

async function revokeGrant(grant: HospitalAccessGrant): Promise<void> {
  if (
    !window.confirm(
      `撤销「${grantPrincipal(grant)}」对「${grant.hospital_name}（${grant.hospital_id}）」的医院授权？`,
    )
  )
    return
  await mutate(async (signal) => {
    const result = await props.api.revokeHospitalGrant(grant.id, signal)
    return () => {
      grantOffset.value = 0
      return result.changed ? '医院授权已撤销。' : '该授权已撤销。'
    }
  }, '医院授权撤销失败。')
}

function searchHospitals(): void {
  hospitalSearch.value = hospitalInput.value.trim()
  hospitalOffset.value = 0
  hospitalRevision.value++
}

function panelSignal(
  owner: AbortController,
  onCleanup: (callback: () => void) => void,
): AbortSignal {
  const controller = new AbortController()
  const abort = () => controller.abort()
  owner.signal.addEventListener('abort', abort, { once: true })
  onCleanup(() => {
    owner.signal.removeEventListener('abort', abort)
    abort()
  })
  return controller.signal
}

watch(
  () => [props.api, props.user.id, allowed.value] as const,
  () => {
    session.value?.abort()
    session.value = null
    accessDenied.value = false
    section.value = 'groups'
    clearSelections()
    if (!allowed.value) return
    const owner = new AbortController()
    session.value = owner
    void loadOptions(owner)
  },
  { immediate: true, flush: 'sync' },
)

watch(
  () =>
    [
      session.value,
      section.value,
      selectedGroupId.value,
      memberOffset.value,
      grantFilter.value,
      grantOffset.value,
      previewUserId.value,
      previewOffset.value,
      panelRevision.value,
    ] as const,
  async (
    [
      owner,
      active,
      groupId,
      memberPage,
      filter,
      grantPage,
      userId,
      previewPage,
    ],
    _,
    onCleanup,
  ) => {
    members.value = null
    grants.value = null
    preview.value = null
    panelError.value = ''
    panelLoading.value = false
    if (
      !owner ||
      (active === 'groups' && !groupId) ||
      (active === 'preview' && !userId)
    )
      return
    const signal = panelSignal(owner, onCleanup)
    panelLoading.value = true
    try {
      if (active === 'groups') {
        const response = await props.api.listAccessGroupMembers(
          groupId,
          { offset: memberPage, limit: pageSize },
          signal,
        )
        if (owner === session.value && !signal.aborted) members.value = response
      } else if (active === 'grants') {
        const [type, id] = filter.split(':')
        const response = await props.api.listHospitalGrants(
          {
            offset: grantPage,
            limit: pageSize,
            ...(type === 'group' ? { group_id: id } : {}),
            ...(type === 'user' ? { user_id: id } : {}),
          },
          signal,
        )
        if (owner === session.value && !signal.aborted) grants.value = response
      } else {
        const response = await props.api.previewHospitalAccess(
          userId,
          { offset: previewPage, limit: pageSize },
          signal,
        )
        if (owner === session.value && !signal.aborted) preview.value = response
      }
    } catch (error) {
      if (owner !== session.value || signal.aborted || denyAccess(error)) return
      panelError.value = errorText(error, '授权配置加载失败。')
    } finally {
      if (owner === session.value && !signal.aborted) panelLoading.value = false
    }
  },
  { immediate: true },
)

watch(
  () =>
    [
      session.value,
      section.value,
      hospitalSearch.value,
      hospitalOffset.value,
      hospitalRevision.value,
    ] as const,
  async ([owner, active, q, offset], _, onCleanup) => {
    hospitals.value = null
    hospitalError.value = ''
    hospitalsLoading.value = false
    if (!owner || active !== 'grants') return
    const signal = panelSignal(owner, onCleanup)
    hospitalsLoading.value = true
    try {
      const response = await props.api.listHospitals(
        { q, offset, limit: pageSize },
        signal,
      )
      if (owner === session.value && !signal.aborted) hospitals.value = response
    } catch (error) {
      if (owner !== session.value || signal.aborted || denyAccess(error)) return
      hospitalError.value = errorText(error, '医院目录加载失败。')
    } finally {
      if (owner === session.value && !signal.aborted)
        hospitalsLoading.value = false
    }
  },
  { immediate: true },
)

onBeforeUnmount(() => session.value?.abort())
</script>

<template>
  <StatePanel
    v-if="!allowed || accessDenied"
    title="无权查看访问授权"
    message="请使用已启用的管理员账号。"
  />
  <section v-else class="content-section" aria-labelledby="access-title">
    <div class="section-heading">
      <h1 id="access-title">访问授权</h1>
      <button
        class="secondary-button"
        type="button"
        :disabled="saving || optionsLoading"
        @click="refresh"
      >
        刷新
      </button>
    </div>
    <p v-if="scopeEnforced !== null" class="notice">
      {{ scopeEnforced ? '医院访问授权已生效。' : '当前配置用于预览，尚未应用到实际访问。' }}
    </p>
    <div
      class="access-actions access-sections"
      role="group"
      aria-label="访问授权栏目"
    >
      <button
        v-for="(label, key) in sections"
        :key="key"
        :class="section === key ? 'primary-button' : 'secondary-button'"
        type="button"
        :aria-pressed="section === key"
        :disabled="saving"
        @click="setSection(key)"
      >
        {{ label }}
      </button>
    </div>
    <p v-if="notice" class="notice" role="status">{{ notice }}</p>
    <p
      v-if="writeError || optionsError"
      class="notice error-notice"
      role="alert"
    >
      {{ writeError || optionsError }}
    </p>
    <p v-if="optionsLoading" class="muted" role="status">
      正在读取用户和用户组…
    </p>

    <template v-if="section === 'groups'">
      <section class="panel" aria-labelledby="access-group-title">
        <div class="panel-heading">
          <h2 id="access-group-title">用户组</h2>
        </div>
        <form
          class="access-form access-group-form"
          data-testid="access-group-form"
          @submit.prevent="saveGroup"
        >
          <label class="control-field">
            <span>用户组名称</span>
            <input
              ref="groupNameInput"
              v-model="editGroup.name"
              maxlength="120"
              required
              :disabled="saving"
            >
          </label>
          <label class="control-field">
            <span>说明</span>
            <input
              v-model="editGroup.description"
              maxlength="500"
              :disabled="saving"
            >
          </label>
          <div class="filter-actions">
            <button
              v-if="editGroup.id || editGroup.name || editGroup.description"
              class="secondary-button"
              type="button"
              :disabled="saving"
              @click="clearGroupDraft"
            >
              {{ editGroup.id ? '取消编辑' : '清空输入' }}
            </button>
            <button
              class="primary-button"
              type="submit"
              :disabled="saving || optionsLoading"
            >
              {{ editGroup.id ? '保存修改' : '创建用户组' }}
            </button>
          </div>
        </form>
        <p v-if="shownGroups.length === 0 && !optionsLoading" class="muted">
          暂无用户组。
        </p>
        <div v-if="shownGroups.length" class="table-wrap">
          <table>
            <thead>
              <tr>
                <th scope="col">名称</th>
                <th scope="col">成员</th>
                <th scope="col">状态</th>
                <th scope="col">操作</th>
              </tr>
            </thead>
            <tbody>
              <tr v-for="group in shownGroups" :key="group.id">
                <td>
                  {{ group.name
                  }}<small
                    v-if="group.description"
                    class="access-description"
                  >{{ group.description }}</small>
                </td>
                <td>{{ group.member_count }}</td>
                <td>{{ group.enabled ? '启用' : '停用' }}</td>
                <td class="access-actions">
                  <button
                    class="secondary-button compact-button"
                    type="button"
                    :disabled="saving"
                    @click="selectGroup(group)"
                  >
                    管理
                  </button>
                  <button
                    class="secondary-button compact-button"
                    type="button"
                    :disabled="saving || optionsLoading"
                    @click="toggleGroup(group)"
                  >
                    {{ group.enabled ? '停用' : '启用' }}
                  </button>
                </td>
              </tr>
            </tbody>
          </table>
        </div>
        <AccessPagination
          v-model:offset="groupOffset"
          :limit="pageSize"
          :total="groups.length"
          :disabled="saving"
          label="用户组分页"
        />
      </section>

      <section
        v-if="selectedGroup"
        class="panel"
        aria-labelledby="access-member-title"
      >
        <h2 id="access-member-title">{{ selectedGroup.name }}的成员</h2>
        <form
          class="access-form"
          data-testid="access-member-form"
          @submit.prevent="changeMember(memberId, true)"
        >
          <label class="control-field">
            <span>运维账号</span>
            <select v-model="memberId" :disabled="saving" required>
              <option disabled value="">请选择运维账号</option>
              <option
                v-for="item in activeOperators"
                :key="item.id"
                :value="item.id"
              >
                {{ labelUser(item) }}
              </option>
            </select>
          </label>
          <button
            class="primary-button"
            type="submit"
            :disabled="!memberId || saving || optionsLoading"
          >
            添加成员
          </button>
        </form>
        <p v-if="members && !members.items.length" class="muted">
          该组暂无成员。
        </p>
        <ul v-if="members?.items.length" class="access-list">
          <li v-for="member in members.items" :key="member.id">
            <span>{{ memberLabel(member) }} ·
              {{ member.status === 'ACTIVE' ? '启用' : '停用' }}</span>
            <button
              class="secondary-button compact-button"
              type="button"
              :disabled="saving || optionsLoading"
              @click="changeMember(member.id, false)"
            >
              移除成员
            </button>
          </li>
        </ul>
        <AccessPagination
          v-if="members"
          v-model:offset="memberOffset"
          :limit="members.limit"
          :total="members.total"
          :disabled="saving"
          label="成员列表分页"
        />
      </section>
    </template>

    <template v-else-if="section === 'grants'">
      <section class="panel" aria-labelledby="hospital-grant-title">
        <h2 id="hospital-grant-title">新增医院授权</h2>
        <form class="access-form" @submit.prevent="searchHospitals">
          <label class="control-field">
            <span>搜索医院</span>
            <input
              v-model="hospitalInput"
              type="search"
              maxlength="128"
              :disabled="saving"
            >
          </label>
          <button class="secondary-button" type="submit" :disabled="saving">
            搜索
          </button>
        </form>
        <p v-if="hospitalsLoading" class="muted" role="status">正在查询医院…</p>
        <p v-if="hospitalError" class="notice error-notice" role="alert">
          {{ hospitalError }}
        </p>
        <p v-if="hospitals && !hospitals.items.length" class="muted">
          没有匹配的医院。
        </p>
        <ul
          v-if="hospitals?.items.length"
          class="access-list hospital-picker"
          aria-label="医院搜索结果"
        >
          <li v-for="hospital in hospitals.items" :key="hospital.id">
            <span>
              {{ hospital.name }}
              <small class="access-description">
                {{ hospitalCode(hospital)
                }}{{ hospital.enabled ? '' : ' · 医院已停用' }}
              </small>
            </span>
            <button
              class="secondary-button compact-button"
              type="button"
              :aria-pressed="selectedHospital?.id === hospital.id"
              :disabled="saving"
              @click="selectedHospital = hospital"
            >
              {{ selectedHospital?.id === hospital.id ? '已选择' : '选择' }}
            </button>
          </li>
        </ul>
        <AccessPagination
          v-if="hospitals"
          v-model:offset="hospitalOffset"
          :limit="hospitals.limit"
          :total="hospitals.total"
          :disabled="saving"
          label="医院搜索结果分页"
        />
        <p class="notice">
          已选医院<strong> {{ selectedHospitalLabel() }}</strong>
        </p>
        <form
          class="access-form"
          data-testid="hospital-grant-form"
          @submit.prevent="saveGrant"
        >
          <label class="control-field">
            <span>授权对象类型</span>
            <select
              v-model="principalType"
              :disabled="saving"
              @change="principalId = ''"
            >
              <option value="group">用户组</option>
              <option value="user">个人运维账号</option>
            </select>
          </label>
          <label class="control-field">
            <span>授权对象</span>
            <select v-model="principalId" :disabled="saving" required>
              <option disabled value="">请选择授权对象</option>
              <template v-if="principalType === 'group'">
                <option
                  v-for="group in groups"
                  :key="group.id"
                  :value="group.id"
                >
                  {{ group.name }}{{ group.enabled ? '' : '（已停用）' }}
                </option>
              </template>
              <template v-else>
                <option
                  v-for="item in activeOperators"
                  :key="item.id"
                  :value="item.id"
                >
                  {{ labelUser(item) }}
                </option>
              </template>
            </select>
          </label>
          <label class="control-field">
            <span>生效时间（本地时间）</span>
            <input
              v-model="startsAt"
              type="datetime-local"
              :disabled="saving"
            >
          </label>
          <label class="control-field">
            <span>到期时间（本地时间）</span>
            <input
              v-model="expiresAt"
              type="datetime-local"
              :disabled="saving"
            >
          </label>
          <button
            class="primary-button"
            type="submit"
            :disabled="
              !selectedHospital || !principalId || saving || optionsLoading
            "
          >
            保存授权
          </button>
        </form>
      </section>

      <section class="panel" aria-labelledby="grant-list-title">
        <div class="panel-heading">
          <h2 id="grant-list-title">已配置的授权</h2>
          <label class="control-field access-list-filter">
            <span>按对象筛选</span>
            <select
              v-model="grantFilter"
              :disabled="saving"
              @change="grantOffset = 0"
            >
              <option value="">全部</option>
              <optgroup label="用户组">
                <option
                  v-for="group in groups"
                  :key="group.id"
                  :value="`group:${group.id}`"
                >
                  {{ group.name }}
                </option>
              </optgroup>
              <optgroup label="个人运维账号">
                <option
                  v-for="item in operators"
                  :key="item.id"
                  :value="`user:${item.id}`"
                >
                  {{ labelUser(item) }}
                </option>
              </optgroup>
            </select>
          </label>
        </div>
        <p v-if="grants && !grants.items.length" class="muted">
          暂无授权配置。
        </p>
        <div v-if="grants?.items.length" class="table-wrap">
          <table>
            <thead>
              <tr>
                <th scope="col">医院</th>
                <th scope="col">授权对象</th>
                <th scope="col">生效时间</th>
                <th scope="col">到期时间</th>
                <th scope="col">操作</th>
              </tr>
            </thead>
            <tbody>
              <tr v-for="grant in grants.items" :key="grant.id">
                <td>
                  {{ grant.hospital_name }}
                  <small class="access-description">{{
                    grant.hospital_id
                  }}</small>
                </td>
                <td>
                  {{ grant.group_id ? '用户组 · ' : '个人 · '
                  }}{{ grantPrincipal(grant) }}
                </td>
                <td>
                  {{
                    grant.starts_at
                      ? formatApiDateTime(grant.starts_at)
                      : '立即'
                  }}
                </td>
                <td>
                  {{
                    grant.expires_at
                      ? formatApiDateTime(grant.expires_at)
                      : '长期'
                  }}
                </td>
                <td>
                  <button
                    class="secondary-button compact-button"
                    type="button"
                    :disabled="saving || optionsLoading"
                    @click="revokeGrant(grant)"
                  >
                    撤销
                  </button>
                </td>
              </tr>
            </tbody>
          </table>
        </div>
        <AccessPagination
          v-if="grants"
          v-model:offset="grantOffset"
          :limit="grants.limit"
          :total="grants.total"
          :disabled="saving"
          label="已配置授权分页"
        />
      </section>
    </template>

    <section v-else class="panel" aria-labelledby="access-preview-title">
      <h2 id="access-preview-title">按用户预览</h2>
      <div class="access-form access-preview-form">
        <label class="control-field">
          <span>用户</span>
          <select
            v-model="previewUserId"
            data-testid="preview-user"
            @change="previewOffset = 0"
          >
            <option value="">请选择用户</option>
            <option v-for="item in users" :key="item.id" :value="item.id">
              {{ labelUser(item) }}
            </option>
          </select>
        </label>
      </div>
      <p v-if="preview?.global_admin" class="muted">
        该账号拥有平台管理员权限。
      </p>
      <p v-else-if="preview && !preview.items.length" class="muted">
        按当前配置，该用户在当前时间没有可用的医院授权。
      </p>
      <div v-if="preview?.items.length" class="table-wrap">
        <table>
          <thead>
            <tr>
              <th scope="col">医院</th>
              <th scope="col">授权来源</th>
              <th scope="col">医院状态</th>
            </tr>
          </thead>
          <tbody>
            <tr v-for="item in preview.items" :key="item.hospital_id">
              <td>
                {{ item.hospital_name }}
                <small class="access-description">{{ item.hospital_id }}</small>
              </td>
              <td>
                {{
                  [
                    ...(item.direct ? ['个人授权'] : []),
                    ...item.groups.map((group) => group.name),
                  ].join('、')
                }}
              </td>
              <td>{{ item.hospital_enabled ? '启用' : '停用' }}</td>
            </tr>
          </tbody>
        </table>
      </div>
      <AccessPagination
        v-if="preview"
        v-model:offset="previewOffset"
        :limit="preview.limit"
        :total="preview.total"
        :disabled="saving"
        label="授权预览分页"
      />
    </section>

    <p v-if="panelLoading" class="muted" role="status">正在读取授权配置…</p>
    <div v-if="panelError" class="notice error-notice" role="alert">
      <span>{{ panelError }}</span>
      <button
        class="secondary-button compact-button"
        type="button"
        @click="panelRevision++"
      >
        重试
      </button>
    </div>
  </section>
</template>

<style scoped>
.access-actions {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 8px;
}

.access-sections {
  margin-bottom: 14px;
}

.access-form {
  display: flex;
  flex-wrap: wrap;
  align-items: end;
  gap: 12px;
  margin: 14px 0;
}

.access-form .control-field {
  flex: 1 1 180px;
}

.access-group-form {
  display: grid;
  grid-template-columns: repeat(2, minmax(0, 1fr));
}

.access-group-form .filter-actions {
  grid-column: 1 / -1;
  justify-content: flex-end;
}

.access-preview-form {
  max-width: 28rem;
}

.access-list-filter {
  flex: 0 1 16rem;
  max-width: 100%;
}

.access-description {
  display: block;
  overflow-wrap: anywhere;
}

.access-list {
  padding: 0;
  list-style: none;
  margin: 0 0 12px;
}

.access-list li {
  display: flex;
  justify-content: space-between;
  align-items: center;
  padding: 6px 2px;
  gap: 12px;
}

.hospital-picker {
  max-height: 260px;
  overflow-y: auto;
}

@media (max-width: 560px) {
  .access-group-form {
    grid-template-columns: minmax(0, 1fr);
  }
}
</style>
