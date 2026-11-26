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
import {
  favoriteHospitalLimit,
  readFavoriteHospitals,
  writeFavoriteHospitals,
} from '@/favoriteHospitals'
import { createBoundedPolling } from '@/freshnessPolling'
import { navigate } from '@/router'

import HospitalDirectoryActions from './HospitalDirectoryActions.vue'
import StatePanel from './StatePanel.vue'

const props = defineProps<{
  api: PlatformApi
  user: CurrentUser
}>()

const canUsePersonalShortcuts = computed(
  () => props.user.role === 'OPERATOR' && props.user.status === 'ACTIVE',
)
const directorySearch = ref<HTMLInputElement | null>(null)

type DirectoryLayout = 'table' | 'cards'
const layout = ref<DirectoryLayout>('table')
const layoutPreferenceKey = computed(() => props.user.role === 'ADMIN'
  ? `remote-ops:hospital-directory-layout:${props.user.id}`
  : null)
watch(layoutPreferenceKey, (key) => {
  layout.value = 'table'
  if (!key) return
  try {
    if (window.localStorage.getItem(key) === 'cards') layout.value = 'cards'
  } catch {
    // The default layout also works when browser storage is unavailable.
  }
}, { immediate: true })

function changeLayout(next: DirectoryLayout): void {
  const key = layoutPreferenceKey.value
  if (!key) return
  layout.value = next
  try {
    window.localStorage.setItem(key, next)
  } catch {
    // Keep the selection for this visit if it cannot be persisted.
  }
}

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
    !lease.hospital_access_revoked &&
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

