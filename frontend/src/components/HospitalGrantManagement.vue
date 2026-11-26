<script setup lang="ts">
import { computed, ref, watch } from 'vue'
import type { HospitalAccessGrant, HospitalGrantInput } from '@/api/admin'
import { navigate } from '@/router'
import AccessDiagnostics from './AccessDiagnostics.vue'
import AccessGrantList from './AccessGrantList.vue'
import AccessPicker from './AccessPicker.vue'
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
const kind = ref<'user' | 'group'>(props.userId ? 'user' : 'group')
const subject = ref<AccessChoice | null>(null)
const hospital = ref<AccessChoice | null>(null)
const joinGroup = ref<AccessChoice | null>(null)
const ruleHospital = ref<AccessChoice | null>(null)
const starts = ref('')
const ends = ref('')
const intent = ref<'grant' | 'join'>('grant')
const inspectByHospital = ref(false)
const {
  saving,
  error: writeError,
  notice,
  revision,
  conflict,
  save,
} = useAccessWrite()
const pinned = computed(() => !!(props.userId || props.groupId))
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
watch(
  kind,
  () => {
    subject.value = null
    intent.value = 'grant'
  },
  { flush: 'sync' },
)
watch(
  () => props.userId || props.groupId || subject.value?.id,
  () => {
    joinGroup.value = null
    hospital.value = null
    starts.value = ''
    ends.value = ''
    writeError.value = ''
    notice.value = ''
  },
  { flush: 'sync' },
)
function iso(value: string) {
  if (!value) return null
  const date = new Date(value)
  return Number.isNaN(date.getTime()) ? undefined : date.toISOString()
}
function refresh() {
  revision.value++
  target.reload()
  policy.reload()
}
async function createGrant() {
  if (!principal.value || !hospital.value || !canWrite.value) return
  const start = iso(starts.value)
  const end = iso(ends.value)
  if (
    start === undefined ||
    end === undefined ||
    (start && end && end <= start)
  ) {
    writeError.value = '到期时间须晚于生效时间。'
    return
  }
  const input: HospitalGrantInput = {
    ...(kind.value === 'user'
      ? { user_id: principal.value.id }
      : { group_id: principal.value.id }),
    hospital_id: hospital.value.id,
    starts_at: start,
    expires_at: end,
  }
  await save(async (signal) => {
    await props.api.createHospitalGrant(input, signal)
  }, '医院授权已保存。')
  if (conflict.value && hospital.value) {
    ruleHospital.value = hospital.value
    inspectByHospital.value = true
  }
}
async function addToGroup() {
  const user = selectedUserId.value
  const group = joinGroup.value?.id
  if (!user || !group || !canWrite.value) return
  await save(async (signal) => {
    await props.api.addAccessGroupMember(group, user, signal)
  }, '已确认组成员。')
}
async function revoke(grant: HospitalAccessGrant) {
  if (
    !window.confirm(
      `撤销「${grantLabel(grant)}」对「${grant.hospital_name}」的这条授权？其他有效来源仍可提供访问。`,
    )
  )
    return
  await save(async (signal) => {
    await props.api.revokeHospitalGrant(grant.id, signal)
  }, '已撤销该授权来源。')
}
</script>
<template>
  <section class="content-section" aria-labelledby="grants-title">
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
    <p v-if="policy.data.value === false" class="notice">
      医院访问控制尚未启用，规则用于预览。
    </p>
    <p v-if="policy.error.value" class="form-error" role="alert">
      {{ policy.error.value }}
      <button type="button" class="secondary-button" @click="policy.reload">
        重试
      </button>
    </p>
    <p v-if="notice" role="status" class="notice">{{ notice }}</p>
    <p v-if="writeError" role="alert" class="form-error">{{ writeError }}</p>
    <section class="panel" aria-label="授权对象">
      <h2>授权对象</h2>
      <template v-if="pinned">
        <p v-if="target.error.value" role="alert" class="form-error">
          {{ target.error.value }}
          <button class="secondary-button" @click="target.reload">重试</button>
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
          @click="navigate({ name: 'admin-groups', groupId: selectedGroupId })"
        >
          查看组成员
        </button>
      </template>
      <template v-else>
        <label class="control-field access-narrow"><span>授权对象类型</span><select v-model="kind" :disabled="saving">
          <option value="group">用户组</option>
          <option value="user">个人运维账号</option>
        </select></label>
        <AccessPicker
          :key="kind"
          v-model="subject"
          :api="api"
          :kind="kind"
          :label="kind === 'group' ? '用户组' : '运维账号'"
          :disabled="saving"
        />
      </template>
    </section>
    <template v-if="principal">
      <AccessDiagnostics
        v-if="selectedUserId"
        :api="api"
        :user-id="selectedUserId"
        :revision="revision"
      />
      <section v-if="canWrite" class="panel" aria-label="办理医院权限">
        <h2>为{{ principal.label }}办理权限</h2>
        <div v-if="selectedUserId" class="filter-actions">
          <button
            class="secondary-button"
            :aria-pressed="intent === 'join'"
            :disabled="saving"
            @click="intent = 'join'"
          >
            加入已有用户组
          </button><button
            class="secondary-button"
            :aria-pressed="intent === 'grant'"
            :disabled="saving"
            @click="intent = 'grant'"
          >
            单独授权医院
          </button>
        </div>
        <template v-if="intent === 'join' && selectedUserId">
          <AccessPicker
            v-model="joinGroup"
            :api="api"
            kind="group"
            label="加入的用户组"
            :disabled="saving"
          />
          <AccessGrantList
            v-if="joinGroup"
            :api="api"
            :group-id="joinGroup.id"
            :revision="revision"
            title="该组已配置的医院"
          />
          <p v-if="joinGroup" class="muted">
            加入后继承该组当前有效的医院授权。
          </p>
          <button
            type="button"
            class="primary-button"
            :disabled="saving || !joinGroup"
            @click="addToGroup"
          >
            确认加入
          </button>
        </template>
        <template v-else>
          <AccessPicker
            v-model="hospital"
            :api="api"
            kind="hospital"
            label="授权医院"
            :disabled="saving"
          />
          <form
            data-testid="hospital-grant-form"
            class="grant-form"
            @submit.prevent="createGrant"
          >
            <label class="control-field"><span>生效时间（本地时间）</span><input
              v-model="starts"
              type="datetime-local"
              :disabled="saving"
            ><small v-if="!starts">立即生效</small></label>
            <label class="control-field"><span>到期时间（本地时间）</span><input
              v-model="ends"
              type="datetime-local"
              :disabled="saving"
            ><small v-if="!ends">长期有效</small></label>
            <button
              type="submit"
              class="primary-button"
              :disabled="saving || !hospital"
            >
              保存授权
            </button>
          </form>
        </template>
      </section>
    </template>
    <section class="panel">
      <label><input
        v-model="inspectByHospital"
        type="checkbox"
        :disabled="saving"
      >
        按医院筛选已有规则</label>
      <AccessPicker
        v-if="inspectByHospital"
        v-model="ruleHospital"
        :api="api"
        kind="hospital"
        label="筛选医院"
        :disabled="saving"
      />
    </section>
    <AccessGrantList
      v-if="(!pinned || principal) && (!inspectByHospital || ruleHospital)"
      :api="api"
      :user-id="selectedUserId"
      :group-id="selectedGroupId"
      :hospital-id="inspectByHospital ? ruleHospital?.id : undefined"
      :revision="revision"
      :title="
        principal ? principal.label + '的直接授权规则' : '已配置的授权规则'
      "
      editable
      :disabled="saving"
      @revoke="revoke"
    />
  </section>
</template>
<style scoped>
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
.grant-form button {
  align-self: center;
}
</style>
