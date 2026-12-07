<script setup lang="ts">
/* eslint-disable vue/html-self-closing */
import { computed, onBeforeUnmount, onMounted, ref, watch } from 'vue'

import {
  type ApiFreshness,
  type CurrentUser,
  type DirectoryRemoteStatus,
  type Hospital,
  type PlatformApi,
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
import { navigate, routePath } from '@/router'
import { statusTone } from '@/statusTone'

import AccessPagination from './AccessPagination.vue'
import HospitalDirectoryActions from './HospitalDirectoryActions.vue'
import PageRefresh from './PageRefresh.vue'
import StatePanel from './StatePanel.vue'

const props = defineProps<{
  api: PlatformApi
  user: CurrentUser
}>()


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
const pageNumber = computed(() => Math.floor(applied.value.offset / applied.value.limit) + 1)
const totalPages = computed(() => Math.max(1, Math.ceil(total.value / applied.value.limit)))
const scope = ref<'all' | 'favorites'>('all')
const favoriteIds = ref<string[]>([])
const favoriteNotice = ref('')
const favoriteReadFailed = ref(false)
const query = ref('')
const selectedStatus = ref<DirectoryRemoteStatus | ''>('')
let lastRequest = { page: firstPage, push: false }
const hospitals = ref<Hospital[]>([])
const duplicateNames = computed(() => {
  const seen = new Set<string>()
  const duplicates = new Set<string>()
  for (const { name } of hospitals.value) {
    if (seen.has(name)) duplicates.add(name)
    seen.add(name)
  }
  return duplicates
})
const state = ref<'loading' | 'ready' | 'error' | 'forbidden'>('loading')
const errorMessage = ref('')
const total = ref(0)
const pageLoading = ref(false)
const backgroundRefreshing = ref(false)
const manuallyRefreshing = ref(false)
const pageError = ref('')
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
  background = false,
): Promise<boolean | null> {
  if (background && directoryRequest && !allowConcurrent) return null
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
  pageLoading.value = !background
  backgroundRefreshing.value = background
  pageError.value = ''
  try {
    if (view === 'favorites' && favoriteIds.value.length === 0) {
      clearDirectoryResults()
      applied.value = { ...page, offset: 0 }
      writeUrlState(applied.value, push)
      state.value = 'ready'
      if (!background) polling.markFresh()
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
    if (!isCurrent()) return background ? null : false
    if (page.offset > 0 && !result.items.length && result.total > 0) {
      // The server invalidated this page. Discard its rows before requesting a successor.
      clearDirectoryResults()
      const lastOffset = Math.floor((result.total - 1) / page.limit) * page.limit
      const offset = lastOffset < page.offset ? lastOffset : 0
      return await load({ ...page, offset }, push, true, background)
    }
    applied.value = result.total === 0 ? { ...page, offset: 0 } : page
    hospitals.value = result.items
    total.value = result.total
    freshness.value = result.freshness ?? null
    freshnessReceivedAt.value = freshness.value ? Date.now() : null
    state.value = 'ready'
    if (!background) polling.markFresh()
    writeUrlState(applied.value, push)
    return true
  } catch (error) {
    if (!isCurrent()) return background ? null : false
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
      backgroundRefreshing.value = false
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
  refresh: async (source) => load(applied.value, false, false, source !== 'manual'),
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

function goToOffset(offset: number) {
  if (!Number.isInteger(offset) || offset < 0 || offset > maxOffset || offset >= total.value ||
      offset % applied.value.limit !== 0 || offset === applied.value.offset) return
  void load({ ...applied.value, offset }, true)
}

function changePageSize(limit: number) {
  if ((limit !== 20 && limit !== 50 && limit !== 100) || limit === applied.value.limit) return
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

async function refreshDirectory(): Promise<void> {
  if (pageLoading.value || backgroundRefreshing.value || manuallyRefreshing.value) return
  restoreFavorites()
  manuallyRefreshing.value = true
  try {
    await polling.refreshManually()
  } finally {
    manuallyRefreshing.value = false
  }
}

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
  <section class="content-section hospital-directory" aria-labelledby="directory-title">
    <div class="section-heading directory-heading">
      <div class="directory-heading-copy">
        <h1 id="directory-title">医院目录</h1>
        <div class="directory-summary">
          <span v-if="state === 'ready' && !(scope === 'favorites' && favoriteReadFailed)" class="muted">
            共 {{ total }} 家{{ scope === 'favorites' ? '常用医院' : applied.query || applied.status ? '匹配的医院' : '可访问医院' }}
          </span>
          <PageRefresh
            :freshness="freshness"
            :received-at="freshnessReceivedAt"
            :stale="state === 'ready' && freshnessIsStale"
            :refreshing="manuallyRefreshing || backgroundRefreshing"
            :disabled="pageLoading || backgroundRefreshing"
            :show-data-time="user.role === 'ADMIN'"
            button-test-id="refresh-directory"
            @refresh="refreshDirectory"
          />
        </div>
      </div>
      <div v-if="user.role === 'ADMIN'" class="layout-options segmented-control" role="group" aria-label="目录显示方式">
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
    </div>

    <p v-if="favoriteNotice" class="notice" role="status">{{ favoriteNotice }}</p>

    <form class="toolbar directory-toolbar" @submit.prevent="search">
      <div class="directory-scope segmented-control" role="group" aria-label="医院目录范围">
        <button
          type="button"
          class="secondary-button"
          :aria-pressed="scope === 'all'"
          data-testid="all-hospitals-tab"
          @click="changeScope('all')"
        >
          全部医院
        </button>
        <button
          type="button"
          class="secondary-button"
          :aria-pressed="scope === 'favorites'"
          data-testid="favorite-hospitals-tab"
          @click="changeScope('favorites')"
        >
          常用医院
        </button>
      </div>
      <label class="search-field control-field">
        <svg class="directory-search-icon" viewBox="0 0 24 24" aria-hidden="true">
          <circle cx="11" cy="11" r="6" />
          <path d="m16 16 4 4" />
        </svg>
        <input
          v-model="query"
          type="search"
          aria-label="搜索医院名称"
          placeholder="搜索医院名称"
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
      </div>
    </form>

    <p v-if="backgroundRefreshing" class="source-state directory-refresh-status" role="status">正在更新医院状态…</p>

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
    <StatePanel
      v-if="state === 'loading'"
      title="正在加载医院目录"
      message="正在读取最近同步的目录缓存。"
      loading
    />
    <StatePanel
      v-else-if="state === 'forbidden'"
      title="暂无目录权限"
      message="请联系平台管理员开通医院目录权限。"
      variant="forbidden"
      action-label="重新检查权限"
      @retry="retryPage"
    />
    <StatePanel
      v-else-if="state === 'error'"
      title="医院目录加载失败"
      severity="error"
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
      <table class="directory-table responsive-table" aria-label="医院搜索结果" role="table">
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
            <td data-label="接入状态">
              <span :class="['status-pill', statusTone(hospital.remote_status)]">
                {{ statusLabel(hospital.remote_status) }}
              </span>
            </td>
            <td data-label="主数据">{{ hospital.enabled ? '启用' : '停用' }}</td>
            <td data-label="最近同步" class="table-numeric">{{ formatDate(hospital.last_synced_at) }}</td>
            <td data-label="操作">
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
    <div v-else class="hospital-grid" :class="{ 'short-directory': total <= 6 }" aria-label="医院搜索结果">
      <article
        v-for="hospital in hospitals"
        :key="hospital.id"
        class="hospital-card"
        :class="{ 'operator-card': user.role !== 'ADMIN' }"
      >
        <div class="directory-identity">
          <span class="directory-icon" aria-hidden="true">{{ [...hospital.name.trim()][0] || '院' }}</span>
          <div class="directory-identity-text">
            <h2>
              <a
                class="hospital-card-link"
                :href="routePath({ name: 'hospital', id: hospital.id })"
                @click.left.exact.prevent="navigate({ name: 'hospital', id: hospital.id })"
              >{{ hospital.name }}</a>
            </h2>
            <span v-if="user.role === 'ADMIN' || duplicateNames.has(hospital.name)" class="directory-id">
              医院 ID · {{ hospital.external_hospital_id }}
            </span>
          </div>
        </div>
        <div class="directory-status">
          <span
            :class="[
              'status-pill',
              statusTone(hospital.remote_status),
            ]"
          >
            {{ statusLabel(hospital.remote_status) }}
          </span>
        </div>
        <div v-if="user.role === 'ADMIN'" class="directory-sync">
          <span>最近同步</span>
          <strong>{{ formatDate(hospital.last_synced_at) }}</strong>
          <small>{{ hospital.enabled ? '主数据启用' : '主数据停用' }}</small>
        </div>
        <HospitalDirectoryActions
          class="directory-actions"
          :hospital="hospital"
          :favorite="favoriteIds.includes(hospital.id)"
          :admin="user.role === 'ADMIN'"
          card
          @favorite="toggleFavorite"
        />
      </article>
    </div>

    <AccessPagination
      v-if="state === 'ready' && hospitals.length > 0"
      label="医院目录分页"
      :offset="applied.offset"
      :limit="applied.limit"
      :total="total"
      :disabled="pageLoading"
      :page-sizes="pageSizes"
      numbered
      @update:offset="goToOffset"
      @update:limit="changePageSize"
    >
      <template #summary>第 {{ pageNumber }} / {{ totalPages }} 页</template>
    </AccessPagination>
  </section>
</template>

<style scoped>
.directory-heading {
  flex-wrap: wrap;
  align-items: flex-start;
  margin-bottom: var(--space-4);
}
.directory-heading-copy {
  min-width: 0;
}
.directory-summary {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: var(--space-2) var(--space-3);
  margin-top: var(--space-1);
  font-size: var(--text-sm);
}
.directory-scope {
  display: inline-flex;
  flex-wrap: wrap;
  width: fit-content;
  max-width: 100%;
  flex: 0 0 auto;
  gap: var(--space-1);
}
.directory-toolbar {
  margin-bottom: var(--space-3);
  gap: var(--space-3);
}
.directory-toolbar .search-field {
  position: relative;
  flex: 1 1 13rem;
  max-width: 28rem;
}
.directory-toolbar .search-field > input {
  padding-inline-start: 2.125rem;
}
.directory-search-icon {
  position: absolute;
  top: 50%;
  inset-inline-start: 0.625rem;
  width: 1.125rem;
  height: 1.125rem;
  color: var(--fe-muted);
  transform: translateY(-50%);
  stroke: currentColor;
  stroke-width: 1.75;
  stroke-linecap: round;
  fill: none;
  pointer-events: none;
}

.hospital-directory {
  container-type: inline-size;
}
.hospital-grid {
  gap: var(--space-3);
}
@container (min-width: 36rem) {
  .hospital-grid:not(.short-directory) {
    grid-template-columns: repeat(2, minmax(0, 1fr));
  }
}
@container (min-width: 58rem) {
  .hospital-grid:not(.short-directory) {
    grid-template-columns: repeat(3, minmax(0, 1fr));
  }
}
.hospital-card {
  position: relative;
  grid-template-columns: minmax(0, 1fr) auto;
  grid-template-areas:
    'identity actions'
    'status status'
    'sync sync';
  grid-template-rows: auto;
  align-items: center;
  min-width: 0;
  padding: var(--space-3) var(--space-4);
  gap: var(--space-2) var(--space-3);
  transition: border-color var(--fe-transition), box-shadow var(--fe-transition);
}
.operator-card {
  grid-template-areas:
    'identity actions'
    'status status';
}
.hospital-card:hover {
  border-color: var(--fe-border-strong);
  box-shadow: var(--fe-shadow-hover);
}
@container (min-width: 36rem) {
  .short-directory .hospital-card {
    grid-template-columns: minmax(0, 1fr) auto auto;
    grid-template-areas:
      'identity status actions'
      'sync sync sync';
  }
  .short-directory .operator-card {
    grid-template-areas: 'identity status actions';
  }
}
.directory-identity {
  grid-area: identity;
  min-width: 0;
  align-items: center;
  gap: var(--space-3);
}
.directory-icon {
  display: grid;
  place-items: center;
  width: 2.25rem;
  height: 2.25rem;
  flex: 0 0 2.25rem;
  border-radius: var(--fe-control-radius);
  background: var(--fe-brand-soft);
  color: var(--fe-brand-strong);
  font-size: var(--text-lg);
  font-weight: 600;
}
.directory-identity-text {
  min-width: 0;
}
.directory-identity h2 {
  white-space: normal;
  overflow: visible;
  text-overflow: clip;
  overflow-wrap: anywhere;
  line-height: 1.4;
  font-size: var(--text-lg);
}
.hospital-card h2 {
  margin: 0;
}
.hospital-card-link {
  color: inherit;
  text-decoration: none;
}
.hospital-card-link::after {
  position: absolute;
  inset: 0;
  border-radius: var(--fe-radius);
  content: '';
}
.hospital-card-link:hover {
  color: var(--fe-brand-strong);
}
.hospital-card-link:focus-visible {
  outline: none;
}
.hospital-card-link:focus-visible::after {
  outline: 2px solid var(--fe-brand);
  outline-offset: 2px;
}
.directory-id {
  overflow-wrap: anywhere;
}
.directory-status {
  grid-area: status;
  justify-items: start;
}
.directory-sync {
  grid-area: sync;
  display: flex;
  flex-wrap: wrap;
  gap: var(--space-1) var(--space-2);
}
.directory-actions {
  grid-area: actions;
  position: relative;
  z-index: 1;
  justify-self: end;
  justify-content: end;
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

@container (max-width: 27rem) {
  .directory-toolbar {
    display: grid;
    grid-template-columns: minmax(0, 1fr) auto;
  }
  .directory-scope {
    grid-column: 1 / -1;
  }
  .directory-toolbar .search-field {
    grid-column: 1;
    grid-row: 2;
    max-width: none;
  }
  .directory-toolbar .filter-field {
    grid-column: 1 / -1;
    width: auto;
  }
  .directory-toolbar .filter-actions {
    grid-column: 2;
    grid-row: 2;
  }
}

@container (min-width: 18rem) {
  .short-directory .operator-card {
    grid-template-columns: minmax(0, 1fr) auto auto;
    grid-template-areas: 'identity status actions';
  }
}

@container (max-width: 22rem) {
  .hospital-card:not(.operator-card) {
    grid-template-areas:
      'identity identity'
      'status actions'
      'sync sync';
  }
}

</style>
