import { onBeforeUnmount, ref } from 'vue'

import {
  ApiError,
  type CollaborationApi,
  type CollaborationInvitation,
  type CollaborationOperation,
  type CollaborationRecipient,
  type CollaborationSession,
} from '@/api/platform'
import { createUuid } from '@/uuid'
import {
  desktopOperationBusyGuidance, DesktopHandoffUnavailable, DesktopOperationBusy, isDesktopOperationBusy,
  prepareDesktopHandoff, runDesktopOperation, type DesktopHandoff, type DesktopOpenMode,
} from '@/desktopTab'

type CollaborationStatus = Awaited<ReturnType<CollaborationApi['status']>>
type Recipient = Awaited<ReturnType<CollaborationApi['confirmRecipient']>>

export function collaborationStateLabel(session: CollaborationSession): string {
  if (session.state === 'invited') return '等待对方接受邀请'
  if (session.state === 'preparing') return '正在接入当前桌面'
  if (session.state === 'stopping') return '结束中，工作空间仍占用'
  if (session.state === 'closed') return '协作已结束'
  if (session.presence === 'left') return '协作者已退出，临时权限已收回'
  if (session.presence === 'both') return '2 人在线 · 可共同操作'
  if (session.presence === 'owner') return session.role === 'owner'
    ? '发起人在线 · 协作者尚未连接' : '发起人在线，可进入桌面'
  if (session.presence === 'away') return '发起人已断线，等待恢复'
  if (session.state !== 'active') return '协作状态待确认'
  if (session.role === 'guest' && !session.capabilities.connect) return '暂时无法加入，请确认发起人已连接桌面'
  return session.input_mode === 'shared' ? '可共同操作' : '协作已就绪'
}

function collaborationError(error: unknown): string {
  if (error instanceof DesktopHandoffUnavailable) {
    return '协作桌面的新标签页已关闭或已离开连接页面，请重新打开。'
  }
  if (
    error instanceof ApiError &&
    ['COLLABORATION_BROWSER_CONFLICT', 'GUACAMOLE_SESSION_CONFLICT'].includes(
      error.code,
    )
  ) {
    return '此浏览器已有活动的远程桌面。请在原会话中断开，或使用独立的浏览器配置。'
  }
  if (error instanceof ApiError && error.status === 409) {
    return '会话状态已变化，请刷新后继续。'
  }
  return '协作操作暂时无法完成，请刷新状态后重试。'
}

