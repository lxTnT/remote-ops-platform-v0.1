<script setup lang="ts">
import type { HospitalGrantBatch } from '@/api/admin'
import { formatApiDateTime } from '@/dateTime'

defineProps<{ items: HospitalGrantBatch['items'] }>()

const dispositions = {
  CREATE: '待新增',
  CREATED: '已新增',
  EXISTS: '已授权（保留原有效期）',
}
</script>

<template>
  <div class="table-wrap">
    <table class="responsive-table" role="table">
      <thead>
        <tr>
          <th scope="col">医院</th>
          <th scope="col">处理</th>
          <th scope="col">规则状态</th>
          <th scope="col">医院接入</th>
          <th scope="col">有效期</th>
        </tr>
      </thead>
      <tbody>
        <tr v-for="item in items" :key="item.hospital_id">
          <th scope="row">{{ item.hospital_name }}</th>
          <td data-label="处理">{{ dispositions[item.disposition] }}</td>
          <td data-label="规则状态">{{ item.effective_now ? '当前有效' : '当前未生效' }}</td>
          <td data-label="医院接入">{{ item.hospital_ready ? '已就绪' : '医院未就绪，暂不可见' }}</td>
          <td data-label="有效期">
            {{
              item.starts_at ? formatApiDateTime(item.starts_at) : '立即生效'
            }}
            <span class="expiry">{{
              item.expires_at
                ? formatApiDateTime(item.expires_at) + ' 到期'
                : '长期有效'
            }}</span>
          </td>
        </tr>
      </tbody>
    </table>
  </div>
</template>

<style scoped>
.expiry {
  display: block;
}
</style>
