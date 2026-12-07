<script setup lang="ts">
import { computed, onBeforeUnmount, ref, watch } from 'vue'

import type {
  AdminPlatformApi,
  AdminTaskAuditKind,
  OpsHealthSummary,
} from '@/api/admin'
import {
  type CurrentUser,
  isAuthenticationError,
  isPermissionError,
  safeErrorMessage,
} from '@/api/platform'
import { formatApiDateTime } from '@/dateTime'
import { navigate } from '@/router'
import { statusTone } from '@/statusTone'

import StatePanel from './StatePanel.vue'

const props = defineProps<{
  api: Pick<AdminPlatformApi, 'getOpsHealth'>
  user: CurrentUser
  showLeaseReleases?: boolean
}>()

const health = ref<OpsHealthSummary | null>(null)
const loading = ref(false)
const stale = ref(false)
const problem = ref('')
const releaseHeading = ref<HTMLElement | null>(null)
const canView = computed(
  () => props.user.role === 'ADMIN' && props.user.status === 'ACTIVE',
)
const unavailableTitle = computed(() =>
  props.user.status === 'DISABLED'
    ? '当前账号已停用，无法查看系统健康状态'
    : '仅管理员可查看系统健康状态',
)
let requestVersion = 0
let staleTimer: ReturnType<typeof setTimeout> | undefined
const refreshAgeLimit = 60_000

const syncLabels: Record<OpsHealthSummary['sync']['state'], string> = {
  RUNNING: '同步中',
  SUCCEEDED: '同步成功',
  PARTIAL: '部分成功',
  SOURCE_UNAVAILABLE: '同步来源不可用',
  FAILED: '同步失败',
  UNKNOWN: '暂无可确认的同步记录',
}

const pveLabels: Record<OpsHealthSummary['pve']['state'], string> = {
  RUNNING: '运行中',
  WAITING: '等待下一轮',
  DEGRADED: '部分异常',
  PROTECTED: '保护中',
  STOPPED: '已停止',
  DRAINING: '正在排空',
  DRAIN_BLOCKED: '排空受阻',
  UNAVAILABLE: '刷新状态待确认',
}

const snapshotLabels = {
  MISSING: '未采集',
  STALE: '已过期',
  ERROR: '采集失败',
}

const releaseLabels: Record<
  OpsHealthSummary['releases']['items'][number]['status'],
  string
> = {
  FAILED: '释放失败',
  WAITING_FOR_DISCONNECT: '等待连接断开',
  REVOKE_PENDING: '等待撤销连接',
}

const capacityLabels: Record<
  OpsHealthSummary['transfer']['capacity_status'],
  string
> = {
  OK: '容量检查通过',
  BLOCKED: '容量保护已触发',
  UNKNOWN: '容量待确认',
  DISABLED: '文件中转未启用',
}

const reasonLabels: Record<string, string> = {
  SYNC_SOURCE_UNAVAILABLE: '无法读取同步来源。',
  SYNC_DATABASE_ERROR: '同步数据写入失败。',
  SYNC_FAILED: '同步任务未能完成。',
  STATE_INCONSISTENT: '刷新状态不一致。',
  TIME_INVALID: '运行报告的时间无效。',
  DRAIN_IN_PROGRESS: '正在排空刷新任务。',
  DRAIN_TIMEOUT: '刷新任务排空超时。',
  OPERATIONS_OR_PROTECTION_STOPPED: '后台刷新已由运维或保护机制停止。',
  TIME_BLOCK: '后台刷新处于时间保护。',
  CIRCUIT_OPEN: '后台刷新处于熔断保护。',
  NO_RUNTIME_REPORT: '暂无运行报告。',
  HEARTBEAT_STALE: '运行报告已过期。',
  REPORT_VERSION_UNSUPPORTED: '运行报告无法读取。',
  CAPABILITY_DISABLED: '后台刷新能力未启用。',
  PVE_REFRESH_STATE_UNAVAILABLE: '无法读取后台刷新状态。',
  REFRESH_FAILED: '后台刷新未正常完成。',
  METRICS_UNAVAILABLE: '刷新统计暂不可用。',
  SNAPSHOT_STALE: '存在过期资产快照。',
  NO_ELIGIBLE_TARGET: '没有符合刷新条件的资产。',
  WAITING_SCHEDULE: '等待定时刷新。',
  GUACAMOLE_DISCONNECT_TIMEOUT: '等待连接断开超时。',
  GUACAMOLE_DISCONNECT_PENDING: '撤销已提交，等待连接断开。',
  GUACAMOLE_REVOKE_PERMANENT_FAILURE: '撤销远程连接失败。',
  GUACAMOLE_REVOKE_RETRY_EXHAUSTED: '撤销远程连接重试次数已用尽。',
  GUACAMOLE_REVOKE_RETRY_PENDING: '等待重试撤销远程连接。',
  TRANSFER_VOLUME_THRESHOLD: '中转卷使用率达到保护阈值。',
  HOST_DISK_THRESHOLD: '中转卷可用空间低于保护阈值。',
  TRANSFER_DISK_STATE_UNAVAILABLE: '无法读取中转卷容量。',
}

