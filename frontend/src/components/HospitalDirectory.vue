<script setup lang="ts">
/* eslint-disable vue/html-self-closing */
import { computed, onBeforeUnmount, onMounted, reactive, ref, watch } from 'vue'

import {
  type ApiFreshness,
  type CurrentUser,
  type DirectoryRemoteStatus,
  type Hospital,
  type PlatformApi,
  type WorkspaceLease,
  isPermissionError,
  safeErrorMessage,
} from '@/api/platform'
import { formatApiDateTime, freshnessAgeMs } from '@/dateTime'
import { createBoundedPolling } from '@/freshnessPolling'
import { navigate } from '@/router'

import StatePanel from './StatePanel.vue'

const props = defineProps<{
  api: PlatformApi
  user: CurrentUser
}>()

const canUsePersonalShortcuts = computed(
  () => props.user.role === 'OPERATOR' && props.user.status === 'ACTIVE',
)
const directorySearch = ref<HTMLInputElement | null>(null)

const shortcutSections = [
  { key: 'current', title: '当前会话', empty: '暂无当前会话' },
  { key: 'recent', title: '最近申请', empty: '暂无可展示的最近申请' },
] as const
type ShortcutKind = (typeof shortcutSections)[number]['key']
type ShortcutState = {
  phase: 'idle' | 'loading' | 'ready' | 'error'
  items: WorkspaceLease[]
  error: string
}

function emptyShortcut(): ShortcutState {
  return { phase: 'idle', items: [], error: '' }
}

const shortcuts = reactive({
  current: emptyShortcut(),
  recent: emptyShortcut(),
})
const shortcutRequests = { current: 0, recent: 0 }
const currentLeaseLabels = {
  LEASED: '已占用',
  IN_USE: '连接中',
  DISCONNECTED: '已断开',
  RELEASING: '释放中',
  UNKNOWN: '状态待确认',
}
const terminalLeaseStatuses = new Set(['RELEASED', 'EXPIRED', 'FORCE_RELEASED'])

function canContinue(lease: WorkspaceLease): boolean {
  return (
    ['LEASED', 'IN_USE', 'DISCONNECTED'].includes(lease.status) &&
    !lease.disconnect_requested_at
  )
}

function currentLeaseLabel(lease: WorkspaceLease): string {
  return lease.disconnect_requested_at
    ? '正在断开'
    : currentLeaseLabels[lease.status as keyof typeof currentLeaseLabels]
}

const recentApplications = computed(() => {
  const seen = new Set(
    [...shortcuts.current.items, ...shortcuts.recent.items]
      .filter((lease) => Object.hasOwn(currentLeaseLabels, lease.status))
      .map((lease) => lease.remote_environment_id),
  )
  const result: WorkspaceLease[] = []
  for (const lease of shortcuts.recent.items) {
    const environmentId = lease.remote_environment_id
    if (!terminalLeaseStatuses.has(lease.status)) continue
    if (hasEnvironmentTarget(lease)) {
      if (seen.has(environmentId)) continue
      seen.add(environmentId)
    }
    result.push(lease)
    if (result.length === 5) break
  }
  return result
})

async function loadShortcut(kind: ShortcutKind): Promise<void> {
  if (!canUsePersonalShortcuts.value || shortcuts[kind].phase === 'loading') {
    return
  }
  const owner = props.user.id
  const api = props.api
  const request = ++shortcutRequests[kind]
  const isCurrent = () =>
    mounted &&
    canUsePersonalShortcuts.value &&
    props.user.id === owner &&
    props.api === api &&
    request === shortcutRequests[kind]
  shortcuts[kind] = { phase: 'loading', items: [], error: '' }
  try {
    const current = kind === 'current'
    const page = await api.listMyLeases(0, current ? 20 : 50, current ? 'current' : 'all')
    if (!isCurrent()) return
    const items = page.items.filter(
      (lease) =>
        lease.user_id === owner &&
        typeof lease.id === 'string' &&
        Boolean(lease.id.trim()) &&
        (!current || Object.hasOwn(currentLeaseLabels, lease.status)),
    )
    shortcuts[kind] = { phase: 'ready', items, error: '' }
  } catch (error) {
    if (isCurrent()) {
      shortcuts[kind] = {
        phase: 'error',
        items: [],
        error: safeErrorMessage(
          error,
          kind === 'current' ? '当前会话读取失败' : '最近申请读取失败',
        ),
      }
    }
  }
}

