<script setup lang="ts">
/* eslint-disable vue/html-indent, vue/html-closing-bracket-newline, vue/html-self-closing */
import { computed, nextTick, ref } from 'vue'

import type { CurrentUser } from '@/api/platform'
import { safeErrorMessage } from '@/api/platform'
import { formatApiDateTime } from '@/dateTime'
import type {
  AdminPlatformApi,
  AdminWorkspaceLease,
  AdminWorkspaceSummary,
} from '@/api/admin'
import StatePanel from './StatePanel.vue'

const props = withDefaults(
  defineProps<{
    api: AdminPlatformApi
    user: CurrentUser
    longOccupancyThresholdSeconds?: number
  }>(),
  { longOccupancyThresholdSeconds: 4 * 60 * 60 },
)

const summary = ref<AdminWorkspaceSummary | null>(null)
const leases = ref<AdminWorkspaceLease[]>([])
const state = ref<'loading' | 'ready' | 'error' | 'forbidden'>('loading')
const errorMessage = ref('')
const selectedLease = ref<AdminWorkspaceLease | null>(null)
const releaseReason = ref('')
const releaseConfirmed = ref(false)
const releaseError = ref('')
const releaseSubmitting = ref(false)
const forceReleaseInFlight = ref(false)
const actionNotice = ref('')
const refreshing = ref(false)
const requestInFlight = ref(false)
const pageSize = 20
const offset = ref(0)
const total = ref(0)
const dialog = ref<HTMLElement | null>(null)
const releaseReasonInput = ref<HTMLTextAreaElement | null>(null)
const dashboardHeading = ref<HTMLElement | null>(null)
let returnFocus: HTMLElement | null = null

const longLeases = computed(() =>
  leases.value.filter(
    (lease) =>
      lease.current_occupancy &&
      lease.occupied_seconds >= props.longOccupancyThresholdSeconds,
  ),
)

function formatDate(value: string | null): string {
  return value ? formatApiDateTime(value) : '暂无'
}

function formatDuration(seconds: number): string {
  const minutes = Math.floor(seconds / 60)
  if (minutes < 60) return `${minutes} 分钟`
  const hours = Math.floor(minutes / 60)
  const remainder = minutes % 60
  return remainder ? `${hours} 小时 ${remainder} 分钟` : `${hours} 小时`
}

function snapshotLabel(
  stateValue: AdminWorkspaceLease['proxmox']['state'],
): string {
  return {
    FRESH: '正常',
    STALE: '已过期',
    MISSING: '未取得',
    ERROR: '失败',
  }[stateValue]
}

async function load(
  requestedOffset = offset.value,
  allowDuringForceRelease = false,
) {
  if (props.user.role !== 'ADMIN') {
    state.value = 'forbidden'
    return
  }
  if (
    requestInFlight.value ||
    (forceReleaseInFlight.value && !allowDuringForceRelease)
  )
    return
  requestInFlight.value = true
  const hasVisibleData = summary.value !== null || leases.value.length > 0
  if (!hasVisibleData) state.value = 'loading'
  else refreshing.value = true
  errorMessage.value = ''
  try {
    const [nextSummary, leasePage] = await Promise.all([
      props.api.getAdminWorkspaceSummary(),
      props.api.listAdminWorkspaceLeases({
        current_only: true,
        offset: requestedOffset,
        limit: pageSize,
      }),
    ])
    summary.value = nextSummary
    leases.value = leasePage.items
    offset.value = leasePage.offset
    total.value = leasePage.total
    state.value = 'ready'
  } catch (error) {
    const message = safeErrorMessage(error, '看板加载失败')
    if (!hasVisibleData) {
      state.value = 'error'
      errorMessage.value = message
    } else {
      actionNotice.value = message
    }
  } finally {
    refreshing.value = false
    requestInFlight.value = false
  }
}

function changePage(delta: number) {
  if (requestInFlight.value || forceReleaseInFlight.value) return
  const next = Math.max(0, offset.value + delta * pageSize)
  if (next >= total.value && total.value > 0) return
  void load(next)
}

async function pollReleasingLease(leaseId: string): Promise<void> {
  for (let attempt = 0; attempt < 5; attempt += 1) {
    const page = await props.api.listAdminWorkspaceLeases({
      current_only: true,
      offset: offset.value,
      limit: pageSize,
    })
    leases.value = page.items
    total.value = page.total
    const current = page.items.find((item) => item.lease_id === leaseId)
    if (!current || current.status !== 'RELEASING') return
    await new Promise((resolve) => window.setTimeout(resolve, 200))
  }
  actionNotice.value =
    '强制释放仍在等待远程桌面断开，请稍后刷新；在完成前不要重复提交。'
}

async function beginForceRelease(lease: AdminWorkspaceLease) {
  if (lease.status === 'RELEASING' || forceReleaseInFlight.value) return
  returnFocus = document.activeElement as HTMLElement | null
  selectedLease.value = lease
  releaseReason.value = ''
  releaseConfirmed.value = false
  releaseError.value = ''
  await nextTick()
  releaseReasonInput.value?.focus()
}