export function useSessionCollaboration(
  getApi: () => CollaborationApi | undefined,
  reloadLeases: () => void,
  canOpenDesktop: () => boolean,
  onInvitationsChanged?: () => void,
) {
  const status = ref<CollaborationStatus>({
    enabled: false,
    invitations: [],
    collaborations: [],
  })
  const error = ref('')
  const stale = ref(false)
  const working = ref(false)
  const pairing = ref<{ code: string; expires_at: string } | null>(null)
  const inviteLease = ref<string | null>(null)
  const pairingMode = ref(false)
  const recipientQuery = ref('')
  const recipientOptions = ref<CollaborationRecipient[] | null>(null)
  const pairingInput = ref('')
  const recipient = ref<Recipient | null>(null)
  const endSession = ref<string | null>(null)
  const keys = new Map<string, string>()
  const namedInviteKeys = new Map<string, string>()
  let revision = 0
  let timer: number | undefined
  let active = false
  let refreshing = false
  let reportedInvitationIds: string[] = []
  let pendingDesktop: DesktopHandoff | null = null
  const blockedDesktop = ref<string | null>(null)
  const notice = ref('')
  const observedAt = ref(0)
  const entering = ref<string | null>(null)
  let automatic: { id: string; lease: string; handoff: DesktopHandoff | null; timer: number } | null = null

  function reportInvitationIds(ids: string[]) {
    const changed = ids.length !== reportedInvitationIds.length ||
      ids.some((id, index) => id !== reportedInvitationIds[index])
    reportedInvitationIds = ids
    if (changed) onInvitationsChanged?.()
  }

  function schedule() {
    if (timer !== undefined) window.clearTimeout(timer)
    if (!active || (!status.value.enabled && !stale.value)) return
    const hasAction =
      status.value.invitations.length > 0 ||
      status.value.collaborations.length > 0
    timer = window.setTimeout(() => void refresh(), hasAction ? 3000 : 10000)
  }

  async function refresh() {
    const api = getApi()
    if (!active || !api || working.value || refreshing) {
      schedule()
      return
    }
    const snapshot = revision
    refreshing = true
    try {
      const next = await api.status()
      if (snapshot === revision && active) {
        observedAt.value = Date.now()
        if (status.value.collaborations.some(previous =>
          previous.role === 'guest' && !next.collaborations.some(item => item.id === previous.id),
        )) notice.value = '本次协作已结束，临时访问权限已收回。'
        status.value = next
        stale.value = false
        reportInvitationIds(next.invitations.map((invitation) => invitation.id))
        openAcceptedDesktop(next.collaborations)
        if (inviteLease.value && next.collaborations.some((session) =>
          session.lease_id === inviteLease.value &&
          session.role === 'owner' &&
          session.state !== 'closed',
        )) {
          setInviteLease(null)
        }
      }
    } catch {
      if (snapshot === revision) {
        stale.value = true
        status.value = { ...status.value, invitations: [] }
      }
    } finally {
      refreshing = false
      if (snapshot !== revision && active && !working.value) {
        void refresh()
      } else {
        schedule()
      }
    }
  }

  function stop() {
    revision += 1
    active = false
    if (timer !== undefined) window.clearTimeout(timer)
    timer = undefined
    keys.clear()
    reportedInvitationIds = []
    status.value = { enabled: false, invitations: [], collaborations: [] }
    working.value = false
    pairing.value = null
    notice.value = ''
    error.value = ''
    stale.value = false
    endSession.value = null
    cancelDesktopConnect()
    setInviteLease(null)
  }

  function start() {
    stop()
    if (!getApi()) return
    active = true
    void refresh()
  }

  function setInviteLease(leaseId: string | null) {
    namedInviteKeys.clear()
    inviteLease.value = leaseId
    setPairingMode(false)
  }

  function setPairingMode(enabled: boolean) {
    pairingMode.value = enabled
    recipientQuery.value = ''
    recipientOptions.value = null
    pairingInput.value = ''
    recipient.value = null
  }

  async function action<T>(
    send: (api: CollaborationApi) => Promise<T>,
    apply: (value: T) => void,
  ) {
    const api = getApi()
    if (!active || !api || working.value) return
    const snapshot = ++revision
    working.value = true
    error.value = ''
    try {
      const result = await send(api)
      if (snapshot === revision) apply(result)
    } catch (failure) {
      if (snapshot === revision) error.value = collaborationError(failure)
    } finally {
      if (snapshot === revision) {
        working.value = false
        void refresh()
      }
    }
  }

  function operation(
    identity: string,
    send: (
      api: CollaborationApi,
      key: string,
    ) => Promise<CollaborationOperation>,
    apply?: (value: CollaborationOperation) => void,
    keyStore = keys,
  ) {
    return action(
      async (api) => {
        const key = keyStore.get(identity) ?? createUuid()
        keyStore.set(identity, key)
        return send(api, key)
      },
      (result) => {
        keyStore.delete(identity)
        const next = result.collaboration
        status.value = {
          ...status.value,
          collaborations: [
            ...status.value.collaborations.filter(
              (session) => session.id !== next.id,
            ),
            next,
          ],
        }
        apply?.(result)
        reloadLeases()
      },
    )
  }

  function generateCode() {
    return action(
      (api) => api.pairingCode(),
      (value) => {
        pairing.value = value
      },
    )
  }

  function searchRecipients(leaseId: string) {
    const query = recipientQuery.value.trim()
    if (query.length < 2 || pairingMode.value || inviteLease.value !== leaseId) return
    return action(
      (api) => api.searchRecipients(leaseId, query),
      ({ recipients }) => {
        if (inviteLease.value === leaseId && !pairingMode.value && recipientQuery.value.trim() === query) {
          recipientOptions.value = recipients
        }
      },
    )
  }

  function inviteRecipient(leaseId: string, userId: string) {
    if (
      pairingMode.value ||
      inviteLease.value !== leaseId ||
      !recipientOptions.value?.some((option) => option.user_id === userId)
    ) return
    return operation(
      userId,
      (api, key) => api.inviteRecipient(leaseId, userId, key),
      (result) => {
        setInviteLease(null)
        if (result.collaboration.state === 'closed') {
          error.value = '上一次邀请已结束，请重新发起协作。'
        }
      },
      namedInviteKeys,
    )
  }

  function confirmRecipient(leaseId: string) {
    const code = pairingInput.value.trim()
    return action(
      (api) => api.confirmRecipient(leaseId, code),
      (value) => {
        if (inviteLease.value === leaseId && pairingInput.value.trim() === code)
          recipient.value = value
      },
    )
  }

  function invite(leaseId: string) {
    const confirmation = recipient.value
    if (!confirmation || inviteLease.value !== leaseId) return
    return operation(
      `invite:${leaseId}:${confirmation.confirmation_id}`,
      (api, key) => api.invite(leaseId, confirmation.confirmation_id, key),
      () => setInviteLease(null),
    )
  }

  function dismissInvitation(id: string) {
    status.value.invitations = status.value.invitations.filter((item) => item.id !== id)
    reportInvitationIds(reportedInvitationIds.filter((item) => item !== id))
  }

  function decline(invitation: CollaborationInvitation) {
    const identity = `decline:${invitation.id}`
    return action(
      (api) => {
        const key = keys.get(identity) ?? createUuid()
        keys.set(identity, key)
        return api.decline(invitation.id, key)
      },
      (result) => {
        if (result.declined) {
          keys.delete(identity)
          dismissInvitation(invitation.id)
        }
      },
    )
  }

  function clearAutomatic() {
    if (!automatic) return
    window.clearTimeout(automatic.timer)
    automatic.handoff?.cancel()
    automatic = null
    entering.value = null
  }

  function openAcceptedDesktop(sessions: CollaborationSession[]) {
    const pending = automatic
    if (!pending) return
    const session = sessions.find(item => item.id === pending.id &&
      item.lease_id === pending.lease && item.role === 'guest')
    if (!session || !canOpenDesktop() || ['stopping', 'closed'].includes(session.state)) {
      clearAutomatic()
      return
    }
    if (session.state !== 'active' || !session.capabilities.connect) return
    const handoff = pending.handoff
    pending.handoff = null
    clearAutomatic()
    if (!handoff?.isAvailable()) {
      handoff?.cancel()
      blockedDesktop.value = `connect:${session.id}:${session.epoch}`
      return
    }
    void connect(session, 'new-tab', handoff)
  }

  async function accept(invitation: CollaborationInvitation) {
    if (!active || working.value || stale.value || !canOpenDesktop() || automatic) return
    if (isDesktopOperationBusy()) {
      error.value = desktopOperationBusyGuidance
      return
    }
    notice.value = ''
    entering.value = invitation.id
    automatic = {
      id: invitation.id, lease: invitation.lease_id, handoff: prepareDesktopHandoff('new-tab'),
      timer: window.setTimeout(() => {
        clearAutomatic()
        notice.value = '协作桌面尚未就绪，请刷新状态后手动打开。'
      }, 30000),
    }
    const pending = automatic
    let accepted = false
    await operation(
      `accept:${invitation.id}`,
      (api, key) => api.accept(invitation.id, key),
      ({ collaboration }) => {
        if (collaboration.id === invitation.id && collaboration.lease_id === invitation.lease_id &&
            collaboration.role === 'guest' &&
            ['preparing', 'active', 'switching', 'unknown', 'stopping', 'closed'].includes(collaboration.state)) {
          accepted = true
          dismissInvitation(invitation.id)
        }
      },
    )
    if (!accepted && automatic === pending) clearAutomatic()
  }

  function cancelDesktopConnect() {
    clearAutomatic()
    blockedDesktop.value = null
    pendingDesktop?.cancel()
    pendingDesktop = null
  }

  function isDesktopPopupBlocked(session: CollaborationSession): boolean {
    return blockedDesktop.value === `connect:${session.id}:${session.epoch}`
  }

  async function connect(session: CollaborationSession, mode: DesktopOpenMode = 'new-tab', reserved?: DesktopHandoff) {
    if (!active || !getApi() || working.value || stale.value || !canOpenDesktop() ||
        !status.value.collaborations.some((current) => current.id === session.id &&
          current.lease_id === session.lease_id && current.role === session.role &&
          current.epoch === session.epoch && current.state === 'active' && current.capabilities.connect) ||
        (mode === 'current-page' && !isDesktopPopupBlocked(session))) {
      reserved?.cancel()
      return
    }

    if (isDesktopOperationBusy()) {
      reserved?.cancel()
      blockedDesktop.value = null
      error.value = desktopOperationBusyGuidance
      return
    }
    error.value = ''
    const identity = `connect:${session.id}:${session.epoch}`
    const handoff = reserved ?? prepareDesktopHandoff(mode)
    if (!handoff) {
      blockedDesktop.value = identity
      return
    }
    blockedDesktop.value = null
    pendingDesktop = handoff
    try {
      await runDesktopOperation(() => operation(
        identity,
        (api, key) => api.connect(session.id, session.epoch, key),
        (result) => {
          if (!canOpenDesktop() || pendingDesktop !== handoff) return
          if (!handoff.isAvailable()) throw new DesktopHandoffUnavailable()
          if (
            result.handoff_path !== '/guacamole/' ||
            result.collaboration.id !== session.id ||
            result.collaboration.lease_id !== session.lease_id ||
            result.collaboration.role !== session.role ||
            result.collaboration.epoch !== session.epoch ||
            result.collaboration.state !== 'active'
          ) {
            error.value = '协作桌面暂未就绪，请刷新状态后重试。'
            return
          }
          handoff.open('/guacamole/', {
            leaseId: session.lease_id,
            ...(session.role === 'guest' ? { collaborationId: session.id } : {}),
          })
        },
      ))
    } catch (failure) {
      if (pendingDesktop === handoff) {
        error.value = failure instanceof DesktopOperationBusy ? failure.message : collaborationError(failure)
      }
    } finally {
      handoff.cancel()
      if (pendingDesktop === handoff) pendingDesktop = null
    }
  }

  function leave(session: CollaborationSession) {
    clearAutomatic()
    return operation(
      `leave:${session.id}`,
      (api, key) => api.leave(session.id, key),
      () => {
        notice.value = '已退出协作，本次临时权限已收回。'
        status.value.collaborations = status.value.collaborations.filter((item) => item.id !== session.id)
      },
    )
  }

  function end(session: CollaborationSession, release: boolean) {
    return operation(
      `end:${session.id}:${release}`,
      (api, key) => api.end(session.id, release, key),
      () => {
        endSession.value = null
      },
    )
  }

  onBeforeUnmount(stop)
  return {
    status,
    notice,
    entering,
    observedAt,
    error,
    stale,
    working,
    pairing,
    inviteLease,
    pairingMode,
    recipientQuery,
    recipientOptions,
    pairingInput,
    recipient,
    endSession,
    start,
    stop,
    refresh,
    setInviteLease,
    setPairingMode,
    generateCode,
    searchRecipients,
    inviteRecipient,
    confirmRecipient,
    invite,
    accept,
    decline,
    connect,
    cancelDesktopConnect,
    isDesktopPopupBlocked,
    leave,
    end,
  }
}
