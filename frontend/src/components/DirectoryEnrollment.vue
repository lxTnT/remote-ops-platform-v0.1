<script setup lang="ts">
/* eslint-disable vue/html-indent, vue/html-closing-bracket-newline, vue/html-self-closing */
import { onBeforeUnmount, onMounted, ref, watch } from 'vue'
import {
  ApiError,
  type DirectoryUser,
  type PlatformApi,
  type UserRole,
  safeErrorMessage,
} from '@/api/platform'

const props = defineProps<{ api: PlatformApi }>()
const emit = defineEmits<{ created: [] }>()
const enabled = ref(false)
const configured = ref(false)
const directBind = ref(false)
const username = ref('')
const subject = ref<DirectoryUser | null>(null)
const name = ref('')
const role = ref<UserRole>('OPERATOR')
const busy = ref(false)
const error = ref('')
let alive = true
let generation = 0
watch(username, () => {
  generation++
  subject.value = null
  error.value = ''
})
onBeforeUnmount(() => {
  alive = false
  generation++
  subject.value = null
})
onMounted(async () => {
  if (!props.api.getAuthMethods) return
  try {
    const methods = await props.api.getAuthMethods()
    if (alive) {
      enabled.value = methods.ldap_enabled
      directBind.value = methods.ldap_direct_bind === true
      configured.value = methods.ldap_configured
    }
  } catch {
    /* Existing local management is independent of directory availability. */
  }
})

async function lookup() {
  if (busy.value || !configured.value || !props.api.lookupDirectoryUser) return
  busy.value = true
  error.value = ''
  subject.value = null
  const current = ++generation
  try {
    const value = await props.api.lookupDirectoryUser(username.value)
    if (alive && current === generation) {
      subject.value = value
      name.value = value.name
      role.value = 'OPERATOR'
    }
  } catch (e) {
    if (alive && current === generation) {
      if (e instanceof ApiError && e.code === 'DIRECTORY_USER_AMBIGUOUS') {
        error.value = '目录中匹配到多条记录，请核对并输入员工的完整域登录名。'
      } else if (e instanceof ApiError && e.code === 'DIRECTORY_USER_NOT_FOUND') {
        error.value = '当前目录范围内没有找到该账号，请核对 Windows 短账号或完整域登录名。'
      } else {
        error.value = safeErrorMessage(e, '目录查询失败，请稍后再试。')
      }
    }
  } finally {
    if (alive) busy.value = false
  }
}

async function approve() {
  if (
    busy.value ||
    !subject.value?.active ||
    !name.value.trim() ||
    !props.api.approveDirectoryUser
  )
    return
  busy.value = true
  error.value = ''
  try {
    await props.api.approveDirectoryUser({
      directory_id: subject.value.directory_id,
      object_guid: subject.value.object_guid,
      name: name.value.trim(),
      role: role.value,
    })
    if (alive) {
      subject.value = null
      username.value = ''
      emit('created')
    }
  } catch (e) {
    if (alive) error.value = safeErrorMessage(e, '域用户开通失败，请重新查询。')
  } finally {
    if (alive) busy.value = false
  }
}
</script>

<template>
  <p v-if="enabled && directBind" class="muted">
    员工首次使用域账号登录后，可在「等待授权」中找到该用户，再分配医院权限或加入用户组。
  </p>
  <details v-else-if="enabled" class="panel enrollment-options">
    <summary>预先开通域账号</summary>
    <p class="muted">按 Windows 短账号或完整域登录名查找，核对目录账号后开通。</p>
    <p v-if="!configured" role="status">目录尚未配置，本地用户管理仍可使用。</p>
    <form v-else class="environment-form" @submit.prevent="lookup">
      <label
        >域账号<input
          v-model="username"
          autocomplete="off"
          :disabled="busy"
          maxlength="320"
          required
      /></label>
      <button class="secondary-button" type="submit" :disabled="busy">
        {{ busy ? '处理中…' : '查找域用户' }}
      </button>
    </form>
    <form v-if="subject" class="environment-form" @submit.prevent="approve">
      <p>目录账号：{{ subject.login_name }}</p>
      <p v-if="!subject.active" role="alert">该目录账号不可用，不能开通。</p>
      <label
        >显示名<input v-model="name" :disabled="busy" maxlength="255" required
      /></label>
      <label
        >平台角色<select v-model="role" :disabled="busy">
          <option value="OPERATOR">运维人员</option>
          <option value="ADMIN">管理员</option>
        </select></label
      >
      <button
        class="primary-button"
        type="submit"
        :disabled="busy || !subject.active"
      >
        确认开通选定用户
      </button>
    </form>
    <p v-if="error" class="form-error" role="alert">{{ error }}</p>
  </details>
</template>
