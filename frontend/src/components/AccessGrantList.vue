<script setup lang="ts">
import { ref, watch } from 'vue'
import { formatApiDateTime } from '@/dateTime'
import type { HospitalAccessGrant, HospitalGrantChangeInput } from '@/api/admin'
import AccessPagination from './AccessPagination.vue'
import {
  grantLabel,
  pageSize,
  type ManagementClient,
  useAccessRead,
} from './accessQueries'

const props = defineProps<{
  api: ManagementClient
  groupId?: string
  userId?: string
  hospitalId?: string
  revision: number
  title: string
  emptyText?: string
  editable?: boolean
  transferable?: boolean
  disabled?: boolean
}>()
const emit = defineEmits<{
  transfer: [grant: HospitalAccessGrant, event: MouseEvent]
  change: [
    grant: HospitalAccessGrant,
    action: HospitalGrantChangeInput['action'],
    event: MouseEvent,
  ]
}>()
const offset = ref(0)
watch(
  () => [props.groupId, props.userId, props.hospitalId],
  () => {
    offset.value = 0
  },
  { flush: 'sync' },
)
const { data, error, loading, reload } = useAccessRead((signal) => {
  void props.revision
  return props.api.listHospitalGrants(
    {
      offset: offset.value,
      limit: pageSize,
      group_id: props.groupId,
      user_id: props.userId,
      hospital_id: props.hospitalId,
    },
    signal,
  )
}, '医院规则读取失败。')
watch(data, (result) => {
  if (result && offset.value > 0 && offset.value >= result.total)
    offset.value =
      Math.floor(Math.max(0, result.total - 1) / pageSize) * pageSize
})
</script>
<template>
  <section class="panel" :aria-label="title">
    <h2>{{ title }}</h2>
    <p v-if="error" role="alert" class="form-error">
      {{ error }}
      <button class="secondary-button" type="button" @click="reload">
        重试
      </button>
    </p>
    <p v-else-if="loading" class="muted">正在读取医院规则…</p>
    <template v-else-if="data">
      <p v-if="!data.items.length" class="muted">
        {{ emptyText ?? '暂无授权配置。' }}
      </p>
      <div v-else class="table-wrap">
        <table class="responsive-table" role="table">
          <thead>
            <tr>
              <th scope="col">医院</th>
              <th scope="col">授权对象</th>
              <th scope="col">当前状态</th>
              <th scope="col">生效时间</th>
              <th scope="col">到期时间</th>
              <th v-if="editable || transferable" scope="col">操作</th>
            </tr>
          </thead>
          <tbody>
            <tr v-for="grant in data.items" :key="grant.id">
              <th scope="row">{{ grant.hospital_name }}</th>
              <td data-label="授权对象">{{ grantLabel(grant) }}</td>
              <td data-label="当前状态">
                {{
                  grant.effective_now === false
                    ? '当前无效'
                    : grant.hospital_ready === false
                      ? '医院未就绪'
                      : grant.effective_now && grant.hospital_ready
                        ? '已生效，医院已就绪'
                        : '待核对'
                }}
              </td>
              <td data-label="生效时间" class="table-numeric">
                {{
                  grant.starts_at
                    ? formatApiDateTime(grant.starts_at)
                    : '立即生效'
                }}
              </td>
              <td data-label="到期时间" class="table-numeric">
                {{
                  grant.expires_at
                    ? formatApiDateTime(grant.expires_at)
                    : '长期有效'
                }}
              </td>
              <td v-if="editable || transferable" data-label="操作">
                <div class="grant-row-actions">
                  <button
                    v-if="transferable"
                    type="button"
                    class="secondary-button compact-button"
                    data-testid="grant-transfer-open"
                    :disabled="disabled"
                    :aria-label="
                      '变更' +
                        grantLabel(grant) +
                        '对' +
                        grant.hospital_name +
                        '的授权对象'
                    "
                    @click="emit('transfer', grant, $event)"
                  >
                    变更授权对象
                  </button>
                  <button
                    v-if="editable"
                    class="secondary-button compact-button"
                    type="button"
                    data-testid="grant-change-open-edit"
                    :disabled="disabled"
                    :aria-label="
                      '修改' +
                        grantLabel(grant) +
                        '对' +
                        grant.hospital_name +
                        '的授权有效期'
                    "
                    @click="emit('change', grant, 'RESCHEDULE', $event)"
                  >
                    修改有效期
                  </button>
                  <button
                    v-if="editable"
                    class="secondary-button compact-button"
                    type="button"
                    data-testid="grant-change-open-revoke"
                    :disabled="disabled"
                    :aria-label="
                      '撤销' +
                        grantLabel(grant) +
                        '对' +
                        grant.hospital_name +
                        '的授权'
                    "
                    @click="emit('change', grant, 'REVOKE', $event)"
                  >
                    撤销
                  </button>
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
        :label="title + '分页'"
      />
    </template>
  </section>
</template>

<style scoped>
.grant-row-actions {
  display: flex;
  flex-wrap: wrap;
  gap: 6px;
}
</style>