async function cancelForceRelease() {
  if (releaseSubmitting.value) return
  selectedLease.value = null
  await nextTick()
  returnFocus?.focus()
  returnFocus = null
}

function handleDialogKeydown(event: KeyboardEvent) {
  if (event.key === 'Escape') {
    event.preventDefault()
    void cancelForceRelease()
    return
  }
  if (event.key !== 'Tab' || !dialog.value) return
  const controls = Array.from(
    dialog.value.querySelectorAll<HTMLElement>(
      'button:not([disabled]), input:not([disabled]), textarea:not([disabled])',
    ),
  )
  if (!controls.length) return
  const first = controls[0]
  const last = controls[controls.length - 1]
  if (event.shiftKey && document.activeElement === first) {
    event.preventDefault()
    last.focus()
  } else if (!event.shiftKey && document.activeElement === last) {
    event.preventDefault()
    first.focus()
  }
}

async function submitForceRelease() {
  const lease = selectedLease.value
  if (!lease || forceReleaseInFlight.value) return
  const reason = releaseReason.value.trim()
  if (!reason || !releaseConfirmed.value) {
    releaseError.value = '必须填写原因并确认影响后才能强制释放。'
    return
  }
  releaseSubmitting.value = true
  forceReleaseInFlight.value = true
  releaseError.value = ''
  actionNotice.value = ''
  try {
    const released = await props.api.forceReleaseLease(lease.lease_id, {
      reason,
      confirmed: true,
    })
    selectedLease.value = null
    await load(offset.value, true)
    const releaseStatus =
      typeof released === 'object' && released !== null && 'status' in released
        ? released.status
        : undefined
    actionNotice.value =
      releaseStatus === 'RELEASING'
        ? '强制释放已提交，系统正在等待远程桌面断开；请稍后刷新状态。'
        : '工作空间已进入强制释放流程。'
    const current = leases.value.find(
      (item) => item.lease_id === lease.lease_id,
    )
    if (current?.status === 'RELEASING') {
      await pollReleasingLease(lease.lease_id)
    }
    await nextTick()
    dashboardHeading.value?.focus()
    returnFocus = null
  } catch (error) {
    releaseError.value = safeErrorMessage(error, '强制释放失败')
  } finally {
    releaseSubmitting.value = false
    forceReleaseInFlight.value = false
  }
}

void load()
</script>

