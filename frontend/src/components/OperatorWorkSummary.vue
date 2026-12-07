<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, reactive, watch } from 'vue'

import {
  type CurrentUser,
  type PlatformApi,
  type WorkspaceLease,
  safeErrorMessage,
} from '@/api/platform'
import { formatApiDateTime } from '@/dateTime'
import { leaseStatusLabel } from '@/leaseStatusLabels'
import { navigate, routePath, type Route } from '@/router'

const props = defineProps<{
  api: Pick<PlatformApi, 'listMyLeases'>
  user: CurrentUser
}>()

const canUsePersonalShortcuts = computed(
  () => props.user.role === 'OPERATOR' && props.user.status === 'ACTIVE' &&
    !props.user.access_pending && !props.user.password_change_required,
)
let mounted = false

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
const currentLeaseStatuses = new Set(['LEASED', 'IN_USE', 'DISCONNECTED', 'RELEASING', 'UNKNOWN'])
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
    : leaseStatusLabel(lease.status)
}

const recentApplications = computed(() => {
  const seen = new Set(
    [...shortcuts.current.items, ...shortcuts.recent.items]
      .filter((lease) => currentLeaseStatuses.has(lease.status))
      .map((lease) => lease.remote_environment_id),
  )
  const result: WorkspaceLease[] = []
  for (const lease of shortcuts.recent.items) {
    if (!terminalLeaseStatuses.has(lease.status) || !hasRequestTarget(lease)) continue
    const environmentId = lease.remote_environment_id
    if (seen.has(environmentId)) continue
    seen.add(environmentId)
    result.push(lease)
    if (result.length === 4) break
  }
  return result
})

const hasUnavailableApplications = computed(() =>
  shortcuts.recent.items.some((lease) =>
    terminalLeaseStatuses.has(lease.status) && !hasRequestTarget(lease),
  ),
)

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
        (!current || currentLeaseStatuses.has(lease.status)),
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

function shortcutRoute(kind: ShortcutKind, lease: WorkspaceLease): Route | undefined {
  if (!canUsePersonalShortcuts.value || lease.user_id !== props.user.id) return undefined
  if (kind === 'current') {
    return { name: 'sessions', initialLeaseId: lease.id }
  }
  if (hasRequestTarget(lease)) {
    return {
      name: 'hospital',
      id: lease.hospital_id,
      initialEnvironmentId: lease.remote_environment_id,
    }
  }
  return undefined
}

function shortcutHref(kind: ShortcutKind, lease: WorkspaceLease): string | undefined {
  const route = shortcutRoute(kind, lease)
  return route && routePath(route)
}

function openShortcut(kind: ShortcutKind, lease: WorkspaceLease): void {
  const route = shortcutRoute(kind, lease)
  if (route) navigate(route)
}

function sectionRoute(kind: ShortcutKind): Route {
  return kind === 'recent' ? { name: 'sessions', showHistory: true } : { name: 'sessions' }
}

function resetShortcuts(): void {
  for (const { key } of shortcutSections) {
    shortcutRequests[key] += 1
    shortcuts[key] = emptyShortcut()
    if (mounted) void loadShortcut(key)
  }
}

watch(() => [props.api, props.user.id, canUsePersonalShortcuts.value], resetShortcuts)
onMounted(() => {
  mounted = true
  resetShortcuts()
})
onBeforeUnmount(() => {
  mounted = false
})
</script>

<template>
  <div v-if="canUsePersonalShortcuts" class="shortcut-panels">
    <section
      v-for="section in shortcutSections"
      :key="section.key"
      class="shortcut-panel"
      :aria-labelledby="'shortcut-' + section.key"
    >
      <header class="shortcut-heading">
        <h2 :id="'shortcut-' + section.key">{{ section.title }}</h2>
        <a
          :href="routePath(sectionRoute(section.key))"
          class="text-button"
          data-testid="shortcut-section-link"
          @click.left.exact.prevent="navigate(sectionRoute(section.key))"
        >
          {{ section.key === 'current' ? '我的会话' : '申请历史' }}
        </a>
      </header>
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
            v-for="lease in section.key === 'current' ? shortcuts.current.items.slice(0, 4) : recentApplications"
            :key="lease.id"
            class="shortcut-item"
          >
            <div>
              <strong>{{ lease.hospital_name || '医院信息待确认' }} · {{ lease.environment_name || '远程环境' }}</strong>
              <p class="muted">
                {{ section.key === 'current' ? currentLeaseLabel(lease) : formatApiDateTime(lease.started_at) }}
              </p>
            </div>
            <a
              class="secondary-button compact-button"
              :href="shortcutHref(section.key, lease)"
              @click.left.exact.prevent="openShortcut(section.key, lease)"
            >
              {{ section.key === 'recent' ? '再次申请' : canContinue(lease) ? '继续工作' : '查看会话' }}
            </a>
          </li>
        </ul>
        <p
          v-if="(section.key === 'current' ? shortcuts.current.items : recentApplications).length === 0"
          class="muted"
        >
          {{ section.empty }}
        </p>
        <div
          v-if="section.key === 'recent' && hasUnavailableApplications"
          class="shortcut-recovery"
          data-testid="recent-application-recovery"
        >
          <p class="muted">部分历史申请无法定位，可在医院目录重新查找。</p>
          <a
            :href="routePath({ name: 'directory' })"
            class="text-button"
            data-testid="recent-application-directory"
            @click.left.exact.prevent="navigate({ name: 'directory' })"
          >
            打开医院目录
          </a>
        </div>
      </template>
    </section>
  </div>
</template>

<style scoped>
.shortcut-panels {
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(min(100%, 20rem), 1fr));
  align-items: start;
  gap: 1rem;
}

.shortcut-panel {
  min-width: 0;
  padding: 0.875rem 1rem;
  border: 1px solid var(--fe-border);
  border-radius: var(--fe-radius);
  background: var(--fe-surface);
}

.shortcut-heading {
  display: flex;
  align-items: center;
  justify-content: space-between;
  flex-wrap: wrap;
  gap: 0.5rem;
  margin-bottom: 0.375rem;
}

.shortcut-heading h2 {
  margin: 0;
  font-size: 1rem;
}

.text-button {
  border: 0;
  padding: 0.25rem 0;
  background: none;
  color: var(--fe-brand-strong);
  font: inherit;
  font-size: 0.8125rem;
  text-align: start;
  cursor: pointer;
}

.text-button:hover {
  text-decoration: underline;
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
  padding-block: 0.625rem;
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
  padding-top: 0.625rem;
  border-top: 1px solid var(--fe-border);
}
</style>
