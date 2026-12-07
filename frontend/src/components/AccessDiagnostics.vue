<script setup lang="ts">
import { ref, watch } from 'vue'
import { formatApiDateTime } from '@/dateTime'
import AccessPagination from './AccessPagination.vue'
import { type ManagementClient, useAccessRead, pageSize } from './accessQueries'

const props = defineProps<{
  api: ManagementClient
  userId: string
  revision: number
}>()
const emit = defineEmits<{
  snapshot: [
    snapshot: { userId: string; revision: number; visibleTotal: number } | null,
  ]
}>()
const offset = ref(0)
watch(
  () => props.userId,
  () => {
    offset.value = 0
  },
  { flush: 'sync' },
)
const { data, error, loading, reload } = useAccessRead((signal) => {
  void props.revision
  return props.api.diagnoseHospitalAccess(
    props.userId,
    { offset: offset.value, limit: pageSize },
    signal,
  )
}, '实际医院范围读取失败。')
watch([data, error, loading], ([result, problem, pending]) => {
  emit(
    'snapshot',
    !pending &&
      !problem &&
      result?.user_id === props.userId &&
      !result.global_admin
      ? {
          userId: result.user_id,
          revision: props.revision,
          visibleTotal: result.visible_total,
        }
      : null,
  )
})
const reasons: Record<string, string> = {
  HOSPITAL_DISABLED: '医院主数据已停用',
  NO_ENABLED_ENVIRONMENT: '医院没有启用的远程环境',
  HOSPITAL_NOT_SYNCED: '医院缺少同步记录',
  NO_ACTIVE_GRANT: '当前没有有效授权来源',
  USER_DISABLED: '账号已停用',
  ACCESS_ENFORCEMENT_DISABLED: '医院访问控制尚未启用',
}
const states = {
  ACTIVE: '有效',
  GROUP_DISABLED: '组已停用',
  NOT_STARTED: '尚未生效',
  EXPIRED: '已过期',
}
</script>

<template>
  <section
    class="panel"
    aria-label="实际医院范围"
    data-testid="access-diagnostics"
  >
    <h2>实际医院范围</h2>
    <p v-if="error" role="alert" class="form-error">
      {{ error }}
      <button type="button" class="secondary-button" @click="reload">
        重试
      </button>
    </p>
    <p v-else-if="loading" class="muted" role="status">正在核对实际权限…</p>
    <template v-else-if="data">
      <p v-if="data.global_admin">该账号拥有平台管理员权限。</p>
      <template v-else>
        <p role="status">
          当前可见 {{ data.visible_total }} 家医院<span
            v-if="data.access_pending"
          >
            · 等待授权</span><span v-if="!data.user_enabled"> · 账号已停用</span>
        </p>
        <p v-if="!data.enforced" class="notice">医院访问控制尚未启用。</p>
        <p v-if="!data.total" class="muted">没有已配置的医院授权。</p>
        <div v-else class="table-wrap">
          <table class="responsive-table" role="table">
            <thead>
              <tr>
                <th scope="col">医院</th>
                <th scope="col">目录可见性</th>
                <th scope="col">授权来源与期限</th>
              </tr>
            </thead>
            <tbody>
              <tr v-for="hospital in data.items" :key="hospital.hospital_id">
                <th scope="row">{{ hospital.hospital_name }}</th>
                <td data-label="目录可见性">
                  {{ hospital.visible ? '当前可见' : '已配置，当前不可见' }}
                  <p v-if="hospital.reason_codes.length" class="muted">
                    {{
                      hospital.reason_codes
                        .map((code) => reasons[code] || '可见性待核对')
                        .join('、')
                    }}
                  </p>
                </td>
                <td data-label="授权来源与期限">
                  <div
                    v-for="source in hospital.sources"
                    :key="source.grant_id"
                  >
                    {{
                      source.group_id
                        ? '用户组 · ' + source.group_name
                        : '个人授权'
                    }}
                    · {{ states[source.status] }}
                    <small class="source-time">{{
                      source.starts_at
                        ? formatApiDateTime(source.starts_at)
                        : '立即生效'
                    }}
                      /
                      {{
                        source.expires_at
                          ? formatApiDateTime(source.expires_at) + ' 到期'
                          : '长期有效'
                      }}</small>
                  </div>
                </td>
              </tr>
            </tbody>
          </table>
        </div>
        <AccessPagination
          v-model:offset="offset"
          :total="data.total"
          :limit="data.limit"
          label="实际医院范围分页"
        />
      </template>
    </template>
  </section>
</template>
<style scoped>
.source-time {
  display: block;
  color: var(--fe-muted);
}
</style>