function reasonLabel(code: string | null): string {
  if (!code || code === 'NONE') return ''
  return Object.hasOwn(reasonLabels, code)
    ? reasonLabels[code]
    : '请查看对应处理页确认原因。'
}

function formatTime(value: string | null): string {
  return value ? formatApiDateTime(value) : '暂无记录'
}

function openTaskAudit(taskKind: AdminTaskAuditKind, taskTargetId?: string) {
  navigate({ name: 'admin-audit', taskKind, taskTargetId })
}

function clearStaleTimer() {
  clearTimeout(staleTimer)
}

async function refresh() {
  if (!canView.value || loading.value) return
  const api = props.api
  if (!api.getOpsHealth) {
    problem.value = '暂时无法读取系统健康状态。'
    return
  }
  const userId = props.user.id
  const version = ++requestVersion
  const sameViewer = () =>
    api === props.api && canView.value && props.user.id === userId
  const isCurrent = () => requestVersion === version && sameViewer()

  loading.value = true
  problem.value = ''
  try {
    const result = await api.getOpsHealth()
    if (!isCurrent()) return
    health.value = result
    stale.value = false
    clearStaleTimer()
    staleTimer = setTimeout(() => {
      if (sameViewer()) stale.value = true
    }, refreshAgeLimit)
  } catch (error) {
    if (!isCurrent()) return
    if (isPermissionError(error) || isAuthenticationError(error)) {
      clearStaleTimer()
      health.value = null
    }
    stale.value = health.value !== null
    problem.value = safeErrorMessage(error, '暂时无法读取系统健康状态。')
  } finally {
    if (isCurrent()) loading.value = false
  }
}

function clearView() {
  requestVersion += 1
  clearStaleTimer()
  health.value = null
  loading.value = false
  stale.value = false
  problem.value = ''
}

watch(
  () => [props.api, props.user.id, props.user.role, props.user.status] as const,
  () => {
    clearView()
    void refresh()
  },
  { immediate: true },
)
watch(
  [() => props.showLeaseReleases, releaseHeading],
  ([show, heading]) => {
    if (show) heading?.focus()
  },
  { flush: 'post' },
)
onBeforeUnmount(clearView)
</script>

