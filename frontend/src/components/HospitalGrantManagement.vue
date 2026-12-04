<script setup lang="ts">
import { computed, nextTick, ref, shallowRef, watch } from 'vue'
import type {
  HospitalAccessGrant,
  HospitalGrantBatch,
  HospitalGrantBatchCommitInput,
  HospitalGrantBatchInput,
  HospitalGrantChangeInput,
  HospitalGrantWindow,
  HospitalScopeSubject,
} from '@/api/admin'
import { navigate } from '@/router'
import AccessDiagnostics from './AccessDiagnostics.vue'
import AccessGrantList from './AccessGrantList.vue'
import AccessPicker from './AccessPicker.vue'
import GrantChangeDialog from './GrantChangeDialog.vue'
import GrantScopeEditor from './GrantScopeEditor.vue'
import HospitalGrantBatchTable from './HospitalGrantBatchTable.vue'
import {
  type AccessChoice,
  type ManagementClient,
  grantLabel,
  groupLabel,
  userLabel,
  useAccessRead,
  useAccessWrite,
} from './accessQueries'

const props = defineProps<{
  api: ManagementClient
  userId?: string
  groupId?: string
}>()

const batchLimit = 100
const view = ref<'object' | 'hospital'>('object')
const kind = ref<'user' | 'group'>(props.userId ? 'user' : 'group')
const subject = ref<AccessChoice | null>(null)
const selectedHospitals = ref<AccessChoice[]>([])
const joinGroup = ref<AccessChoice | null>(null)
const ruleHospital = ref<AccessChoice | null>(null)
const starts = ref('')
const ends = ref('')
const intent = ref<'grant' | 'join'>('join')
const batchRequest = shallowRef<HospitalGrantBatchInput | null>(null)
const batchResult = shallowRef<HospitalGrantBatch | null>(null)
const formError = ref('')
const writeAction = ref<'batch' | 'join' | null>(null)
const ruleChange = shallowRef<{
  grant: HospitalAccessGrant
  action: HospitalGrantChangeInput['action']
  opener: HTMLElement | null
} | null>(null)
const changeNotice = ref('')
const changeFeedback = ref<HTMLElement | null>(null)
const scopeEditor = shallowRef<{
  subject?: HospitalScopeSubject
  label: string
  grant?: HospitalAccessGrant
  opener: HTMLElement | null
} | null>(null)
const scopeAvailable = computed(
  () =>
    !!props.api.previewHospitalGrantScope &&
    !!props.api.applyHospitalGrantScope,
)
const actualScope = ref<{
  userId: string
  revision: number
  visibleTotal: number
} | null>(null)
const { saving, error: writeError, notice, revision, save } = useAccessWrite()
const pinned = computed(() => !!(props.userId || props.groupId))
const batchAvailable = computed(
  () => !!props.api.previewHospitalGrants && !!props.api.createHospitalGrants,
)
const ruleChangesAvailable = computed(
  () =>
    !!props.api.previewHospitalGrantChange && !!props.api.changeHospitalGrant,
)

const policy = useAccessRead(
  (signal) =>
    props.api
      .listAccessGroups({ limit: 1 }, signal)
      .then((result) => result.enforced),
  '访问策略状态读取失败。',
)
const target = useAccessRead<(AccessChoice & { writable: boolean }) | null>(
  async (signal) => {
    if (props.userId) {
      if (!props.api.listAccessUsers) throw new Error('Missing user search')
      const result = await props.api.listAccessUsers(
        { userId: props.userId, limit: 1 },
        signal,
      )
      const user = result.items.find((u) => u.id === props.userId)
      if (!user) throw new Error('Unknown user')
      return {
        id: user.id,
        label: userLabel(user),
        writable: user.status === 'ACTIVE' && user.role === 'OPERATOR',
      }
    }
    if (props.groupId) {
      const result = await props.api.listAccessGroups(
        { group_id: props.groupId, limit: 1 },
        signal,
      )
      const group = result.items.find((g) => g.id === props.groupId)
      if (!group) throw new Error('Unknown group')
      return { id: group.id, label: groupLabel(group), writable: true }
    }
    return null
  },
  '指定对象无法读取。请返回列表重新选择。',
)
const principal = computed(() =>
  pinned.value ? target.data.value : subject.value,
)
const canWrite = computed(
  () => !pinned.value || target.data.value?.writable === true,
)
const selectedUserId = computed(() =>
  kind.value === 'user' ? principal.value?.id : undefined,
)
const selectedGroupId = computed(() =>
  kind.value === 'group' ? principal.value?.id : undefined,
)
const visibleTotal = computed(() => {
  const scope = actualScope.value
  return scope?.userId === selectedUserId.value &&
    scope?.revision === revision.value
    ? scope.visibleTotal
    : undefined
})