function hasEnvironmentTarget(lease: WorkspaceLease): boolean {
  return typeof lease.remote_environment_id === 'string' && Boolean(lease.remote_environment_id.trim())
}

function hasRequestTarget(lease: WorkspaceLease): lease is WorkspaceLease & { hospital_id: string } {
  return (
    typeof lease.hospital_id === 'string' &&
    Boolean(lease.hospital_id.trim()) &&
    hasEnvironmentTarget(lease)
  )
}

function openShortcut(kind: ShortcutKind, lease: WorkspaceLease): void {
  if (!canUsePersonalShortcuts.value || lease.user_id !== props.user.id) return
  if (kind === 'current') {
    navigate({ name: 'sessions', initialLeaseId: lease.id })
  } else if (hasRequestTarget(lease)) {
    navigate({
      name: 'hospital',
      id: lease.hospital_id,
      initialEnvironmentId: lease.remote_environment_id,
    })
  }
}

const pageSize = 20
const query = ref('')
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
const freshness = ref<ApiFreshness | null>(null)
const freshnessReceivedAt = ref<number | null>(null)
let requestSequence = 0
let activeLoadCount = 0
let mounted = false

const statusLabels: Record<DirectoryRemoteStatus, string> = {
  UNCONFIGURED: '未接入',
  CONFIGURING: '配置中',
  ENABLED: '已接入',
  PAUSED: '已暂停',
}

function readUrlState(): void {
  if (typeof window === 'undefined') return
  const params = new URLSearchParams(window.location.search)
  query.value = params.get('q') ?? ''
  const status = params.get('remote_status') as DirectoryRemoteStatus | null
  selectedStatus.value = status && status in statusLabels ? status : ''
  const parsedOffset = Number.parseInt(params.get('offset') ?? '0', 10)
  offset.value =
    Number.isFinite(parsedOffset) && parsedOffset >= 0 ? parsedOffset : 0
}

function writeUrlState(nextOffset: number): void {
  if (typeof window === 'undefined') return
  const params = new URLSearchParams()
  if (query.value.trim()) params.set('q', query.value.trim())
  if (props.user.role === 'ADMIN' && selectedStatus.value) {
    params.set('remote_status', selectedStatus.value)
  }
  if (nextOffset > 0) params.set('offset', String(nextOffset))
  const search = params.toString()
  window.history.pushState(
    {},
    '',
    `${window.location.pathname}${search ? `?${search}` : ''}`,
  )
}

function formatDate(value: string | null): string {
  return value ? formatApiDateTime(value) : '暂无记录'
}

function statusLabel(status: DirectoryRemoteStatus): string {
  return statusLabels[status]
}

async function load(
  requestedOffset = offset.value,
  allowConcurrent = false,
): Promise<boolean> {
  if (pageLoading.value && !allowConcurrent) return false
  const requestId = ++requestSequence
  activeLoadCount += 1
  lastRequestedOffset.value = requestedOffset
  const hasVisiblePage = hospitals.value.length > 0
  if (!hasVisiblePage && requestedOffset === 0) state.value = 'loading'
  pageLoading.value = true
  pageError.value = ''
  pageNotice.value = ''
  const requestQuery = query.value.trim() || undefined
  const requestStatus =
    props.user.role === 'ADMIN' && selectedStatus.value
      ? selectedStatus.value
      : undefined
  try {
    const result = await props.api.listHospitals({
      q: requestQuery,
      remoteStatus: requestStatus,
      offset: requestedOffset,
      limit: pageSize,
    })
    if (requestId !== requestSequence) return false
    if (requestedOffset > 0 && result.items.length === 0) {
      total.value = result.total
      freshness.value = result.freshness ?? null
      freshnessReceivedAt.value = freshness.value ? Date.now() : null
      pageNotice.value = '已到目录最后一页，当前页数据已保留。'
      state.value = 'ready'
      return true
    }
    offset.value = requestedOffset
    hospitals.value = result.items
    total.value = result.total
    freshness.value = result.freshness ?? null
    freshnessReceivedAt.value = freshness.value ? Date.now() : null
    state.value = 'ready'
    return true
  } catch (error) {
    if (requestId !== requestSequence) return false
    const message = safeErrorMessage(error, '医院目录加载失败')
    if (hasVisiblePage) {
      pageError.value = message
      state.value = 'ready'
    } else {
      state.value = isPermissionError(error) ? 'forbidden' : 'error'
      errorMessage.value = message
    }
    return false
  } finally {
    activeLoadCount -= 1
    if (activeLoadCount === 0) {
      pageLoading.value = false
      polling.reschedule()
    }
  }
}