<template>
  <StatePanel
    v-if="user.role !== 'ADMIN' || state === 'forbidden'"
    title="无权查看管理员看板"
    message="仅管理员可以查看工作空间运行状态。"
  />
  <StatePanel
    v-else-if="state === 'loading'"
    title="正在加载工作空间看板"
    message="正在读取服务端工作空间和外部状态快照。"
  />
  <StatePanel
    v-else-if="state === 'error'"
    title="管理员看板加载失败"
    :message="errorMessage"
    action-label="重试"
    @retry="load"
  />
  <section
    v-else
    class="content-section"
    aria-labelledby="admin-dashboard-title"
  >
    <div class="section-heading">
      <div>
        <p class="eyebrow">管理员</p>
        <h1 id="admin-dashboard-title" ref="dashboardHeading" tabindex="-1">
          工作空间看板
        </h1>
        <p class="muted">只读展示工作空间、租约和 Proxmox 脱敏快照。</p>
      </div>
      <button
        class="secondary-button"
        type="button"
        :disabled="requestInFlight || forceReleaseInFlight"
        @click="() => load()"
      >
        {{ refreshing ? '刷新中…' : '刷新' }}
      </button>
    </div>

    <p v-if="actionNotice" class="notice" role="status">{{ actionNotice }}</p>

    <div v-if="summary" class="stats-grid" aria-label="工作空间状态摘要">
      <article class="stat-card">
        <span>工作空间总数</span><strong>{{ summary.workspace_total }}</strong>
      </article>
      <article class="stat-card">
        <span>当前占用</span><strong>{{ summary.occupied_count }}</strong>
      </article>
      <article class="stat-card">
        <span>可用</span><strong>{{ summary.available_count }}</strong>
      </article>
      <article class="stat-card">
        <span>维护/离线</span
        ><strong>{{
          summary.maintenance_count + summary.offline_count
        }}</strong>
      </article>
      <article class="stat-card">
        <span>异常</span><strong>{{ summary.abnormal_count }}</strong>
      </article>
      <article class="stat-card">
        <span>错误</span><strong>{{ summary.error_count }}</strong>
      </article>
      <article class="stat-card">
        <span>快照异常</span><strong>{{ summary.snapshot_stale_count }}</strong>
      </article>
    </div>

    <div v-if="longLeases.length" class="notice warning-notice" role="status">
      有
      {{ longLeases.length }}
      个工作空间已超过提醒阈值；平台不会自动释放活动会话。
    </div>

    <section class="panel" aria-labelledby="active-lease-title">
      <div class="panel-heading">
        <h2 id="active-lease-title">当前占用</h2>
        <span class="source-state">{{ leases.length }} 条</span>
      </div>
      <StatePanel
        v-if="leases.length === 0"
        title="当前没有活动租约"
        message="已释放租约不会计入当前占用。"
      />
      <div v-else class="table-wrap">
        <table>
          <thead>
            <tr>
              <th>医院/环境</th>
              <th>工作空间</th>
              <th>当前用户</th>
              <th>租约</th>
              <th>开始时间</th>
              <th>预计结束</th>
              <th>最后活动</th>
              <th>Proxmox 快照</th>
              <th>操作</th>
            </tr>
          </thead>
          <tbody>
            <tr v-for="lease in leases" :key="lease.lease_id">
              <td>
                {{ lease.hospital_name }} / {{ lease.remote_environment_name }}
              </td>
              <td>{{ lease.vm_name }}</td>
              <td>{{ lease.user_name }}</td>
              <td>
                <span class="status-pill">{{ lease.status }}</span>
                <small>{{ formatDuration(lease.occupied_seconds) }}</small>
                <small
                  v-if="lease.consistency !== 'CONSISTENT'"
                  class="form-error"
                  >{{ lease.consistency }}</small
                >
              </td>
              <td>{{ formatDate(lease.started_at) }}</td>
              <td>{{ formatDate(lease.expected_end_at) }}</td>
              <td>{{ formatDate(lease.last_activity_at) }}</td>
              <td>
                <span
                  :class="[
                    'status-pill',
                    { 'status-error': lease.proxmox.state !== 'FRESH' },
                  ]"
                  >{{ snapshotLabel(lease.proxmox.state) }}</span
                >
                <small>{{ formatDate(lease.proxmox.last_synced_at) }}</small>
                <small v-if="lease.proxmox.error_code" class="form-error">{{
                  lease.proxmox.error_code
                }}</small>
              </td>
              <td>
                <button
                  class="secondary-button"
                  type="button"
                  :disabled="
                    lease.status === 'RELEASING' || forceReleaseInFlight
                  "
                  @click="beginForceRelease(lease)"
                >
                  {{ lease.status === 'RELEASING' ? '释放处理中' : '强制释放' }}
                </button>
                <small v-if="lease.status === 'RELEASING'">
                  {{ lease.release_error_code || '等待远程会话断开，请刷新' }}
                </small>
              </td>
            </tr>
          </tbody>
        </table>
      </div>
      <nav class="pagination" aria-label="当前占用分页">
        <span
          >共 {{ total }} 条，第
          {{ total ? Math.floor(offset / pageSize) + 1 : 0 }} 页</span
        >
        <div>
          <button
            class="secondary-button"
            type="button"
            :disabled="offset === 0 || requestInFlight || forceReleaseInFlight"
            @click="changePage(-1)"
          >
            上一页
          </button>
          <button
            class="secondary-button"
            type="button"
            :disabled="
              offset + pageSize >= total ||
              requestInFlight ||
              forceReleaseInFlight
            "
            @click="changePage(1)"
          >
            下一页
          </button>
        </div>
      </nav>
    </section>

    <div v-if="selectedLease" class="modal-backdrop" role="presentation">
      <section
        ref="dialog"
        class="modal-card"
        role="dialog"
        aria-modal="true"
        aria-labelledby="force-release-title"
        @keydown="handleDialogKeydown"
      >
        <h2 id="force-release-title">确认强制释放</h2>
        <p>
          医院：{{ selectedLease.hospital_name }}；工作空间：{{
            selectedLease.vm_name
          }}
        </p>
        <p>
          当前用户：{{ selectedLease.user_name }}；状态：{{
            selectedLease.status
          }}
        </p>
        <p class="warning-text">
          这会中断当前租约。释放后需重新读取服务端事实，不能恢复当前会话。
        </p>
        <form @submit.prevent="submitForceRelease">
          <label
            >原因<textarea
              ref="releaseReasonInput"
              v-model="releaseReason"
              maxlength="500"
              rows="3"
              autofocus
            />
          </label>
          <label class="checkbox-label"
            ><input v-model="releaseConfirmed" type="checkbox" />
            我确认已通知相关人员并承担中断影响</label
          >
          <p v-if="releaseError" class="form-error" role="alert">
            {{ releaseError }}
          </p>
          <div class="form-actions">
            <button
              class="secondary-button"
              type="button"
              :disabled="releaseSubmitting"
              @click="cancelForceRelease"
            >
              取消
            </button>
            <button
              class="secondary-button danger-button"
              type="submit"
              :disabled="releaseSubmitting"
            >
              {{ releaseSubmitting ? '释放中…' : '确认强制释放' }}
            </button>
          </div>
        </form>
      </section>
    </div>
  </section>
</template>
