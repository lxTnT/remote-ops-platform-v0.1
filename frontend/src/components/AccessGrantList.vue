<script setup lang="ts">
import { ref, watch } from 'vue'
import { formatApiDateTime } from '@/dateTime'
import type { HospitalAccessGrant } from '@/api/admin'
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
  disabled?: boolean
}>()
const emit = defineEmits<{ revoke: [grant: HospitalAccessGrant] }>()
const offset = ref(0)
watch(
  () => [props.groupId, props.userId, props.hospitalId, props.revision],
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
        <table>
          <thead>
            <tr>
              <th scope="col">医院</th>
              <th scope="col">授权对象</th>
              <th scope="col">当前状态</th>
              <th scope="col">生效时间</th>
              <th scope="col">到期时间</th>
              <th v-if="editable" scope="col">操作</th>
            </tr>
          </thead>
          <tbody>
            <tr v-for="grant in data.items" :key="grant.id">
              <th scope="row">{{ grant.hospital_name }}</th>
              <td>{{ grantLabel(grant) }}</td>
              <td>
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
              <td>
                {{
                  grant.starts_at
                    ? formatApiDateTime(grant.starts_at)
                    : '立即生效'
                }}
              </td>
              <td>
                {{
                  grant.expires_at
                    ? formatApiDateTime(grant.expires_at)
                    : '长期有效'
                }}
              </td>
              <td v-if="editable">
                <button
                  class="secondary-button compact-button"
                  type="button"
                  :disabled="disabled"
                  :aria-label="
                    '撤销' +
                      grantLabel(grant) +
                      '对' +
                      grant.hospital_name +
                      '的授权'
                  "
                  @click="emit('revoke', grant)"
                >
                  撤销
                </button>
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