<template>
  <section
    class="content-section"
    aria-labelledby="ops-health-title"
    data-testid="ops-health"
  >
    <div class="section-heading">
      <h1 id="ops-health-title">系统健康</h1>
      <button
        v-if="canView"
        type="button"
        class="secondary-button"
        :disabled="loading"
        data-testid="ops-health-refresh"
        @click="refresh"
      >
        {{ loading ? '刷新中…' : '刷新状态' }}
      </button>
    </div>

    <StatePanel v-if="!canView" variant="forbidden" :title="unavailableTitle" />
    <template v-else>
      <p v-if="problem" role="alert" class="notice error-notice">
        {{ problem }}
      </p>
      <StatePanel v-if="!health && loading" title="正在读取系统健康状态" loading />
      <template v-if="health">
        <p class="source-state" role="status">
          观测时间：{{ formatTime(health.server_time) }}
          <span v-if="stale" class="form-error" data-testid="ops-health-stale">数据可能已过期，请刷新。</span>
        </p>

        <div class="ops-health-grid">
          <section class="panel" aria-labelledby="ops-sync-title">
            <div class="panel-heading">
              <h2 id="ops-sync-title">飞书同步</h2>
              <span :class="['status-pill', statusTone(health.sync.state)]">{{
                syncLabels[health.sync.state] ?? '状态待确认'
              }}</span>
            </div>
            <dl class="ops-health-facts">
              <div>
                <dt>最近成功</dt>
                <dd>{{ formatTime(health.sync.last_success_at) }}</dd>
              </div>
              <div>
                <dt>本批次开始</dt>
                <dd>{{ formatTime(health.sync.started_at) }}</dd>
              </div>
              <div v-if="health.sync.finished_at">
                <dt>本批次结束</dt>
                <dd>{{ formatTime(health.sync.finished_at) }}</dd>
              </div>
            </dl>
            <p v-if="reasonLabel(health.sync.reason_code)" class="muted">
              {{ reasonLabel(health.sync.reason_code) }}
            </p>
            <div class="ops-health-actions">
              <button
                v-if="health.sync.run_id"
                type="button"
                class="secondary-button"
                data-testid="ops-sync-run"
                @click="
                  navigate({
                    name: 'sync',
                    initialRunId: health.sync.run_id ?? undefined,
                  })
                "
              >
                查看对应批次
              </button>
              <button
                type="button"
                class="secondary-button"
                data-testid="ops-sync-task-audit"
                :data-run-id="health.sync.run_id"
                @click="openTaskAudit('FEISHU_SYNC', health.sync.run_id ?? undefined)"
              >
                查看任务记录
              </button>
            </div>
          </section>

          <section class="panel" aria-labelledby="ops-pve-title">
            <div class="panel-heading">
              <h2 id="ops-pve-title">PVE 刷新</h2>
              <span :class="['status-pill', statusTone(health.pve.state === 'UNAVAILABLE' ? 'UNKNOWN' : health.pve.state)]">{{
                pveLabels[health.pve.state] ?? '状态待确认'
              }}</span>
            </div>
            <dl class="ops-health-facts">
              <div>
                <dt>最近成功</dt>
                <dd>{{ formatTime(health.pve.last_success_at) }}</dd>
              </div>
              <div>
                <dt>未采集</dt>
                <dd>{{ health.pve.missing_count }}</dd>
              </div>
              <div>
                <dt>已过期</dt>
                <dd>{{ health.pve.stale_count }}</dd>
              </div>
              <div>
                <dt>采集失败</dt>
                <dd>{{ health.pve.error_count }}</dd>
              </div>
            </dl>
            <p v-if="reasonLabel(health.pve.reason_code)" class="muted">
              {{ reasonLabel(health.pve.reason_code) }}
            </p>
            <ul v-if="health.pve.items.length" class="ops-health-list">
              <li v-for="asset in health.pve.items" :key="asset.asset_id">
                <div>
                  <strong>{{ asset.vm_name }} · VM {{ asset.vm_id }}</strong>
                  <span class="muted">{{ snapshotLabels[asset.state] ?? '状态待确认' }} ·
                    {{ formatTime(asset.observed_at) }}</span>
                </div>
                <div class="ops-health-actions">
                  <button
                    type="button"
                    class="secondary-button"
                    data-testid="ops-pve-asset"
                    :data-asset-id="asset.asset_id"
                    @click="
                      navigate({
                        name: 'admin-resources',
                        initialAssetId: asset.asset_id,
                      })
                    "
                  >
                    定位资产
                  </button>
                  <button
                    type="button"
                    class="secondary-button"
                    data-testid="ops-pve-task-audit"
                    :data-asset-id="asset.asset_id"
                    :aria-label="`查看 ${asset.vm_name} 的任务记录`"
                    @click="openTaskAudit('PVE_REFRESH', asset.asset_id)"
                  >
                    查看任务记录
                  </button>
                </div>
              </li>
            </ul>
            <p
              v-if="
                health.pve.items.length <
                  health.pve.missing_count +
                  health.pve.stale_count +
                  health.pve.error_count
              "
              class="muted"
            >
              显示 {{ health.pve.items.length }} 项，合计
              {{
                health.pve.missing_count +
                  health.pve.stale_count +
                  health.pve.error_count
              }}
              项。
            </p>
            <div class="ops-health-actions">
              <button
                type="button"
                class="secondary-button"
                @click="navigate({ name: 'sync' })"
              >
                查看刷新详情
              </button>
              <button
                type="button"
                class="secondary-button"
                data-testid="ops-pve-task-audit-all"
                @click="openTaskAudit('PVE_REFRESH')"
              >
                查看全部任务记录
              </button>
            </div>
          </section>

          <section class="panel" aria-labelledby="ops-release-title">
            <div class="panel-heading">
              <h2 id="ops-release-title" ref="releaseHeading" tabindex="-1">租约释放</h2>
              <span :class="['status-pill', statusTone(health.releases.total ? 'PENDING_UPDATE' : 'READY')]">{{ health.releases.total }} 个待完成</span>
            </div>
            <p v-if="health.releases.total === 0" class="muted">
              当前没有待完成的释放。
            </p>
            <ul v-if="health.releases.items.length" class="ops-health-list">
              <li v-for="lease in health.releases.items" :key="lease.lease_id">
                <div>
                  <strong>{{ lease.vm_name ?? '资产名称未记录' }} ·
                    {{ lease.environment_name }}</strong>
                  <span class="muted">{{ releaseLabels[lease.status] ?? '状态待确认' }} ·
                    {{ formatTime(lease.since) }}</span>
                  <span v-if="reasonLabel(lease.reason_code)" class="muted">{{
                    reasonLabel(lease.reason_code)
                  }}</span>
                </div>
                <div class="ops-health-actions">
                  <button
                    type="button"
                    class="secondary-button"
                    data-testid="ops-release-lease"
                    :data-lease-id="lease.lease_id"
                    @click="
                      navigate({
                        name: 'admin-dashboard',
                        initialLeaseId: lease.lease_id,
                      })
                    "
                  >
                    查看释放诊断
                  </button>
                  <button
                    type="button"
                    class="secondary-button"
                    data-testid="ops-release-task-audit"
                    :data-lease-id="lease.lease_id"
                    :aria-label="`查看 ${lease.environment_name} 的释放任务记录`"
                    @click="openTaskAudit('LEASE_RELEASE', lease.lease_id)"
                  >
                    查看任务记录
                  </button>
                </div>
              </li>
            </ul>
            <p
              v-if="health.releases.items.length < health.releases.total"
              class="muted"
            >
              显示 {{ health.releases.items.length }} 项，合计
              {{ health.releases.total }} 项。
            </p>
            <button
              type="button"
              class="secondary-button"
              data-testid="ops-release-task-audit-all"
              @click="openTaskAudit('LEASE_RELEASE')"
            >
              查看全部任务记录
            </button>
          </section>

          <section class="panel" aria-labelledby="ops-transfer-title">
            <div class="panel-heading">
              <h2 id="ops-transfer-title">文件中转</h2>
              <span :class="['status-pill', statusTone(health.transfer.enabled ? 'ENABLED' : 'DISABLED')]">{{
                health.transfer.enabled ? '已启用' : '未启用'
              }}</span>
            </div>
            <dl class="ops-health-facts">
              <div>
                <dt>紧急开关</dt>
                <dd>
                  {{
                    health.transfer.kill_switch_enabled === true
                      ? '已开启，暂停新传输'
                      : health.transfer.kill_switch_enabled === false
                        ? '已关闭'
                        : '待确认'
                  }}
                </dd>
              </div>
              <div>
                <dt>正在传输</dt>
                <dd>{{ health.transfer.active_count }}</dd>
              </div>
              <div>
                <dt>容量保护</dt>
                <dd>
                  {{
                    capacityLabels[health.transfer.capacity_status] ??
                      '容量待确认'
                  }}
                </dd>
              </div>
            </dl>
            <p v-if="reasonLabel(health.transfer.reason_code)" class="muted">
              {{ reasonLabel(health.transfer.reason_code) }}
            </p>
            <button
              type="button"
              class="secondary-button"
              data-testid="ops-transfer-settings"
              @click="
                navigate({
                  name: 'admin-dashboard',
                  showTransferSettings: true,
                })
              "
            >
              查看中转设置
            </button>
          </section>
        </div>
      </template>
    </template>
  </section>
</template>

<style scoped>
.ops-health-grid {
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(min(100%, 24rem), 1fr));
  gap: 1rem;
  align-items: start;
}

.ops-health-grid .panel {
  min-width: 0;
  overflow-wrap: anywhere;
}

.ops-health-facts {
  display: grid;
  gap: 0.35rem;
}

.ops-health-facts div {
  display: flex;
  flex-wrap: wrap;
  gap: 0.25rem 0.75rem;
}

.ops-health-facts dt {
  min-width: 5em;
  color: var(--fe-muted);
}

.ops-health-facts dd {
  margin: 0;
}

.ops-health-list {
  list-style: none;
  padding: 0;
}

.ops-health-list li {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  justify-content: space-between;
  gap: 0.5rem;
  padding: 0.5rem 0;
}

.ops-health-list .muted {
  display: block;
}

.ops-health-actions {
  display: flex;
  flex-wrap: wrap;
  gap: 0.5rem;
}
</style>