const preview = useAccessRead((signal) => {
  const request = batchRequest.value
  return request && props.api.previewHospitalGrants
    ? props.api
        .previewHospitalGrants(request, signal)
        .then((result) => ({ request, result }))
    : null
}, '授权预览失败，请重试。')
const previewResult = computed(() =>
  preview.data.value?.request === batchRequest.value
    ? preview.data.value?.result
    : undefined,
)
const batchCommit = computed<HospitalGrantBatchCommitInput | null>(() => {
  const request = batchRequest.value
  const items = previewResult.value?.items
  if (
    !request ||
    !items ||
    items.length !== request.hospital_ids.length ||
    !items.every(
      (item, index) => item.hospital_id === request.hospital_ids[index],
    )
  )
    return null
  const expected = new Map<string, string>()
  const windows = new Map<string, HospitalGrantWindow>()
  for (const item of items) {
    if (item.disposition === 'CREATE') continue
    if (item.disposition !== 'EXISTS' || !item.grant_id) return null
    expected.set(item.hospital_id, item.grant_id)
    windows.set(item.hospital_id, {
      starts_at: item.starts_at,
      expires_at: item.expires_at,
    })
  }
  return {
    ...request,
    expected_existing_grants: Object.fromEntries(expected),
    expected_existing_windows: Object.fromEntries(windows),
  }
})
const mayConfirmBatch = computed(
  () =>
    !saving.value &&
    canWrite.value &&
    !!batchCommit.value &&
    previewResult.value?.items.some((item) => item.disposition === 'CREATE'),
)

const joinRequest = computed(() => {
  const user = selectedUserId.value
  const group = joinGroup.value?.id
  return view.value === 'object' &&
    intent.value === 'join' &&
    !saving.value &&
    user &&
    group &&
    canWrite.value
    ? { user, group, revision: revision.value }
    : null
})
const joinPreview = useAccessRead((signal) => {
  const request = joinRequest.value
  return request && props.api.previewAccessGroupJoin
    ? props.api
        .previewAccessGroupJoin(request.group, request.user, signal)
        .then((result) => ({ request, result }))
    : null
}, '组权限预览失败，请重试。')
const joinImpact = computed(() =>
  joinPreview.data.value?.request === joinRequest.value
    ? joinPreview.data.value?.result
    : undefined,
)

const createdCount = computed(
  () =>
    batchResult.value?.items.filter((item) => item.disposition === 'CREATED')
      .length ?? 0,
)
const existingCount = computed(
  () =>
    batchResult.value?.items.filter((item) => item.disposition === 'EXISTS')
      .length ?? 0,
)
const notReadyCount = computed(
  () =>
    batchResult.value?.items.filter((item) => !item.hospital_ready).length ?? 0,
)

function resetFeedback() {
  writeAction.value = null
  batchResult.value = null
  notice.value = ''
  writeError.value = ''
  formError.value = ''
  changeNotice.value = ''
}

function switchView(next: typeof view.value) {
  if (saving.value || next === view.value) return
  view.value = next
  ruleHospital.value = null
  batchRequest.value = null
  actualScope.value = null
  resetFeedback()
}

function switchIntent(next: typeof intent.value) {
  if (saving.value || next === intent.value) return
  intent.value = next
  batchRequest.value = null
  resetFeedback()
}

