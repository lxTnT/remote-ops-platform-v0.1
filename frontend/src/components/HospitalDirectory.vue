<script setup lang="ts">
import { ref } from 'vue'

import {
  type CurrentUser,
  type DirectoryRemoteStatus,
  type Hospital,
  type PlatformApi,
  isPermissionError,
} from '@/api/platform'
import { navigate } from '@/router'

import StatePanel from './StatePanel.vue'

const props = defineProps<{
  api: PlatformApi
  user: CurrentUser
}>()

const pageSize = 8
const query = ref('')
const selectedStatus = ref<DirectoryRemoteStatus | ''>('')
const offset = ref(0)
const hospitals = ref<Hospital[]>([])
const state = ref<'loading' | 'ready' | 'error' | 'forbidden'>('loading')
const errorMessage = ref('')
const hasNextPage = ref(false)

const statusLabels: Record<DirectoryRemoteStatus, string> = {
  UNCONFIGURED: '未接入',
  CONFIGURING: '配置中',
  ENABLED: '已接入',
  PAUSED: '已暂停',
}

function formatDate(value: string | null): string {
  return value ? new Date(value).toLocaleString('zh-CN') : '暂无记录'
}

function statusLabel(status: DirectoryRemoteStatus): string {
  return statusLabels[status]
}

async function load() {
  state.value = 'loading'
  errorMessage.value = ''
  try {
    const result = await props.api.listHospitals({
      q: query.value.trim() || undefined,
      remoteStatus:
        props.user.role === 'ADMIN' && selectedStatus.value
          ? selectedStatus.value
          : undefined,
      offset: offset.value,
      limit: pageSize,
    })
    hospitals.value = result
    hasNextPage.value = result.length === pageSize
    state.value = 'ready'
  } catch (error) {
    state.value = isPermissionError(error) ? 'forbidden' : 'error'
    errorMessage.value =
      error instanceof Error ? error.message : '医院目录加载失败'
  }
}

function search() {
  offset.value = 0
  void load()
}

function changePage(delta: number) {
  offset.value = Math.max(0, offset.value + delta * pageSize)
  void load()
}

void load()
</script>

<template>
  <section class="content-section" aria-labelledby="directory-title">
    <div class="section-heading">
      <div>
        <p class="eyebrow">医院目录</p>
        <h1 id="directory-title">选择远程运维医院</h1>
        <p class="muted">
          目录与可见性由服务端决定，页面不复制或改写远程接入规则。
        </p>
      </div>
      <span class="role-note">{{
        user.role === 'ADMIN' ? '管理员视图' : '运维人员视图'
      }}</span>
    </div>

    <form class="toolbar" @submit.prevent="search">
      <label class="search-field">
        <span>搜索医院名称或唯一标识</span>
        <input
          v-model="query"
          type="search"
          placeholder="输入关键词"
          maxlength="128"
        >
      </label>
      <label v-if="user.role === 'ADMIN'" class="filter-field">
        <span>远程接入状态</span>
        <select v-model="selectedStatus" @change="search">
          <option value="">全部状态</option>
          <option
            v-for="(label, status) in statusLabels"
            :key="status"
            :value="status"
          >
            {{ label }}
          </option>
        </select>
      </label>
      <button class="primary-button" type="submit">搜索</button>
    </form>

    <StatePanel
      v-if="state === 'loading'"
      title="正在加载医院目录"
      message="正在读取最近同步的目录缓存。"
    />
    <StatePanel
      v-else-if="state === 'forbidden'"
      title="暂无目录权限"
      message="当前账号没有访问医院目录的权限。"
      action-label="重试"
      @retry="load"
    />
    <StatePanel
      v-else-if="state === 'error'"
      title="医院目录加载失败"
      :message="errorMessage"
      action-label="重试"
      @retry="load"
    />
    <StatePanel
      v-else-if="hospitals.length === 0"
      title="没有匹配的医院"
      message="请调整搜索条件，或等待管理员完成远程环境配置。"
      action-label="重新加载"
      @retry="load"
    />

    <div v-else class="hospital-grid">
      <article
        v-for="hospital in hospitals"
        :key="hospital.id"
        class="hospital-card"
      >
        <div class="card-topline">
          <span
            :class="[
              'status-pill',
              `status-${hospital.remote_status.toLowerCase()}`,
            ]"
          >
            {{ statusLabel(hospital.remote_status) }}
          </span>
          <span class="source-state">{{
            hospital.enabled ? '主数据启用' : '主数据停用'
          }}</span>
        </div>
        <h2>{{ hospital.name }}</h2>
        <dl class="compact-details">
          <div>
            <dt>唯一标识</dt>
            <dd>{{ hospital.external_hospital_id }}</dd>
          </div>
          <div>
            <dt>区域</dt>
            <dd>{{ hospital.region || '未提供' }}</dd>
          </div>
          <div>
            <dt>最近同步</dt>
            <dd>{{ formatDate(hospital.last_synced_at) }}</dd>
          </div>
        </dl>
        <button
          class="secondary-button"
          type="button"
          @click="navigate({ name: 'hospital', id: hospital.id })"
        >
          查看医院详情
        </button>
      </article>
    </div>

    <nav
      v-if="state === 'ready' && hospitals.length > 0"
      class="pagination"
      aria-label="医院目录分页"
    >
      <span>第 {{ Math.floor(offset / pageSize) + 1 }} 页</span>
      <div>
        <button
          class="secondary-button"
          type="button"
          :disabled="offset === 0"
          @click="changePage(-1)"
        >
          上一页
        </button>
        <button
          class="secondary-button"
          type="button"
          :disabled="!hasNextPage"
          @click="changePage(1)"
        >
          下一页
        </button>
      </div>
    </nav>
  </section>
</template>