const hasDirectoryTransition = computed(() =>
  hospitals.value.some((hospital) => hospital.remote_status === 'CONFIGURING'),
)

const polling = createBoundedPolling({
  isActive: () => hasDirectoryTransition.value && !pageLoading.value,
  intervalMs: () => 5_000,
  refresh: async () => load(offset.value, false),
})

const freshnessIsStale = computed(() => {
  if (polling.stale.value) return true
  const age = freshnessAgeMs(freshness.value, freshnessReceivedAt.value)
  return Boolean(age !== null && age > 10_000)
})

function search() {
  if (pageLoading.value) return
  writeUrlState(0)
  void load(0)
}

function changePage(delta: number) {
  if (pageLoading.value) return
  const nextOffset = Math.max(0, offset.value + delta * pageSize)
  writeUrlState(nextOffset)
  void load(nextOffset)
}

function clearSearch(): void {
  if (pageLoading.value) return
  query.value = ''
  selectedStatus.value = ''
  writeUrlState(0)
  void load(0)
}

const totalPages = () => Math.max(1, Math.ceil(total.value / pageSize))

function handlePopState() {
  readUrlState()
  void load(offset.value, true)
}

function loadPersonalShortcuts(): void {
  for (const { key } of shortcutSections) {
    shortcutRequests[key] += 1
    shortcuts[key] = emptyShortcut()
    if (mounted) void loadShortcut(key)
  }
}

function refreshDirectory(): void {
  for (const { key } of shortcutSections) void loadShortcut(key)
  void polling.refreshManually()
}

watch(() => [props.api, props.user.id, canUsePersonalShortcuts.value], loadPersonalShortcuts)