watch(
  kind,
  () => {
    subject.value = null
  },
  { flush: 'sync' },
)
watch(
  () => props.userId || props.groupId || subject.value?.id,
  () => {
    intent.value = 'join'
    joinGroup.value = null
    selectedHospitals.value = []
    starts.value = ''
    ends.value = ''
    batchRequest.value = null
    actualScope.value = null
    resetFeedback()
  },
  { flush: 'sync' },
)
watch(
  [selectedHospitals, starts, ends],
  () => {
    batchRequest.value = null
    formError.value = ''
    if (
      writeAction.value === 'batch' ||
      intent.value === 'grant' ||
      kind.value === 'group'
    )
      resetFeedback()
  },
  { flush: 'sync' },
)
watch(joinGroup, resetFeedback, { flush: 'sync' })

function iso(value: string) {
  if (!value) return null
  const date = new Date(value)
  return Number.isNaN(date.getTime()) ? undefined : date.toISOString()
}

function refresh() {
  batchRequest.value = null
  actualScope.value = null
  resetFeedback()
  revision.value++
  target.reload()
  policy.reload()
}

function previewGrant() {
  if (
    saving.value ||
    !canWrite.value ||
    !principal.value ||
    !batchAvailable.value ||
    selectedHospitals.value.length < 1 ||
    selectedHospitals.value.length > batchLimit
  )
    return
  batchRequest.value = null
  resetFeedback()
  const start = iso(starts.value)
  const end = iso(ends.value)
  if (
    start === undefined ||
    end === undefined ||
    (start && end && end <= start)
  ) {
    formError.value = '请输入有效时间，到期时间须晚于生效时间。'
    return
  }
  batchRequest.value = {
    ...(kind.value === 'user'
      ? { user_id: principal.value.id }
      : { group_id: principal.value.id }),
    hospital_ids: selectedHospitals.value.map(({ id }) => id),
    starts_at: start,
    expires_at: end,
  }
}

async function createGrant() {
  const request = batchCommit.value
  const create = props.api.createHospitalGrants
  if (!mayConfirmBatch.value || !request || !create) return
  batchRequest.value = null
  writeAction.value = 'batch'
  let result: HospitalGrantBatch | undefined
  await save(
    async (signal) => {
      result = await create(request, signal)
    },
    '批量授权处理完成。',
    () => {
      batchResult.value = result ?? null
    },
  )
  if (writeError.value) revision.value++
}

async function addToGroup() {
  const request = joinRequest.value
  if (
    saving.value ||
    !request ||
    !joinImpact.value ||
    joinImpact.value.already_member
  )
    return
  writeAction.value = 'join'
  await save(async (signal) => {
    await props.api.addAccessGroupMember(request.group, request.user, signal)
  }, '已确认组成员。')
  if (writeError.value) revision.value++
}

function startRuleChange(
  grant: HospitalAccessGrant,
  action: HospitalGrantChangeInput['action'],
  event: MouseEvent,
) {
  if (saving.value || ruleChange.value || !ruleChangesAvailable.value) return
  changeNotice.value = ''
  const opener = event.currentTarget
  ruleChange.value = {
    grant,
    action,
    opener: opener instanceof HTMLElement ? opener : null,
  }
}

function closeRuleChange() {
  const opener = ruleChange.value?.opener
  ruleChange.value = null
  void nextTick(() => opener?.isConnected && opener.focus())
}

function readBackRuleChange(changed: boolean) {
  const action = ruleChange.value?.action
  ruleChange.value = null
  batchRequest.value = null
  resetFeedback()
  revision.value++
  changeNotice.value = changed
    ? action === 'REVOKE'
      ? '已撤销该授权来源。'
      : '授权有效期已修改。'
    : '授权规则未变更。'
  void nextTick(() => changeFeedback.value?.focus())
}

function editScope(event: MouseEvent) {
  if (
    !canWrite.value ||
    !principal.value ||
    !scopeAvailable.value ||
    saving.value
  )
    return
  const id = principal.value.id
  scopeEditor.value = {
    subject: kind.value === 'user' ? { user_id: id } : { group_id: id },
    label: principal.value.label,
    opener:
      event.currentTarget instanceof HTMLElement ? event.currentTarget : null,
  }
}

function transfer(grant: HospitalAccessGrant, event: MouseEvent) {
  if (!scopeAvailable.value || saving.value) return
  scopeEditor.value = {
    grant,
    label: grantLabel(grant),
    opener:
      event.currentTarget instanceof HTMLElement ? event.currentTarget : null,
  }
}

