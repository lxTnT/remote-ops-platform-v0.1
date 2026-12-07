<script setup lang="ts">
import { nextTick, ref, watch } from 'vue'
import type { AccessGroup, AccessGroupMember } from '@/api/admin'
import { navigate } from '@/router'
import { statusTone } from '@/statusTone'
import AccessPicker from './AccessPicker.vue'
import AccessGrantList from './AccessGrantList.vue'
import AccessDiagnostics from './AccessDiagnostics.vue'
import AccessPagination from './AccessPagination.vue'
import DangerConfirmDialog from './DangerConfirmDialog.vue'
import {
  type AccessChoice,
  type ManagementClient,
  useAccessRead,
  useAccessWrite,
  pageSize,
} from './accessQueries'

const props = defineProps<{ api: ManagementClient; initialGroupId?: string }>()
const selectedId = ref(props.initialGroupId || '')
const groupOffset = ref(0)
const memberOffset = ref(0)
const search = ref('')
const applied = ref('')
const groupName = ref('')
const description = ref('')
const member = ref<AccessChoice | null>(null)
const checkedMember = ref<AccessChoice | null>(null)
const feedback = ref<HTMLElement | null>(null)
const dangerConfirm = ref<InstanceType<typeof DangerConfirmDialog> | null>(null)
const { saving, error: writeError, notice, revision, save } = useAccessWrite()
const list = useAccessRead((signal) => {
  void revision.value
  return props.api.listAccessGroups(
    { q: applied.value, offset: groupOffset.value, limit: pageSize },
    signal,
  )
}, '用户组加载失败。')
const selected = useAccessRead(async (signal) => {
  void revision.value
  if (!selectedId.value) return null
  const id = selectedId.value
  const result = await props.api.listAccessGroups(
    { group_id: id, limit: 1 },
    signal,
  )
  const group = result.items.find((item) => item.id === id)
  if (!group) throw new Error('Unknown group')
  return group
}, '找不到指定用户组，请返回列表选择。')
watch(selected.data, (group) => {
  if (group) {
    groupName.value = group.name
    description.value = group.description || ''
  }
})
const members = useAccessRead((signal) => {
  void revision.value
  return selectedId.value
    ? props.api.listAccessGroupMembers(
        selectedId.value,
        { offset: memberOffset.value, limit: pageSize },
        signal,
      )
    : null
}, '组成员读取失败。')
function chooseGroup(id: string) {
  if (selectedId.value !== id) dangerConfirm.value?.cancel()
  selectedId.value = id
  groupName.value = ''
  description.value = ''
  member.value = null
  checkedMember.value = null
  memberOffset.value = 0
  notice.value = ''
  writeError.value = ''
  if (window.location.pathname === '/admin/groups') {
    const params = new URLSearchParams()
    if (id) params.set('group_id', id)
    window.history.replaceState(
      window.history.state,
      '',
      params.size ? `/admin/groups?${params}` : '/admin/groups',
    )
  }
}
function findGroups() {
  applied.value = search.value.trim()
  groupOffset.value = 0
  list.reload()
}
async function saveGroup() {
  const input = {
    name: groupName.value.trim(),
    description: description.value.trim() || null,
  }
  if (!input.name) {
    writeError.value = '请输入用户组名称。'
    return
  }
  const id = selectedId.value
  let savedId = ''
  await save(
    async (signal) => {
      const group = id
        ? await props.api.updateAccessGroup(id, input, signal)
        : await props.api.createAccessGroup(input, signal)
      savedId = group.id
    },
    id ? '用户组已保存。' : '用户组已创建。',
    () => {
      if (!id) {
        chooseGroup(savedId)
        notice.value = '用户组已创建。'
      }
    },
  )
}
async function toggle(group: AccessGroup) {
  const api = props.api
  if (saving.value) return
  if (group.enabled) {
    const confirmed = await dangerConfirm.value?.confirm({
      title: '停用用户组',
      target: group.name,
      message: '停用后，成员将失去来自该组的医院权限。',
      confirmLabel: '确认停用',
    })
    if (!confirmed || api !== props.api || saving.value) return
    if (!list.data.value?.items.some((item) => item.id === group.id && item.enabled)) return
  }
  await save(
    async (signal) => {
      await api.updateAccessGroup(
        group.id,
        { enabled: !group.enabled },
        signal,
      )
    },
    group.enabled ? '用户组已停用。' : '用户组已启用。',
  )
}
function memberLabel(u: AccessGroupMember) {
  return u.username
    ? `${u.name}（${u.username} · ${u.auth_provider === 'LDAP' ? '域账号' : '本地账号'}）`
    : `${u.name}（${u.id}）`
}
async function changeMember(target: AccessChoice, add: boolean) {
  const groupId = selectedId.value
  const api = props.api
  if (!groupId || !target.id || !selected.data.value || saving.value) return
  if (!add) {
    const confirmed = await dangerConfirm.value?.confirm({
      title: '移除组成员',
      target: `${selected.data.value.name} · ${target.label}`,
      message: '移除后，该用户将失去来自该组的医院权限。',
      confirmLabel: '确认移除',
    })
    if (!confirmed || api !== props.api || selectedId.value !== groupId || saving.value) return
  }
  await save(
    async (signal) => {
      if (add) await api.addAccessGroupMember(groupId, target.id, signal)
      else await api.removeAccessGroupMember(groupId, target.id, signal)
    },
    add ? '已确认组成员。' : '组成员已移除。',
    () => {
      member.value = null
      memberOffset.value = 0
      checkedMember.value = target
      void nextTick(() => feedback.value?.focus())
    },
  )
}
</script>
<template>
  <section class="content-section" aria-labelledby="access-groups-title">
    <DangerConfirmDialog ref="dangerConfirm" />
    <div class="section-heading">
      <h1 id="access-groups-title">用户组管理</h1>
      <button class="secondary-button" :disabled="saving" @click="revision++">
        刷新
      </button>
    </div>
    <p v-if="list.data.value?.enforced === false" class="notice">
      医院访问控制尚未启用，组内规则用于预览。
    </p>
    <p v-if="notice" ref="feedback" class="notice" role="status" tabindex="-1">
      {{ notice }}
      <a v-if="checkedMember" href="#member-access-result">查看该成员的实际医院范围</a>
    </p>
    <p v-if="writeError" class="form-error" role="alert">{{ writeError }}</p>
    <section class="panel" aria-label="用户组列表">
      <div class="panel-heading">
        <h2>用户组</h2>
        <button
          v-if="selectedId"
          class="secondary-button"
          :disabled="saving"
          @click="chooseGroup('')"
        >
          新建用户组
        </button>
      </div>
      <form class="filter-actions" @submit.prevent="findGroups">
        <label class="control-field"><span>搜索用户组</span><input v-model="search" type="search" maxlength="120"></label><button class="secondary-button">搜索</button>
      </form>
      <p v-if="list.error.value" class="form-error" role="alert">
        {{ list.error.value }}
        <button class="secondary-button" @click="list.reload">重试</button>
      </p>
      <p v-else-if="list.loading.value" class="muted">正在读取用户组…</p>
      <template v-else-if="list.data.value">
        <p v-if="!list.data.value.items.length" class="muted">
          暂无匹配的用户组。
        </p>
        <div v-else class="table-wrap">
          <table class="responsive-table" role="table">
            <thead>
              <tr>
                <th scope="col">名称</th>
                <th scope="col">成员</th>
                <th scope="col">状态</th>
                <th scope="col">操作</th>
              </tr>
            </thead>
            <tbody>
              <tr v-for="group in list.data.value.items" :key="group.id">
                <th scope="row">{{ group.name }}</th>
                <td data-label="成员" class="table-numeric">{{ group.member_count }}</td>
                <td data-label="状态">
                  <span :class="['status-pill', statusTone(group.enabled ? 'ENABLED' : 'DISABLED')]">
                    {{ group.enabled ? '启用' : '停用' }}
                  </span>
                </td>
                <td data-label="操作">
                  <button
                    type="button"
                    class="ghost-button compact-button"
                    :disabled="saving"
                    :aria-pressed="selectedId === group.id"
                    @click="chooseGroup(group.id)"
                  >
                    管理
                  </button>
                  <button
                    type="button"
                    class="secondary-button compact-button"
                    :disabled="saving"
                    @click="toggle(group)"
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
          :total="list.data.value.total"
          :limit="list.data.value.limit"
          label="用户组分页"
        />
      </template>
    </section>
    <p v-if="selected.error.value" class="form-error" role="alert">
      {{ selected.error.value }}
      <button class="secondary-button" @click="selected.reload">重试</button>
    </p>
    <section v-if="!selectedId || selected.data.value" class="panel">
      <div class="panel-heading">
        <h2>{{ selected.data.value?.name || '创建用户组' }}</h2>
        <button
          v-if="selectedId"
          class="secondary-button"
          :disabled="saving"
          @click="navigate({ name: 'admin-access', groupId: selectedId })"
        >
          管理本组医院
        </button>
      </div>
      <form
        class="access-fields"
        data-testid="access-group-form"
        @submit.prevent="saveGroup"
      >
        <label class="control-field"><span>用户组名称</span><input
          v-model="groupName"
          required
          maxlength="120"
          :disabled="saving"
        ></label>
        <label class="control-field"><span>说明</span><input v-model="description" maxlength="500" :disabled="saving"></label>
        <button class="secondary-button" :disabled="saving">
          {{ selectedId ? '保存修改' : '创建用户组' }}
        </button>
      </form>
    </section>
    <template v-if="selected.data.value">
      <details class="panel">
        <summary>查看本组已配置的医院</summary>
        <AccessGrantList
          :api="api"
          :group-id="selectedId"
          :revision="revision"
          title="本组已配置的医院"
        />
      </details>
      <section class="panel" aria-label="组成员">
        <h2>{{ selected.data.value.name }}的成员</h2>
        <p v-if="!selected.data.value.enabled" class="notice">
          该组已停用，组内医院授权当前不生效。
        </p>
        <AccessPicker
          :key="selectedId"
          v-model="member"
          :api="api"
          kind="user"
          label="成员"
          :disabled="saving"
        />
        <button
          class="primary-button"
          data-testid="add-group-member"
          :disabled="!member || saving"
          @click="member && changeMember(member, true)"
        >
          添加成员
        </button>
        <p v-if="members.error.value" role="alert" class="form-error">
          {{ members.error.value }}
          <button class="secondary-button" @click="members.reload">重试</button>
        </p>
        <template v-else-if="members.data.value">
          <p v-if="!members.data.value.items.length" class="muted">
            暂无成员。
          </p>
          <ul v-else class="access-members">
            <li v-for="item in members.data.value.items" :key="item.id">
              <span>{{ memberLabel(item) }} ·
                {{ item.status === 'ACTIVE' ? '启用' : '停用' }}</span><button
                class="secondary-button compact-button"
                :disabled="saving"
                @click="
                  changeMember({ id: item.id, label: memberLabel(item) }, false)
                "
              >
                移除成员
              </button>
            </li>
          </ul>
          <AccessPagination
            v-model:offset="memberOffset"
            :limit="members.data.value.limit"
            :total="members.data.value.total"
            label="组成员分页"
          />
        </template>
      </section>
      <template v-if="checkedMember">
        <p id="member-access-result" class="notice" tabindex="-1">
          当前核对 {{ checkedMember.label }}
        </p>
        <AccessDiagnostics
          :api="api"
          :user-id="checkedMember.id"
          :revision="revision"
        />
      </template>
    </template>
  </section>
</template>
<style scoped>
.access-fields,
.filter-actions,
.access-members li {
  display: flex;
  flex-wrap: wrap;
  align-items: end;
  gap: 12px;
  margin: 12px 0;
}
.access-members {
  list-style: none;
  padding: 0;
}
.access-members li {
  align-items: center;
  justify-content: space-between;
}
td button + button {
  margin-left: 6px;
}
</style>