onMounted(() => {
  mounted = true
  loadPersonalShortcuts()
  readUrlState()
  void load(offset.value).finally(() => {
    if (mounted) polling.start()
  })
  window.addEventListener('popstate', handlePopState)
})
onBeforeUnmount(() => {
  mounted = false
  polling.stop()
  window.removeEventListener('popstate', handlePopState)
})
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

    <div v-if="canUsePersonalShortcuts" class="shortcut-panels">
      <section
        v-for="section in shortcutSections"
        :key="section.key"
        class="shortcut-panel"
        :aria-labelledby="'shortcut-' + section.key"
      >
        <h2 :id="'shortcut-' + section.key">{{ section.title }}</h2>
        <p v-if="shortcuts[section.key].phase === 'loading'" class="muted" role="status">
          正在读取{{ section.title }}。
        </p>
        <div
          v-else-if="shortcuts[section.key].phase === 'error'"
          class="notice error-notice"
          role="alert"
        >
          <span>{{ shortcuts[section.key].error }}</span>
          <button class="secondary-button" type="button" @click="loadShortcut(section.key)">
            重试{{ section.title }}
          </button>
        </div>
        <template v-else>
          <ul class="shortcut-list">
            <li
              v-for="lease in section.key === 'current' ? shortcuts.current.items : recentApplications"
              :key="lease.id"
              class="shortcut-item"
            >
              <div>
                <strong>{{ lease.hospital_name || '医院信息待确认' }} · {{ lease.environment_name || '远程环境' }}</strong>
                <p class="muted">
                  {{ section.key === 'current' ? currentLeaseLabel(lease) : formatDate(lease.started_at) }}
                </p>
              </div>
              <button
                v-if="section.key === 'current' || hasRequestTarget(lease)"
                class="secondary-button"
                type="button"
                @click="openShortcut(section.key, lease)"
              >
                {{ section.key === 'recent' ? '再次申请' : canContinue(lease) ? '继续工作' : '查看会话' }}
              </button>
              <div v-else class="shortcut-recovery" data-testid="recent-application-recovery">
                <p class="muted">此记录缺少医院或环境定位信息，请从目录重新选择。</p>
                <div class="form-actions">
                  <button
                    class="secondary-button"
                    type="button"
                    data-testid="recent-application-directory"
                    @click="directorySearch?.focus()"
                  >
                    在目录中查找
                  </button>
                  <button
                    class="secondary-button"
                    type="button"
                    data-testid="recent-application-history"
                    @click="navigate({ name: 'sessions', showHistory: true })"
                  >
                    查看本人会话历史
                  </button>
                </div>
              </div>
            </li>
          </ul>
          <p
            v-if="(section.key === 'current' ? shortcuts.current.items : recentApplications).length === 0"
            class="muted"
          >
            {{ section.empty }}
          </p>
        </template>
      </section>
    </div>

    <form class="toolbar" @submit.prevent="search">
      <label class="search-field">
        <span>搜索医院名称</span>
        <input
          ref="directorySearch"
          v-model="query"
          :disabled="pageLoading"
          type="search"
          placeholder="输入关键词"
          maxlength="128"
        />
      </label>
      <label v-if="user.role === 'ADMIN'" class="filter-field">
        <span>远程接入状态</span>
        <select
          v-model="selectedStatus"
          :disabled="pageLoading"
          @change="search"
        >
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
      <button class="primary-button" type="submit" :disabled="pageLoading">
        {{ pageLoading ? '搜索中…' : '搜索' }}
      </button>
      <button
        class="secondary-button"
        type="button"
        :disabled="pageLoading"
        data-testid="refresh-directory"
        @click="refreshDirectory"
      >
        {{ pageLoading ? '刷新中…' : '刷新状态' }}
      </button>
    </form>

    <p
      v-if="freshness || freshnessIsStale"
      class="source-state freshness-status"
    >
      最近成功刷新：{{
        formatDate(freshness?.last_successful_refresh_at ?? null)
      }}； 服务端数据时间：{{ formatDate(freshness?.data_updated_at ?? null) }}
      <span v-if="freshnessIsStale" class="form-error">
        状态可能陈旧，请点击“刷新状态”重试。
      </span>
    </p>

    <div v-if="pageError" class="notice error-notice" role="alert">
      <span>{{ pageError }}</span>
      <button
        class="secondary-button"
        type="button"
        :disabled="pageLoading"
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
      :action-label="query || selectedStatus ? '清除条件' : '重新加载'"
      @retry="query || selectedStatus ? clearSearch() : load()"
    />

    <div v-else class="hospital-grid" aria-label="医院搜索结果">
      <article
        v-for="hospital in hospitals"
        :key="hospital.id"
        class="hospital-card"
      >
        <div class="directory-identity">
          <svg class="directory-icon" viewBox="0 0 24 24" aria-hidden="true">
            <path
              d="M5 21V6.8L12 3l7 3.8V21M8.5 21v-4h7v4M9 9h.1m2.9 0h.1m2.9 0h.1M9 12h.1m2.9 0h.1m2.9 0h.1"
            />
          </svg>
          <div>
            <h2>{{ hospital.name }}</h2>
            <span class="directory-id">
              医院 ID · {{ hospital.external_hospital_id }}
            </span>
          </div>
        </div>
        <div class="directory-status">
          <span
            :class="[
              'status-pill',
              `status-${hospital.remote_status.toLowerCase()}`,
            ]"
          >
            {{ statusLabel(hospital.remote_status) }}
          </span>
          <span class="status-code">{{ hospital.remote_status }}</span>
        </div>
        <div class="directory-sync">
          <span>最近同步</span>
          <strong>{{ formatDate(hospital.last_synced_at) }}</strong>
          <small>{{ hospital.enabled ? '主数据启用' : '主数据停用' }}</small>
        </div>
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

<style scoped>
.shortcut-panels {
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(min(100%, 20rem), 1fr));
  gap: 1rem;
  margin-block: 1rem;
}

.shortcut-panel {
  padding: 1rem;
  border: 1px solid var(--border, #d4e1e6);
  border-radius: 0.75rem;
  background: var(--surface, #fff);
}

.shortcut-panel h2 {
  margin-block: 0 0.625rem;
  font-size: 1rem;
}

.shortcut-list {
  padding: 0;
  margin: 0;
  list-style: none;
}

.shortcut-item {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  justify-content: space-between;
  gap: 0.5rem;
  padding-block: 0.5rem;
}

.shortcut-item p {
  margin-block: 0.2rem 0;
}

.shortcut-recovery {
  flex-basis: 100%;
}
</style>