function hasRequestTarget(
  lease: WorkspaceLease,
): lease is WorkspaceLease & { hospital_id: string; remote_environment_id: string } {
  return (
    !lease.hospital_access_revoked &&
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

const pageSizes = [20, 50, 100] as const
type PageSize = (typeof pageSizes)[number]
type DirectoryPage = {
  query: string
  status: DirectoryRemoteStatus | ''
  limit: PageSize
  offset: number
}
const maxOffset = 100_000
const firstPage: DirectoryPage = { query: '', status: '', limit: 20, offset: 0 }
const applied = ref<DirectoryPage>(firstPage)
const jumpInput = ref<number | string>('')
const pageNumber = computed(() => Math.floor(applied.value.offset / applied.value.limit) + 1)
const totalPages = computed(() => Math.max(1, Math.ceil(total.value / applied.value.limit)))
const lastSelectablePage = computed(() =>
  Math.min(totalPages.value, Math.floor(maxOffset / applied.value.limit) + 1),
)
const scope = ref<'all' | 'favorites'>('all')
const favoriteIds = ref<string[]>([])
const favoriteNotice = ref('')
const favoriteReadFailed = ref(false)
const query = ref('')
const selectedStatus = ref<DirectoryRemoteStatus | ''>('')
let lastRequest = { page: firstPage, push: false }
const hospitals = ref<Hospital[]>([])
const state = ref<'loading' | 'ready' | 'error' | 'forbidden'>('loading')
const errorMessage = ref('')
const total = ref(0)
const pageLoading = ref(false)
const pageError = ref('')
const pageNotice = ref('')
const freshness = ref<ApiFreshness | null>(null)
const freshnessReceivedAt = ref<number | null>(null)
let directoryRequest: AbortController | null = null
let mounted = false

const statusLabels: Record<DirectoryRemoteStatus, string> = {
  UNCONFIGURED: '未接入',
  CONFIGURING: '配置中',
  ENABLED: '已接入',
  PAUSED: '已暂停',
}

function parsePageSize(value: string | null): PageSize {
  return pageSizes.find((size) => String(size) === value) ?? 20
}

function readUrlState(): void {
  if (typeof window === 'undefined') return
  const params = new URLSearchParams(window.location.search)
  scope.value = params.get('view') === 'favorites' ? 'favorites' : 'all'
  query.value = params.get('q') ?? ''
  const status = params.get('remote_status') as DirectoryRemoteStatus | null
  selectedStatus.value =
    props.user.role === 'ADMIN' && status && Object.hasOwn(statusLabels, status) ? status : ''
  const limit = parsePageSize(params.get('limit'))
  const rawOffset = params.get('offset') ?? '0'
  const parsedOffset = /^\d+$/.test(rawOffset) ? Number(rawOffset) : 0
  applied.value = {
    query: query.value.trim(),
    status: selectedStatus.value,
    limit,
    offset: parsedOffset <= maxOffset ? Math.floor(parsedOffset / limit) * limit : 0,
  }
}

function writeUrlState(page: DirectoryPage, push: boolean): void {
  if (typeof window === 'undefined' || window.location.pathname !== '/') return
  const params = new URLSearchParams()
  if (scope.value === 'favorites') params.set('view', 'favorites')
  if (page.query) params.set('q', page.query)
  if (props.user.role === 'ADMIN' && page.status) params.set('remote_status', page.status)
  if (page.offset > 0) params.set('offset', String(page.offset))
  if (page.limit !== firstPage.limit) params.set('limit', String(page.limit))
  const search = params.toString()
  const target = search ? `?${search}` : ''
  if (window.location.search !== target) {
    window.history[push ? 'pushState' : 'replaceState']({}, '', `/${target}`)
  }
}

function formatDate(value: string | null): string {
  return value ? formatApiDateTime(value) : '暂无记录'
}

function statusLabel(status: DirectoryRemoteStatus): string {
  return statusLabels[status]
}

function clearDirectoryResults(): void {
  hospitals.value = []
  total.value = 0
  freshness.value = null
  freshnessReceivedAt.value = null
  errorMessage.value = ''
  pageError.value = ''
  pageNotice.value = ''
  state.value = 'loading'
}

function restoreFavorites(): void {
  favoriteNotice.value = ''
  favoriteReadFailed.value = false
  try {
    favoriteIds.value = readFavoriteHospitals(props.user.id)
  } catch {
    favoriteIds.value = []
    favoriteReadFailed.value = true
    favoriteNotice.value = '当前浏览器无法读取收藏，仍可使用全部医院。'
  }
}

function changeScope(next: 'all' | 'favorites'): void {
  if (scope.value === next) return
  scope.value = next
  clearDirectoryResults()
  void load({ ...applied.value, offset: 0 }, true, true)
}

function toggleFavorite(hospitalId: string): void {
  favoriteNotice.value = ''
  const remove = favoriteIds.value.includes(hospitalId)
  try {
    const stored = readFavoriteHospitals(props.user.id)
    if (!remove && !stored.includes(hospitalId) && stored.length >= favoriteHospitalLimit) {
      favoriteNotice.value = `最多收藏 ${favoriteHospitalLimit} 家医院，请先取消一项收藏。`
      return
    }
    const next = remove
      ? stored.filter((id) => id !== hospitalId)
      : [...new Set([...stored, hospitalId])]
    writeFavoriteHospitals(props.user.id, next)
    favoriteIds.value = next
    favoriteReadFailed.value = false
  } catch {
    favoriteNotice.value = '收藏未保存。请检查浏览器站点存储后重试。'
    return
  }
  if (scope.value === 'favorites') {
    hospitals.value = hospitals.value.filter((hospital) => favoriteIds.value.includes(hospital.id))
    void load(applied.value, false, true)
  }
}

async function load(
  page = applied.value,
  push = false,
  allowConcurrent = false,
): Promise<boolean> {
  if (pageLoading.value && !allowConcurrent) return false
  directoryRequest?.abort()
  const request = new AbortController()
  directoryRequest = request
  const { id, role, status } = props.user
  const api = props.api
  const view = scope.value
  const isCurrent = () =>
    mounted &&
    directoryRequest === request &&
    props.user.id === id &&
    props.user.role === role &&
    props.user.status === status &&
    props.api === api &&
    scope.value === view
  lastRequest = { page, push }
  if (!hospitals.value.length) state.value = 'loading'
  pageLoading.value = true
  pageError.value = ''
  pageNotice.value = ''
  try {
    if (view === 'favorites' && favoriteIds.value.length === 0) {
      clearDirectoryResults()
      applied.value = { ...page, offset: 0 }
      writeUrlState(applied.value, push)
      state.value = 'ready'
      return true
    }
    const result = await api.listHospitals(
      {
        q: page.query || undefined,
        remoteStatus: role === 'ADMIN' ? page.status || undefined : undefined,
        offset: page.offset,
        limit: page.limit,
        ...(view === 'favorites' ? { hospitalIds: [...favoriteIds.value] } : {}),
      },
      request.signal,
    )
    if (!isCurrent()) return false
    if (page.offset > 0 && !result.items.length && result.total > 0) {
      // The server invalidated this page. Discard its rows before requesting a successor.
      clearDirectoryResults()
      const lastOffset = Math.floor((result.total - 1) / page.limit) * page.limit
      const offset = lastOffset < page.offset ? lastOffset : 0
      return await load({ ...page, offset }, push, true)
    }
    applied.value = result.total === 0 ? { ...page, offset: 0 } : page
    hospitals.value = result.items
    total.value = result.total
    freshness.value = result.freshness ?? null
    freshnessReceivedAt.value = freshness.value ? Date.now() : null
    state.value = 'ready'
    jumpInput.value = ''
    writeUrlState(applied.value, push)
    return true
  } catch (error) {
    if (!isCurrent()) return false
    if (isPermissionError(error)) {
      clearDirectoryResults()
      state.value = 'forbidden'
    } else if (hospitals.value.length) {
      pageError.value = safeErrorMessage(error, '医院目录加载失败')
      state.value = 'ready'
    } else {
      state.value = 'error'
      errorMessage.value = safeErrorMessage(error, '医院目录加载失败')
    }
    return false
  } finally {
    if (isCurrent()) {
      directoryRequest = null
      pageLoading.value = false
      polling.reschedule()
    }
  }
}

function retryPage(): void {
  void load(lastRequest.page, lastRequest.push)
}

const hasDirectoryTransition = computed(() =>
  hospitals.value.some((hospital) => hospital.remote_status === 'CONFIGURING'),
)

const polling = createBoundedPolling({
  isActive: () => hasDirectoryTransition.value && !pageLoading.value,
  intervalMs: () => 5_000,
  refresh: async () => load(),
})

const freshnessIsStale = computed(() => {
  if (polling.stale.value) return true
  const age = freshnessAgeMs(freshness.value, freshnessReceivedAt.value)
  return Boolean(age !== null && age > 10_000)
})

function search() {
  void load({
    query: query.value.trim(), status: selectedStatus.value, offset: 0, limit: applied.value.limit,
  }, true)
}

function goToPage(number: number) {
  if (!Number.isInteger(number) || number < 1 || number > lastSelectablePage.value) {
    pageNotice.value = `请输入 1 至 ${lastSelectablePage.value} 之间的整数页码。`
    return
  }
  if (number !== pageNumber.value) {
    void load({ ...applied.value, offset: (number - 1) * applied.value.limit }, true)
  }
}

function changePageSize(event: Event) {
  const select = event.target as HTMLSelectElement
  const limit = parsePageSize(select.value)
  select.value = String(applied.value.limit)
  void load({ ...applied.value, limit, offset: 0 }, true)
}

function clearSearch(): void {
  if (pageLoading.value) return
  query.value = ''
  selectedStatus.value = ''
  search()
}

function handlePopState() {
  if (window.location.pathname !== '/') return
  readUrlState()
  clearDirectoryResults()
  void load(applied.value, false, true)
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
  restoreFavorites()
  void polling.refreshManually()
}

watch(() => [props.api, props.user.id, canUsePersonalShortcuts.value], loadPersonalShortcuts)
watch(
  () => [props.api, props.user.id, props.user.role, props.user.status] as const,
  (_current, previous) => {
    if (!mounted) return
    if (props.user.id !== previous[1]) {
      query.value = ''
      selectedStatus.value = ''
      applied.value = firstPage
      writeUrlState(firstPage, false)
    }
    restoreFavorites()
    clearDirectoryResults()
    void load(applied.value, false, true)
  },
)

onMounted(() => {
  mounted = true
  loadPersonalShortcuts()
  restoreFavorites()
  readUrlState()
  polling.start()
  void load()
  window.addEventListener('popstate', handlePopState)
})
onBeforeUnmount(() => {
  mounted = false
  directoryRequest?.abort()
  directoryRequest = null
  polling.stop()
  window.removeEventListener('popstate', handlePopState)
})
</script>

<template>
  <section class="content-section" aria-labelledby="directory-title">
    <div class="section-heading directory-heading">
      <div>
        <p class="eyebrow">医院目录</p>
        <h1 id="directory-title">选择远程运维医院</h1>
        <p class="muted">
          目录与可见性由服务端决定，页面不复制或改写远程接入规则。
        </p>
      </div>
      <div v-if="user.role === 'ADMIN'" class="layout-options" role="group" aria-label="目录显示方式">
        <button
          class="secondary-button compact-button"
          type="button"
          :aria-pressed="layout === 'table'"
          @click="changeLayout('table')"
        >
          表格
        </button>
        <button
          class="secondary-button compact-button"
          type="button"
          :aria-pressed="layout === 'cards'"
          @click="changeLayout('cards')"
        >
          卡片
        </button>
      </div>
      <span v-else class="role-note">运维人员视图</span>
    </div>

    <div class="directory-scope" role="group" aria-label="医院目录范围">
      <button
        type="button"
        :class="scope === 'all' ? 'primary-button' : 'secondary-button'"
        :aria-pressed="scope === 'all'"
        data-testid="all-hospitals-tab"
        @click="changeScope('all')"
      >
        全部医院
      </button>
      <button
        type="button"
        :class="scope === 'favorites' ? 'primary-button' : 'secondary-button'"
        :aria-pressed="scope === 'favorites'"
        data-testid="favorite-hospitals-tab"
        @click="changeScope('favorites')"
      >
        常用医院
      </button>
    </div>
    <p v-if="favoriteNotice" class="notice" role="status">{{ favoriteNotice }}</p>

    <form class="toolbar directory-toolbar" @submit.prevent="search">
      <label class="search-field control-field">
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
      <label v-if="user.role === 'ADMIN'" class="filter-field control-field">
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
      <div class="filter-actions">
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
      </div>
    </form>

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
                class="secondary-button compact-button"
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

    <p
      v-if="state === 'ready' && (freshness || freshnessIsStale)"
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
        @click="retryPage"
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
      @retry="retryPage"
    />
    <StatePanel
      v-else-if="state === 'error'"
      title="医院目录加载失败"
      :message="errorMessage"
      action-label="重试"
      @retry="retryPage"
    />
    <StatePanel
      v-else-if="scope === 'favorites' && favoriteReadFailed"
      title="收藏暂不可用"
      action-label="查看全部医院"
      @retry="changeScope('all')"
    />
    <StatePanel
      v-else-if="scope === 'favorites' && favoriteIds.length === 0"
      title="暂无收藏医院"
      message="可在全部医院中收藏常用医院。"
      action-label="查看全部医院"
      @retry="changeScope('all')"
    />
    <StatePanel
      v-else-if="hospitals.length === 0"
      title="没有匹配的医院"
      :message="scope === 'favorites' ? '可调整搜索条件，或到全部医院查看当前可访问的医院。' : '请调整搜索条件，或等待管理员完成远程环境配置。'"
      :action-label="query || selectedStatus ? '清除条件' : '重新加载'"
      @retry="query || selectedStatus ? clearSearch() : load()"
    />

    <div v-else-if="user.role === 'ADMIN' && layout === 'table'" class="table-wrap">
      <table class="directory-table" aria-label="医院搜索结果">
        <thead>
          <tr>
            <th scope="col">医院名称及编号</th>
            <th scope="col">接入状态</th>
            <th scope="col">主数据</th>
            <th scope="col">最近同步</th>
            <th scope="col">操作</th>
          </tr>
        </thead>
        <tbody>
          <tr v-for="hospital in hospitals" :key="hospital.id">
            <th scope="row" class="hospital-name">
              {{ hospital.name }}
              <span class="directory-id">{{ hospital.external_hospital_id }}</span>
            </th>
            <td>
              <span :class="['status-pill', `status-${hospital.remote_status.toLowerCase()}`]">
                {{ statusLabel(hospital.remote_status) }}
              </span>
            </td>
            <td>{{ hospital.enabled ? '启用' : '停用' }}</td>
            <td>{{ formatDate(hospital.last_synced_at) }}</td>
            <td>
              <HospitalDirectoryActions
                class="table-actions"
                :hospital="hospital"
                :favorite="favoriteIds.includes(hospital.id)"
                :admin="true"
                @favorite="toggleFavorite"
              />
            </td>
          </tr>
        </tbody>
      </table>
    </div>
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
        <HospitalDirectoryActions
          class="directory-actions"
          :hospital="hospital"
          :favorite="favoriteIds.includes(hospital.id)"
          :admin="user.role === 'ADMIN'"
          @favorite="toggleFavorite"
        />
      </article>
    </div>

    <nav
      v-if="state === 'ready' && hospitals.length > 0"
      class="pagination directory-pagination"
      aria-label="医院目录分页"
    >
      <span>
        第 {{ pageNumber }} / {{ totalPages }} 页， 共
        {{ total }} 条
      </span>
      <div>
        <button
          class="secondary-button"
          type="button"
          :disabled="pageNumber <= 1 || pageLoading"
          @click="goToPage(pageNumber - 1)"
        >
          上一页
        </button>
        <button
          class="secondary-button"
          type="button"
          :disabled="pageNumber >= lastSelectablePage || pageLoading"
          @click="goToPage(pageNumber + 1)"
        >
          下一页
        </button>
      </div>
      <label>
        每页
        <select
          aria-label="每页条数"
          :value="applied.limit"
          :disabled="pageLoading"
          @change="changePageSize"
        >
          <option v-for="size in pageSizes" :key="size" :value="size">{{ size }} 条</option>
        </select>
      </label>
      <form @submit.prevent="goToPage(Number(jumpInput))">
        <label>
          跳至
          <input
            v-model="jumpInput"
            aria-label="目标页码"
            type="number"
            inputmode="numeric"
            min="1"
            :max="lastSelectablePage"
            required
            :disabled="pageLoading"
          />
          页
        </label>
        <button class="secondary-button" type="submit" :disabled="pageLoading">跳转</button>
      </form>
    </nav>
  </section>
</template>

<style scoped>
.directory-pagination {
  flex-wrap: wrap;
  justify-content: flex-start;
  gap: 0.75rem;
}
.directory-pagination form,
.directory-pagination label {
  display: inline-flex;
  align-items: center;
  gap: 0.375rem;
}
.directory-pagination input {
  width: 5rem;
}
.directory-pagination select {
  width: auto;
}
.directory-heading {
  margin-bottom: 0.875rem;
}
.directory-scope {
  display: flex;
  flex-wrap: wrap;
  gap: 0.5rem;
  margin-bottom: 0.625rem;
}
.directory-toolbar {
  margin-bottom: 0.75rem;
}

.directory-actions {
  display: grid;
  gap: 0.375rem;
}

.layout-options {
  display: flex;
  gap: 0.25rem;
}
.layout-options button[aria-pressed='true'] {
  border-color: var(--fe-brand);
  color: var(--fe-brand-strong);
  background-color: var(--fe-surface-soft);
}
.directory-table :is(td, th) {
  padding-block: 0.45rem;
}
.directory-table .hospital-name {
  min-width: 8rem;
  max-width: 24rem;
  white-space: normal;
  overflow-wrap: anywhere;
  background-color: transparent;
  font-size: inherit;
}
.directory-table .directory-id {
  display: block;
  font-weight: normal;
}

@media (max-width: 900px) {
  .directory-actions {
    grid-area: action;
  }
}

@media (max-width: 760px) {
  .directory-actions {
    grid-area: auto;
    grid-column: 1 / -1;
    grid-template-columns: repeat(2, minmax(0, 1fr));
  }
}

.shortcut-panels {
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(min(100%, 20rem), 1fr));
  gap: 0.625rem;
  margin-block: 0.75rem;
}

.shortcut-panel {
  padding: 0.625rem 0.875rem;
  border: 1px solid var(--fe-border);
  border-radius: var(--fe-radius);
  background: var(--fe-surface);
}

.shortcut-panel h2 {
  margin: 0 0 0.25rem;
  font-size: 0.875rem;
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
  padding-block: 0.25rem;
  font-size: 0.875rem;
}

.shortcut-item + .shortcut-item {
  border-top: 1px solid var(--fe-border);
}

.shortcut-item > div:first-child {
  min-width: 0;
  flex: 1 1 10rem;
  overflow-wrap: anywhere;
}

.shortcut-item p,
.shortcut-panel > .muted {
  margin-block: 0;
  font-size: 0.8125rem;
}

.shortcut-recovery {
  flex-basis: 100%;
}
</style>
