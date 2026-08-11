<script setup lang="ts">
/* eslint-disable vue/html-self-closing */
import { ref } from 'vue'

import {
  type CurrentUser,
  type DirectoryRemoteStatus,
  type Hospital,
  type PlatformApi,
  isPermissionError,
  safeErrorMessage,
} from '@/api/platform'
import { formatApiDateTime } from '@/dateTime'
import { navigate } from '@/router'

import StatePanel from './StatePanel.vue'

const props = defineProps<{
  api: PlatformApi
  user: CurrentUser
}>()

const pageSize = 20
const query = ref('')
const region = ref('')
const selectedStatus = ref<DirectoryRemoteStatus | ''>('')
const offset = ref(0)
const lastRequestedOffset = ref(0)
const hospitals = ref<Hospital[]>([])
const state = ref<'loading' | 'ready' | 'error' | 'forbidden'>('loading')
const errorMessage = ref('')
const total = ref(0)
const pageLoading = ref(false)
const pageError = ref('')
const pageNotice = ref('')

const statusLabels: Record<DirectoryRemoteStatus, string> = {
  UNCONFIGURED: '未接入',
  CONFIGURING: '配置中',
  ENABLED: '已接入',
  PAUSED: '已暂停',
}

function formatDate(value: string | null): string {
  return value ? formatApiDateTime(value) : '暂无记录'
}

function statusLabel(status: DirectoryRemoteStatus): string {
  return statusLabels[status]
}

async function load(requestedOffset = offset.value) {
  lastRequestedOffset.value = requestedOffset
  const hasVisiblePage = hospitals.value.length > 0
  if (!hasVisiblePage && requestedOffset === 0) state.value = 'loading'
  pageLoading.value = true
  pageError.value = ''
  pageNotice.value = ''
  try {
    const result = await props.api.listHospitals({
      q: query.value.trim() || undefined,
      remoteStatus:
        props.user.role === 'ADMIN' && selectedStatus.value
          ? selectedStatus.value
          : undefined,
      region: region.value.trim() || undefined,
      offset: requestedOffset,
      limit: pageSize,
    })
    if (requestedOffset > 0 && result.items.length === 0) {
      total.value = result.total
      pageNotice.value = '已到目录最后一页，当前页数据已保留。'
      state.value = 'ready'
      return
    }
    offset.value = requestedOffset
    hospitals.value = result.items
    total.value = result.total
    state.value = 'ready'
  } catch (error) {
    const message = safeErrorMessage(error, '医院目录加载失败')
    if (hasVisiblePage) {
      pageError.value = message
      state.value = 'ready'
    } else {
      state.value = isPermissionError(error) ? 'forbidden' : 'error'
      errorMessage.value = message
    }
  } finally {
    pageLoading.value = false
  }
}

function search() {
  void load(0)
}

function changePage(delta: number) {
  void load(Math.max(0, offset.value + delta * pageSize))
}

const totalPages = () => Math.max(1, Math.ceil(total.value / pageSize))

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
        />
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
      <label class="filter-field">
        <span>区域</span>
        <input
          v-model="region"
          type="search"
          placeholder="输入区域名称"
          maxlength="128"
        />
      </label>
      <button class="primary-button" type="submit">搜索</button>
    </form>

    <div v-if="pageError" class="notice error-notice" role="alert">
      <span>{{ pageError }}</span>
      <button
        class="secondary-button"
        type="button"
        @click="load(lastRequestedOffset)"
      >
        重试当前页
      </button>
    </div>
    <div v-if="pageNotice" class="notice" role="status">{{ pageNotice }}</div>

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
      <span>
        第 {{ Math.floor(offset / pageSize) + 1 }} / {{ totalPages() }} 页， 共
        {{ total }} 条
      </span>
      <div>
        <button
          class="secondary-button"
          type="button"
          :disabled="offset === 0 || pageLoading"
          @click="changePage(-1)"
        >
          上一页
        </button>
        <button
          class="secondary-button"
          type="button"
          :disabled="offset + pageSize >= total || pageLoading"
          @click="changePage(1)"
        >
          下一页
        </button>
      </div>
    </nav>
  </section>
</template>