function closeScope() {
  const opener = scopeEditor.value?.opener
  scopeEditor.value = null
  void nextTick(() => opener?.isConnected && opener.focus())
}

function readBackScope(changed: boolean) {
  scopeEditor.value = null
  batchRequest.value = null
  resetFeedback()
  revision.value++
  changeNotice.value = changed ? '授权范围已保存。' : '授权范围未变更。'
  void nextTick(() => changeFeedback.value?.focus())
}
</script>

<template>
  <section
    class="content-section grant-management"
    aria-labelledby="grants-title"
  >
    <div class="section-heading">
      <h1 id="grants-title">授权管理</h1>
      <button
        type="button"
        class="secondary-button"
        :disabled="saving"
        @click="refresh"
      >
        刷新
      </button>
    </div>
    <div class="filter-actions" role="group" aria-label="授权管理视角">
      <button
        type="button"
        class="secondary-button"
        :aria-pressed="view === 'object'"
        :disabled="saving"
        @click="switchView('object')"
      >
        按对象办理
      </button>
      <button
        type="button"
        class="secondary-button"
        :aria-pressed="view === 'hospital'"
        :disabled="saving"
        @click="switchView('hospital')"
      >
        按医院查授权规则
      </button>
    </div>
    <p v-if="policy.data.value === false" class="notice">
      医院访问控制尚未启用，规则用于预览。
    </p>
    <p v-if="policy.error.value" class="form-error" role="alert">
      {{ policy.error.value }}
      <button
        type="button"
        class="secondary-button"
        :disabled="saving"
        @click="policy.reload"
      >
        重试
      </button>
    </p>
    <p
      v-if="changeNotice"
      ref="changeFeedback"
      role="status"
      class="notice"
      tabindex="-1"
    >
      {{ changeNotice }}
    </p>

    <template v-if="view === 'object'">
      <section class="panel" aria-label="授权对象">
        <h2>授权对象</h2>
        <template v-if="pinned">
          <p v-if="target.error.value" role="alert" class="form-error">
            {{ target.error.value }}
            <button
              class="secondary-button"
              type="button"
              :disabled="saving"
              @click="target.reload"
            >
              重试
            </button>
          </p>
          <p v-else-if="principal">
            <strong>{{ selectedUserId ? '个人运维账号' : '用户组' }} ·
              {{ principal.label }}</strong>
          </p>
          <p v-else role="status">正在读取授权对象…</p>
          <button
            v-if="selectedGroupId"
            type="button"
            class="secondary-button compact-button"
            :disabled="saving"
            @click="
              navigate({ name: 'admin-groups', groupId: selectedGroupId })
            "
          >
            查看组成员
          </button>
        </template>
        <template v-else>
          <label class="control-field access-narrow">
            <span>授权对象类型</span>
            <select v-model="kind" :disabled="saving">
              <option value="group">用户组</option>
              <option value="user">个人运维账号</option>
            </select>
          </label>
          <AccessPicker
            :key="kind"
            v-model="subject"
            :api="api"
            :kind="kind"
            :label="kind === 'group' ? '用户组' : '运维账号'"
            :disabled="saving"
            mode="results"
            data-testid="grant-subject-picker"
          />
        </template>
        <p v-if="visibleTotal !== undefined" class="muted">
          当前可见 {{ visibleTotal }} 家医院
        </p>
      </section>

      <section
        v-if="principal && canWrite"
        class="panel"
        aria-label="办理医院权限"
      >
        <h2>为{{ principal.label }}办理权限</h2>
        <button
          v-if="scopeAvailable"
          type="button"
          class="secondary-button"
          data-testid="grant-scope-open"
          :disabled="saving"
          @click="editScope"
        >
          编辑医院范围
        </button>
        <div
          v-if="selectedUserId"
          class="filter-actions"
          role="group"
          aria-label="办理方式"
        >
          <button
            type="button"
            class="secondary-button"
            :aria-pressed="intent === 'join'"
            :disabled="saving"
            @click="switchIntent('join')"
          >
            加入已有用户组
          </button>
          <button
            type="button"
            class="secondary-button"
            :aria-pressed="intent === 'grant'"
            :disabled="saving"
            @click="switchIntent('grant')"
          >
            单独授权医院
          </button>
        </div>

        <template v-if="intent === 'join' && selectedUserId">
          <template v-if="api.previewAccessGroupJoin">
            <AccessPicker
              v-model="joinGroup"
              :api="api"
              kind="group"
              label="加入的用户组"
              mode="results"
              :disabled="saving"
              data-testid="join-group-picker"
            />
            <div v-if="joinGroup" data-testid="join-group-preview">
              <p v-if="joinPreview.loading.value" class="muted" role="status">
                正在核对入组影响…
              </p>
              <p
                v-else-if="joinPreview.error.value"
                class="form-error"
                role="alert"
              >
                {{ joinPreview.error.value }}
                <button
                  type="button"
                  class="secondary-button compact-button"
                  :disabled="saving"
                  @click="joinPreview.reload"
                >
                  重试
                </button>
              </p>
              <template v-else-if="joinImpact">
                <p class="muted">
                  该组已配置 {{ joinImpact.configured_hospital_total }} 家医院。
                  加入后预计新增可见 {{ joinImpact.added_visible_total }} 家，
                  预计共可见 {{ joinImpact.projected_visible_total }} 家。
                </p>
                <p v-if="!joinImpact.group_enabled" class="notice">
                  用户组已停用，当前不会增加医院访问范围。
                </p>
                <p v-if="joinImpact.already_member" class="muted">
                  该用户已是此组成员。
                </p>
              </template>
            </div>
            <button
              type="button"
              class="primary-button"
              :disabled="saving || !joinImpact || joinImpact.already_member"
              @click="addToGroup"
            >
              确认加入
            </button>
            <p
              v-if="writeError && writeAction === 'join'"
              class="form-error"
              role="alert"
            >
              {{ writeError }} 请先核对最新的入组状态。
            </p>
            <div
              v-if="notice && writeAction === 'join'"
              class="grant-receipt notice"
              role="status"
            >
              <strong>{{ notice }}</strong>
              <span v-if="visibleTotal !== undefined">保存后当前可见 {{ visibleTotal }} 家医院。</span>
              <a href="#grant-actual-scope">查看实际医院范围</a>
            </div>
          </template>
          <p v-else class="muted">入组预览当前不可用。</p>
        </template>

        <template v-else-if="batchAvailable">
          <AccessPicker
            v-model:choices="selectedHospitals"
            :api="api"
            kind="hospital"
            label="授权医院"
            mode="multiple"
            :max-selections="batchLimit"
            :disabled="saving"
            data-testid="grant-hospital-picker"
          />
          <form
            data-testid="hospital-grant-form"
            class="grant-form"
            @submit.prevent="previewGrant"
          >
            <label class="control-field">
              <span>生效时间（本地时间）</span>
              <input
                v-model="starts"
                type="datetime-local"
                :disabled="saving"
              >
              <small v-if="!starts">立即生效</small>
            </label>
            <label class="control-field">
              <span>到期时间（本地时间）</span>
              <input v-model="ends" type="datetime-local" :disabled="saving">
              <small v-if="!ends">长期有效</small>
            </label>
            <button
              type="submit"
              class="primary-button"
              :disabled="saving || !selectedHospitals.length"
            >
              预览授权
            </button>
          </form>
          <p
            v-if="writeError && writeAction === 'batch'"
            class="form-error"
            role="alert"
          >
            {{ writeError }} 可重新预览核对已存在的规则。
          </p>
          <p v-if="formError" class="form-error" role="alert">
            {{ formError }}
          </p>
          <p
            v-if="batchRequest && preview.loading.value"
            class="muted"
            role="status"
          >
            正在核对所选医院…
          </p>
          <p
            v-if="batchRequest && preview.error.value"
            class="form-error"
            role="alert"
          >
            {{ preview.error.value }}
          </p>
          <section
            v-if="previewResult"
            class="grant-receipt"
            data-testid="batch-grant-preview"
            aria-label="批量授权预览"
          >
            <h3>批量授权预览</h3>
            <p class="muted">
              授权对象：{{ principal.label }} ·
              {{ previewResult.items.length }} 家医院
            </p>
            <HospitalGrantBatchTable :items="previewResult.items" />
            <p v-if="!batchCommit" class="form-error" role="alert">
              预览结果与所选医院不一致，请重新预览。
            </p>
            <p v-else-if="!mayConfirmBatch" class="muted">
              所选医院均已有授权记录。
            </p>
            <button
              type="button"
              class="primary-button"
              :disabled="!mayConfirmBatch"
              @click="createGrant"
            >
              确认批量授权
            </button>
          </section>
          <section
            v-if="batchResult"
            class="grant-receipt"
            data-testid="batch-grant-result"
            aria-label="批量授权结果"
          >
            <h3>批量授权结果</h3>
            <p class="notice" role="status">
              已新增 {{ createdCount }} 家，已有授权 {{ existingCount }} 家<span
                v-if="notReadyCount"
              >，{{ notReadyCount }} 家尚未就绪</span>。
              <span v-if="visibleTotal !== undefined">保存后当前可见 {{ visibleTotal }} 家医院。</span>
              <a v-if="selectedUserId" href="#grant-actual-scope">查看实际医院范围</a>
            </p>
            <HospitalGrantBatchTable :items="batchResult.items" />
          </section>
        </template>
        <p v-else class="muted">批量授权当前不可用。</p>
      </section>

      <div
        v-if="selectedUserId"
        id="grant-actual-scope"
        class="grant-actual-scope"
      >
        <AccessDiagnostics
          :api="api"
          :user-id="selectedUserId"
          :revision="revision"
          @snapshot="actualScope = $event"
        />
      </div>
      <AccessGrantList
        v-if="!pinned || principal"
        :api="api"
        :user-id="selectedUserId"
        :group-id="selectedGroupId"
        :revision="revision"
        :title="
          principal ? principal.label + '的直接授权规则' : '已配置的授权规则'
        "
        :editable="ruleChangesAvailable"
        :transferable="scopeAvailable"
        :disabled="saving"
        @transfer="transfer"
        @change="startRuleChange"
      />
    </template>

    <template v-else>
      <section class="panel" aria-label="按医院查授权规则">
        <h2>按医院查授权规则</h2>
        <p class="muted">查看授予该医院的个人和用户组规则。</p>
        <AccessPicker
          v-model="ruleHospital"
          :api="api"
          kind="hospital"
          label="查询医院"
          mode="results"
          :disabled="saving"
          data-testid="hospital-rules-picker"
        />
      </section>
      <AccessGrantList
        v-if="ruleHospital"
        :api="api"
        :hospital-id="ruleHospital.id"
        :revision="revision"
        :title="ruleHospital.label + '的授权规则'"
        empty-text="该医院暂无授权规则。"
        :editable="ruleChangesAvailable"
        :transferable="scopeAvailable"
        :disabled="saving"
        @transfer="transfer"
        @change="startRuleChange"
      />
    </template>
    <GrantScopeEditor
      v-if="scopeEditor"
      :api="api"
      :subject="scopeEditor.subject"
      :subject-label="scopeEditor.label"
      :grant="scopeEditor.grant"
      @close="closeScope"
      @saved="readBackScope"
    />
    <GrantChangeDialog
      v-if="ruleChange"
      :api="api"
      :grant="ruleChange.grant"
      :action="ruleChange.action"
      @close="closeRuleChange"
      @saved="readBackRuleChange"
    />
  </section>
</template>

<style scoped>
.grant-management {
  display: grid;
  grid-template-columns: minmax(0, 1fr);
  gap: 12px;
}
.grant-management > *,
.grant-actual-scope,
.grant-receipt {
  min-width: 0;
}
.access-narrow {
  max-width: 36rem;
  margin: 12px 0;
}
.filter-actions,
.grant-form {
  display: flex;
  flex-wrap: wrap;
  align-items: start;
  justify-content: flex-start;
  gap: 12px;
  margin: 12px 0;
}
.filter-actions button[aria-pressed='true'] {
  background: var(--fe-brand-soft);
  border-color: var(--fe-brand);
  color: var(--fe-brand-strong);
}
.grant-form button {
  align-self: center;
}
.grant-receipt {
  margin-top: 14px;
}
.grant-receipt > button {
  margin-top: 10px;
}
.grant-actual-scope {
  scroll-margin-top: 5rem;
}
</style>
