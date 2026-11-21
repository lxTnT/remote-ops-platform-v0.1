package org.apache.guacamole.remoteops;

import java.time.Instant;
import java.util.Collections;
import java.util.HashMap;
import java.util.IdentityHashMap;
import java.util.Map;
import java.util.Set;
import java.util.TreeMap;
import java.util.concurrent.ConcurrentHashMap;

/**
 * Process-local kill-switch registry for live formal transfer sockets.
 *
 * <p>Registration starts when a tunnel socket is decorated and ends when
 * that socket closes.  A protocol object which has never connected therefore
 * cannot leak into the global registry, and closing one of two tunnels does
 * not remove the other tunnel.</p>
 */
public final class LeaseTransferRegistry {

    /** Why the process-wide transfer fence currently refuses new streams. */
    private enum GlobalFenceReason {
        NONE,
        OPERATOR_DISABLED,
        STATUS_UNAVAILABLE,
        STATUS_STALE,
        VERSION_FENCE,
        CONTRADICTORY
    }

    /** Why an individual lease fence currently refuses new streams. */
    private enum LeaseFenceReason {
        ALLOWED,
        LEASE_DISABLED,
        VERSION_FENCE
    }

    /** Maximum number of live or awaiting-final-report lease sources. */
    static final int MAX_ACTIVITY_SOURCES = 256;

    interface Target {
        void cancelActive(String reason);

        /**
         * Cancel only streams at or before the captured global transfer epoch.
         * Targets which do not track stream epochs retain the historical
         * whole-target behavior for non-global callers.
         */
        default void cancelActive(String reason, long maxTransferEpoch) {
            cancelActive(reason);
        }

        /** Lease identity used to keep status failures scoped to one tunnel. */
        default String transferLeaseId() {
            return null;
        }
    }

    /** Same-JVM source of authenticated lease activity for the control plane. */
    interface ActivitySource {
        String activityLeaseId();

        int activityTransferCount();

        int activityRdpSocketCount();
    }

    /** Immutable, bounded activity evidence sent to the control plane. */
    static final class ActivitySnapshot {
        private final String leaseId;
        private final int activeTransferCount;
        private final int rdpSocketCount;

        private ActivitySnapshot(String leaseId, int activeTransferCount,
                int rdpSocketCount) {
            this.leaseId = leaseId;
            this.activeTransferCount = activeTransferCount;
            this.rdpSocketCount = rdpSocketCount;
        }

        String getLeaseId() {
            return leaseId;
        }

        int getActiveTransferCount() {
            return activeTransferCount;
        }

        int getRdpSocketCount() {
            return rdpSocketCount;
        }
    }

    private static final Set<Target> LIVE_SOCKETS =
            Collections.newSetFromMap(new ConcurrentHashMap<Target, Boolean>());
    /* The active map owns only currently connected sources.  Retired sources
     * become immutable zero snapshots, so a closed protocol can be collected
     * without losing the final report.  Both maps are bounded by the same
     * lock and capacity contract. */
    private static final Object ACTIVITY_LOCK = new Object();
    private static final Map<ActivitySource, Boolean> ACTIVITY_SOURCES =
            new IdentityHashMap<ActivitySource, Boolean>();
    private static final Map<String, ActivitySnapshot> RETIRED_ACTIVITY_SOURCES =
            new TreeMap<String, ActivitySnapshot>();
    /**
     * Serializes the process-wide kill switch with transfer admission. The
     * interpreter holds this lock through its admission decision and insert;
     * cancellation only holds it while publishing the disabled state, then
     * cancels each live socket outside the lock to avoid lock inversion.
     */
    private static final Object ADMISSION_LOCK = new Object();
    /**
     * A control-plane outage or kill switch blocks new transfers while leaving
     * the RDP tunnel itself usable.  The value is deliberately process-local:
     * only live sockets in this JVM may be cancelled.
     */
    private static volatile boolean transfersEnabled = true;
    private static long globalStateVersion = -1L;
    private static GlobalFenceReason globalFenceReason = GlobalFenceReason.NONE;
    /** Local time at which a transient status fence was entered. */
    private static Instant globalStatusUnavailableAt;
    /** Monotonic process-local generation for global cancellation proofs. */
    private static long globalStateEpoch;
    /** Registration generation for each live target, guarded by ADMISSION_LOCK. */
    private static final Map<Target, Long> TARGET_EPOCHS =
            new IdentityHashMap<Target, Long>();
    /** Connection-monitor generation which admitted each live target. */
    private static final Map<Target, Long> TARGET_MONITOR_GENERATIONS =
            new IdentityHashMap<Target, Long>();
    /**
     * Active status-monitor generation for each lease. A new authenticated
     * connection replaces the previous monitor; late responses from the old
     * monitor are ignored before they can touch the shared lease fence.
     */
    private static final Map<String, Long> STATUS_MONITOR_GENERATIONS =
            new HashMap<String, Long>();
    private static long nextStatusMonitorGeneration;
    /** Package-private deterministic seam for the monitor-generation race test. */
    private static volatile Runnable statusApplicationHookForTesting;
    /** Package-private seam for the post-commit lease-cancellation race test. */
    private static volatile Runnable leaseCancellationBeforeDispatchHookForTesting;
    /** Package-private deterministic seam for the global-cancellation race test. */
    private static volatile Runnable globalCancellationSnapshotHookForTesting;
    private static final Map<String, LeaseFence> LEASE_FENCES =
            new ConcurrentHashMap<String, LeaseFence>();

    private LeaseTransferRegistry() {
    }

    static void register(Target target) {
        if (target != null) {
            synchronized (ADMISSION_LOCK) {
                LIVE_SOCKETS.add(target);
                TARGET_EPOCHS.put(target, globalStateEpoch);
                Long monitorGeneration = STATUS_MONITOR_GENERATIONS.get(
                        target.transferLeaseId());
                TARGET_MONITOR_GENERATIONS.put(target,
                        monitorGeneration == null ? 0L : monitorGeneration);
            }
        }
    }

    static void unregister(Target target) {
        if (target != null) {
            synchronized (ADMISSION_LOCK) {
                LIVE_SOCKETS.remove(target);
                TARGET_EPOCHS.remove(target);
                TARGET_MONITOR_GENERATIONS.remove(target);
            }
        }
    }

    /** A collaboration writer starts its monitor only after its opened receipt. */
    static void bindStatusMonitor(Target target, long generation) {
        synchronized (ADMISSION_LOCK) {
            if (LIVE_SOCKETS.contains(target)
                    && isCurrentStatusMonitorLocked(target.transferLeaseId(), generation))
                TARGET_MONITOR_GENERATIONS.put(target, generation);
        }
    }

    static void registerActivitySource(ActivitySource source) {
        if (source != null) {
            synchronized (ACTIVITY_LOCK) {
                String leaseId = source.activityLeaseId();
                if (leaseId != null)
                    RETIRED_ACTIVITY_SOURCES.remove(leaseId);
                if (!ACTIVITY_SOURCES.containsKey(source)
                        && ACTIVITY_SOURCES.size() + RETIRED_ACTIVITY_SOURCES.size()
                                >= MAX_ACTIVITY_SOURCES)
                    throw new IllegalStateException(
                            "FE012-04 activity registry is bounded");
                ACTIVITY_SOURCES.put(source, Boolean.TRUE);
            }
        }
    }

    static void unregisterActivitySource(ActivitySource source) {
        if (source != null) {
            synchronized (ACTIVITY_LOCK) {
                ACTIVITY_SOURCES.remove(source);
                String leaseId = source.activityLeaseId();
                if (leaseId != null)
                    RETIRED_ACTIVITY_SOURCES.remove(leaseId);
            }
        }
    }

    /** Keep a final zero snapshot available until a monitor has acknowledged it. */
    static void retireActivitySource(ActivitySource source) {
        if (source != null) {
            synchronized (ACTIVITY_LOCK) {
                ACTIVITY_SOURCES.remove(source);
                String leaseId = source.activityLeaseId();
                if (leaseId != null && !leaseId.trim().isEmpty())
                    RETIRED_ACTIVITY_SOURCES.put(leaseId,
                            new ActivitySnapshot(leaseId, 0, 0));
            }
        }
    }

    static boolean transfersEnabled() {
        synchronized (ADMISSION_LOCK) {
            return transfersEnabled;
        }
    }

    static void setTransfersEnabled(boolean enabled) {
        synchronized (ADMISSION_LOCK) {
            if (transfersEnabled != enabled)
                advanceGlobalStateEpochLocked();
            transfersEnabled = enabled;
            if (enabled) {
                globalStateVersion = Math.max(globalStateVersion, 0L);
                globalFenceReason = GlobalFenceReason.NONE;
                globalStatusUnavailableAt = null;
            }
            else {
                globalFenceReason = GlobalFenceReason.OPERATOR_DISABLED;
                globalStatusUnavailableAt = null;
            }
        }
    }

    /**
     * Seed a newly created protocol with the redeem-time state.  The first
     * live status poll remains authoritative and may tighten this fence.
     */
    static void initializeLease(String leaseId, boolean enabled) {
        if (leaseId == null || leaseId.trim().isEmpty())
            return;
        synchronized (ADMISSION_LOCK) {
            setLeaseFenceLocked(leaseId, enabled, globalStateVersion);
        }
    }

    /** Claim the status-monitor slot for a newly opened lease connection. */
    static long activateStatusMonitor(String leaseId) {
        if (leaseId == null || leaseId.trim().isEmpty())
            return 0L;
        synchronized (ADMISSION_LOCK) {
            if (nextStatusMonitorGeneration < Long.MAX_VALUE)
                nextStatusMonitorGeneration++;
            else
                nextStatusMonitorGeneration = 1L;
            long generation = nextStatusMonitorGeneration;
            STATUS_MONITOR_GENERATIONS.put(leaseId, generation);
            return generation;
        }
    }

    /** Retire only the monitor generation which still owns the lease slot. */
    static void deactivateStatusMonitor(String leaseId, long generation) {
        if (leaseId == null || leaseId.trim().isEmpty() || generation <= 0L)
            return;
        synchronized (ADMISSION_LOCK) {
            Long active = STATUS_MONITOR_GENERATIONS.get(leaseId);
            if (active != null && active.longValue() == generation)
                STATUS_MONITOR_GENERATIONS.remove(leaseId);
        }
    }

    /** Apply one validated status snapshot with a monotonic global fence. */
    static void applyTransferStatus(String leaseId, TransferStatus status) {
        applyTransferStatus(leaseId, status, 0L, false);
    }

    /**
     * Apply a status only if it came from the currently active connection
     * monitor for this lease. The generation check and state transition are
     * one admission-lock operation, so a closed old monitor cannot race a new
     * connection into the shared lease fence.
     */
    static void applyTransferStatus(String leaseId, TransferStatus status,
            long monitorGeneration) {
        applyTransferStatus(leaseId, status, monitorGeneration, true);
    }

    private static void applyTransferStatus(String leaseId, TransferStatus status,
            long monitorGeneration, boolean requireCurrentMonitor) {
        if (leaseId == null || leaseId.trim().isEmpty() || status == null)
            return;
        if (requireCurrentMonitor && monitorGeneration > 0L) {
            Runnable hook = statusApplicationHookForTesting;
            if (hook != null)
                hook.run();
        }
        StatusApplication application;
        synchronized (ADMISSION_LOCK) {
            if (requireCurrentMonitor
                    && !isCurrentStatusMonitorLocked(leaseId, monitorGeneration))
                return;
            if ("LEASE".equals(status.getScope())) {
                boolean cancelLease = applyLeaseScopedStatusLocked(leaseId, status);
                application = new StatusApplication(leaseId,
                        cancelLease, null, monitorGeneration,
                        cancelLease && monitorGeneration > 0L
                                ? captureLeaseCancellationLocked(leaseId, monitorGeneration)
                                : null);
            }
            else {
                application = applyGlobalScopedStatusLocked(
                        leaseId, status, monitorGeneration);
            }
        }
        if ("LEASE".equals(status.getScope()) && application.cancelLease) {
            Runnable hook = leaseCancellationBeforeDispatchHookForTesting;
            if (hook != null)
                hook.run();
        }
        application.cancel();
    }

    /** Apply a status whose unsafe result is limited to one authenticated lease. */
    private static boolean applyLeaseScopedStatusLocked(
            String leaseId, TransferStatus status) {
        boolean cancelLease = false;
        LeaseFence current = LEASE_FENCES.get(leaseId);
        long version = status.getStateVersion();
        boolean allowed = transfersEnabled && status.isLeaseTransferAllowed()
                && isActiveLeaseStatus(status.getLeaseStatus());
        /* Lease snapshots cannot move the process-wide fence.  A stale
         * allowed snapshot must not reopen a lease already tightened by a
         * newer lease snapshot or a global kill switch. */
        if (current != null && version < current.version) {
            if (!allowed) {
                setLeaseFenceLocked(leaseId, false, current.version,
                        LeaseFenceReason.VERSION_FENCE);
                cancelLease = true;
            }
        }
        else if (current != null && version == current.version
                && !current.allowed && allowed) {
            // Same-version contradictory lease snapshots fail closed.
            setLeaseFenceLocked(leaseId, false, current.version,
                    LeaseFenceReason.VERSION_FENCE);
            cancelLease = true;
        }
        else {
            setLeaseFenceLocked(leaseId, allowed, version,
                    allowed ? LeaseFenceReason.ALLOWED : LeaseFenceReason.LEASE_DISABLED);
            cancelLease = !allowed;
        }
        return cancelLease;
    }

    /** Apply a process-wide status/fence while retaining RDP sockets. */
    private static StatusApplication applyGlobalScopedStatusLocked(
            String leaseId, TransferStatus status, long monitorGeneration) {
        CancellationRequest cancelGlobal = null;
        boolean cancelLease = false;
        long version = status.getStateVersion();
        /* A kill switch assertion is process-wide, regardless of which
         * lease carried the observation or whether its snapshot is older
         * than the current fence.  One tunnel must not remain an escape
         * hatch for a global unsafe state. */
        if (status.isKillSwitchEnabled()) {
            globalStateVersion = Math.max(globalStateVersion, version);
            transfersEnabled = false;
            globalFenceReason = GlobalFenceReason.OPERATOR_DISABLED;
            globalStatusUnavailableAt = null;
            cancelGlobal = advanceAndCaptureGlobalCancellationLocked();
            setLeaseFenceLocked(leaseId, false, globalStateVersion,
                    LeaseFenceReason.LEASE_DISABLED);
        }
        else if (globalStateVersion > version) {
            /* A rollback of the process-wide snapshot is itself unsafe;
             * do not downgrade it to a fence for only the observer's
             * lease.  The RDP sockets remain registered, while every
             * active transfer is cancelled and new admission stays off. */
            transfersEnabled = false;
            globalFenceReason = GlobalFenceReason.VERSION_FENCE;
            globalStatusUnavailableAt = null;
            cancelGlobal = advanceAndCaptureGlobalCancellationLocked();
            setLeaseFenceLocked(leaseId, false, globalStateVersion,
                    LeaseFenceReason.VERSION_FENCE);
        }
        else if (globalStateVersion == version && !transfersEnabled
                && isFreshRecovery(status)) {
            // A same-version healthy response can reopen only a fence
            // entered by a transient status outage. The response must be
            // an explicit GLOBAL snapshot and must have been observed
            // after the outage; a normal LEASE snapshot is not global
            // recovery authority.
            transfersEnabled = true;
            globalFenceReason = GlobalFenceReason.NONE;
            globalStatusUnavailableAt = null;
            advanceGlobalStateEpochLocked();
            boolean allowed = status.isLeaseTransferAllowed()
                    && isActiveLeaseStatus(status.getLeaseStatus());
            setLeaseFenceLocked(leaseId, allowed, version,
                    allowed ? LeaseFenceReason.ALLOWED : LeaseFenceReason.LEASE_DISABLED);
            cancelLease = !allowed;
        }
        else if (globalStateVersion == version && !transfersEnabled) {
            // A same-version healthy or lease-scoped response cannot
            // reverse an authoritative, stale, or contradictory global
            // fence. Keep the process disabled and retain the reason for
            // rejection attribution.
            if (globalFenceReason == GlobalFenceReason.NONE)
                globalFenceReason = GlobalFenceReason.CONTRADICTORY;
            setLeaseFenceLocked(leaseId, false, version,
                    LeaseFenceReason.VERSION_FENCE);
        }
        else {
            if (globalStateVersion == version
                    && transfersEnabled != !status.isKillSwitchEnabled()) {
                // Same-version contradictory snapshots are not safe to
                // merge.  Disable the process until a newer version is
                // observed rather than letting an old enabled response
                // reopen a disabled process.
                transfersEnabled = false;
                globalFenceReason = GlobalFenceReason.CONTRADICTORY;
                globalStatusUnavailableAt = null;
                cancelGlobal = advanceAndCaptureGlobalCancellationLocked();
                setLeaseFenceLocked(leaseId, false, version,
                        LeaseFenceReason.VERSION_FENCE);
            }
            else {
                if (version >= globalStateVersion) {
                    globalStateVersion = version;
                    transfersEnabled = !status.isKillSwitchEnabled();
                    globalFenceReason = transfersEnabled
                            ? GlobalFenceReason.NONE : GlobalFenceReason.OPERATOR_DISABLED;
                    globalStatusUnavailableAt = null;
                    advanceGlobalStateEpochLocked();
                }
                boolean allowed = transfersEnabled
                        && status.isLeaseTransferAllowed()
                        && isActiveLeaseStatus(status.getLeaseStatus());
                setLeaseFenceLocked(leaseId, allowed, version,
                        allowed ? LeaseFenceReason.ALLOWED : LeaseFenceReason.LEASE_DISABLED);
                cancelLease = !allowed;
            }
        }
        return new StatusApplication(leaseId, cancelLease, cancelGlobal,
                monitorGeneration, null);
    }

    /**
     * Enter a process-wide transfer-only fence after a status source failure.
     * The failure is not an authoritative kill switch and therefore carries
     * a separate recovery reason. A later explicit GLOBAL snapshot can reopen
     * the gate only when it is newer than this local outage boundary.
     */
    static void markStatusUnavailable(String reason) {
        markStatusUnavailable(null, 0L, reason, Instant.now());
    }

    /**
     * Enter the same fence only for the monitor generation which owns this
     * lease. A response from a retired monitor must not turn a new connection
     * into a process-wide outage.
     */
    static void markStatusUnavailable(String leaseId, long monitorGeneration,
            String reason, Instant unavailableAt) {
        GlobalFenceReason failureReason = "TRANSFER_STATUS_STALE".equals(reason)
                ? GlobalFenceReason.STATUS_STALE : GlobalFenceReason.STATUS_UNAVAILABLE;
        String safeReason = failureReason == GlobalFenceReason.STATUS_STALE
                ? "TRANSFER_STATUS_STALE" : "TRANSFER_STATUS_UNAVAILABLE";
        CancellationRequest cancelGlobal = null;
        synchronized (ADMISSION_LOCK) {
            if (leaseId != null
                    && !isCurrentStatusMonitorLocked(leaseId, monitorGeneration))
                return;
            boolean alreadyTransient = globalFenceReason == GlobalFenceReason.STATUS_UNAVAILABLE
                    || globalFenceReason == GlobalFenceReason.STATUS_STALE;
            if (transfersEnabled || alreadyTransient) {
                boolean wasEnabled = transfersEnabled;
                transfersEnabled = false;
                globalStateVersion = Math.max(globalStateVersion, 0L);
                globalFenceReason = failureReason;
                globalStatusUnavailableAt = unavailableAt == null
                        ? Instant.now() : unavailableAt;
                if (wasEnabled)
                    cancelGlobal = advanceAndCaptureGlobalCancellationLocked();
            }
            // An authoritative disabled/version fence must not be weakened by
            // a later transport error. It remains fail-closed until its own
            // valid versioned recovery arrives.
        }
        if (cancelGlobal != null)
            cancelGlobalTargets(cancelGlobal, safeReason);
    }

    static void disableLease(String leaseId, String reason) {
        if (leaseId == null || leaseId.trim().isEmpty())
            return;
        synchronized (ADMISSION_LOCK) {
            LeaseFence current = LEASE_FENCES.get(leaseId);
            setLeaseFenceLocked(leaseId, false, current == null ? globalStateVersion : current.version);
        }
        cancelLeaseTargets(leaseId, reason);
    }

    static void enableLease(String leaseId) {
        if (leaseId == null || leaseId.trim().isEmpty())
            return;
        synchronized (ADMISSION_LOCK) {
            if (!transfersEnabled)
                return;
            LeaseFence current = LEASE_FENCES.get(leaseId);
            setLeaseFenceLocked(leaseId, true, current == null ? globalStateVersion : current.version);
        }
    }

    static boolean isTransferAllowed(String leaseId) {
        synchronized (ADMISSION_LOCK) {
            if (!transfersEnabled)
                return false;
            LeaseFence fence = LEASE_FENCES.get(leaseId);
            return fence == null || fence.allowed;
        }
    }

    static long globalStateVersion() {
        synchronized (ADMISSION_LOCK) {
            return globalStateVersion;
        }
    }

    /** Package-private seam shared by the interpreter's admission gate. */
    static Object admissionLock() {
        return ADMISSION_LOCK;
    }

    /** Package-private transfer epoch captured by a formal admission. */
    static long globalTransferEpoch() {
        synchronized (ADMISSION_LOCK) {
            return globalStateEpoch;
        }
    }

    static void setGlobalCancellationSnapshotHookForTesting(Runnable hook) {
        globalCancellationSnapshotHookForTesting = hook;
    }

    static void setStatusApplicationHookForTesting(Runnable hook) {
        statusApplicationHookForTesting = hook;
    }

    static void setLeaseCancellationBeforeDispatchHookForTesting(Runnable hook) {
        leaseCancellationBeforeDispatchHookForTesting = hook;
    }

    /** Externally callable transfer kill switch. */
    public static void cancelAllActive(String reason) {
        String value = reason == null ? "TRANSFER_CANCELLED" : reason;
        for (int index = 0; index < value.length(); index++) {
            if (Character.isISOControl(value.charAt(index))) {
                value = "TRANSFER_CANCELLED";
                break;
            }
        }
        if (value.trim().isEmpty())
            value = "TRANSFER_CANCELLED";
        CancellationRequest request;
        synchronized (ADMISSION_LOCK) {
            transfersEnabled = false;
            globalStateVersion = Math.max(globalStateVersion, 0L);
            globalFenceReason = GlobalFenceReason.OPERATOR_DISABLED;
            globalStatusUnavailableAt = null;
            request = advanceAndCaptureGlobalCancellationLocked();
        }
        cancelGlobalTargets(request, value);
    }

    static int liveSocketCount() {
        return LIVE_SOCKETS.size();
    }

    private static void setLeaseFenceLocked(String leaseId, boolean allowed, long version) {
        setLeaseFenceLocked(leaseId, allowed, version,
                allowed ? LeaseFenceReason.ALLOWED : LeaseFenceReason.LEASE_DISABLED);
    }

    private static void setLeaseFenceLocked(String leaseId, boolean allowed, long version,
            LeaseFenceReason reason) {
        if (LEASE_FENCES.size() >= MAX_ACTIVITY_SOURCES && !LEASE_FENCES.containsKey(leaseId)) {
            String first = LEASE_FENCES.keySet().iterator().next();
            LEASE_FENCES.remove(first);
        }
        LEASE_FENCES.put(leaseId, new LeaseFence(allowed, version, reason));
    }

    private static boolean isCurrentStatusMonitorLocked(
            String leaseId, long monitorGeneration) {
        Long active = STATUS_MONITOR_GENERATIONS.get(leaseId);
        return monitorGeneration > 0L && active != null
                && active.longValue() == monitorGeneration;
    }

    /**
     * Return the bounded protocol reason for a transfer admission refusal.
     * Global fences take precedence because they apply to every lease in this
     * JVM; a lease fence is inspected only after the process-wide gate is open.
     */
    static String transferRejectionReason(String leaseId) {
        synchronized (ADMISSION_LOCK) {
            if (!transfersEnabled)
                return globalRejectionReason();
            LeaseFence fence = LEASE_FENCES.get(leaseId);
            if (fence != null && !fence.allowed) {
                return fence.reason == LeaseFenceReason.VERSION_FENCE
                        ? "FILE_TRANSFER_VERSION_FENCE"
                        : "FILE_TRANSFER_LEASE_DISABLED";
            }
            return null;
        }
    }

    private static String globalRejectionReason() {
        switch (globalFenceReason) {
        case STATUS_UNAVAILABLE:
            return "FILE_TRANSFER_STATUS_UNAVAILABLE";
        case STATUS_STALE:
            return "FILE_TRANSFER_STATUS_STALE";
        case VERSION_FENCE:
        case CONTRADICTORY:
            return "FILE_TRANSFER_VERSION_FENCE";
        case OPERATOR_DISABLED:
        case NONE:
        default:
            return "FILE_TRANSFER_GLOBAL_DISABLED";
        }
    }

    private static boolean isFreshRecovery(TransferStatus status) {
        return (globalFenceReason == GlobalFenceReason.STATUS_UNAVAILABLE
                || globalFenceReason == GlobalFenceReason.STATUS_STALE)
                && globalStatusUnavailableAt != null
                && "GLOBAL".equals(status.getScope())
                && !status.isKillSwitchEnabled()
                && status.isLeaseTransferAllowed()
                && isActiveLeaseStatus(status.getLeaseStatus())
                && status.getObservedAt().isAfter(globalStatusUnavailableAt);
    }

    private static boolean isActiveLeaseStatus(String status) {
        return "LEASED".equals(status) || "IN_USE".equals(status)
                || "DISCONNECTED".equals(status);
    }

    private static void cancelLeaseTargets(String leaseId, String reason) {
        for (Target target : LIVE_SOCKETS.toArray(new Target[LIVE_SOCKETS.size()])) {
            if (leaseId.equals(target.transferLeaseId())) {
                try {
                    target.cancelActive(reason);
                }
                catch (RuntimeException ignored) {
                    // One broken tunnel must not prevent sibling cancellation.
                }
            }
        }
    }

    /** Capture lease targets at the exact state-commit point. */
    private static LeaseCancellationRequest captureLeaseCancellationLocked(
            String leaseId, long monitorGeneration) {
        Map<Target, TargetRegistration> targets =
                new IdentityHashMap<Target, TargetRegistration>();
        for (Target target : LIVE_SOCKETS) {
            Long targetEpoch = TARGET_EPOCHS.get(target);
            Long targetGeneration = TARGET_MONITOR_GENERATIONS.get(target);
            if (targetEpoch != null && targetGeneration != null
                    && targetGeneration.longValue() <= monitorGeneration
                    && leaseId.equals(target.transferLeaseId()))
                targets.put(target, new TargetRegistration(
                        targetEpoch.longValue()));
        }
        return new LeaseCancellationRequest(leaseId, monitorGeneration, targets);
    }

    private static long advanceGlobalStateEpochLocked() {
        if (globalStateEpoch < Long.MAX_VALUE)
            globalStateEpoch++;
        return globalStateEpoch;
    }

    private static CancellationRequest advanceAndCaptureGlobalCancellationLocked() {
        long maxTransferEpoch = globalStateEpoch;
        advanceGlobalStateEpochLocked();
        return captureGlobalCancellationLocked(maxTransferEpoch);
    }

    private static CancellationRequest captureGlobalCancellationLocked(
            long maxTransferEpoch) {
        Map<Target, Long> targets = new IdentityHashMap<Target, Long>();
        for (Target target : LIVE_SOCKETS) {
            Long registrationEpoch = TARGET_EPOCHS.get(target);
            if (registrationEpoch != null)
                targets.put(target, registrationEpoch);
        }
        return new CancellationRequest(globalStateEpoch, maxTransferEpoch, targets);
    }

    /**
     * Cancel only target registrations proven to belong to this global epoch.
     * Callbacks remain outside ADMISSION_LOCK; a newer epoch can therefore
     * admit/register without waiting for a slow RDP callback, and a target
     * re-registered by that newer epoch cannot be reached by this request.
     */
    private static void cancelGlobalTargets(CancellationRequest request, String reason) {
        Runnable hook = globalCancellationSnapshotHookForTesting;
        if (hook != null)
            hook.run();
        for (Map.Entry<Target, Long> entry : request.targets.entrySet()) {
            Target target = entry.getKey();
            boolean currentRegistration;
            synchronized (ADMISSION_LOCK) {
                Long currentEpoch = TARGET_EPOCHS.get(target);
                currentRegistration = currentEpoch != null
                        && currentEpoch.longValue() == entry.getValue().longValue()
                        && entry.getValue().longValue() <= request.epoch;
            }
            if (!currentRegistration)
                continue;
            try {
                target.cancelActive(reason, request.maxTransferEpoch);
            }
            catch (RuntimeException ignored) {
                // One broken test tunnel must not prevent cancellation of the
                // remaining live tunnel sockets.
            }
        }
    }

    private static final class CancellationRequest {
        private final long epoch;
        private final long maxTransferEpoch;
        private final Map<Target, Long> targets;

        private CancellationRequest(long epoch, long maxTransferEpoch,
                Map<Target, Long> targets) {
            this.epoch = epoch;
            this.maxTransferEpoch = maxTransferEpoch;
            this.targets = targets;
        }
    }

    private static final class StatusApplication {
        private final String leaseId;
        private final boolean cancelLease;
        private final CancellationRequest cancelGlobal;
        private final long monitorGeneration;
        private final LeaseCancellationRequest leaseCancellation;

        private StatusApplication(String leaseId, boolean cancelLease,
                CancellationRequest cancelGlobal, long monitorGeneration,
                LeaseCancellationRequest leaseCancellation) {
            this.leaseId = leaseId;
            this.cancelLease = cancelLease;
            this.cancelGlobal = cancelGlobal;
            this.monitorGeneration = monitorGeneration;
            this.leaseCancellation = leaseCancellation;
        }

        private void cancel() {
            if (cancelGlobal != null)
                cancelGlobalTargets(cancelGlobal, "TRANSFER_STATUS_DISABLED");
            else if (leaseCancellation != null)
                leaseCancellation.cancel("TRANSFER_STATUS_DISABLED");
            else if (cancelLease)
                if (monitorGeneration > 0L)
                    throw new IllegalStateException(
                            "lease cancellation targets were not captured");
                else
                    cancelLeaseTargets(leaseId, "TRANSFER_STATUS_DISABLED");
        }
    }

    private static final class LeaseCancellationRequest {
        private final String leaseId;
        private final long monitorGeneration;
        private final Map<Target, TargetRegistration> targets;

        private LeaseCancellationRequest(String leaseId, long monitorGeneration,
                Map<Target, TargetRegistration> targets) {
            this.leaseId = leaseId;
            this.monitorGeneration = monitorGeneration;
            this.targets = targets;
        }

        private void cancel(String reason) {
            for (Map.Entry<Target, TargetRegistration> entry : targets.entrySet()) {
                Target target = entry.getKey();
                TargetRegistration registration = entry.getValue();
                boolean currentRegistration;
                synchronized (ADMISSION_LOCK) {
                    Long currentEpoch = TARGET_EPOCHS.get(target);
                    Long currentGeneration = TARGET_MONITOR_GENERATIONS.get(target);
                    currentRegistration = currentEpoch != null
                            && currentEpoch.longValue() == registration.epoch
                            && currentGeneration != null
                            && currentGeneration.longValue() <= monitorGeneration
                            && leaseId.equals(target.transferLeaseId());
                }
                if (!currentRegistration)
                    continue;
                try {
                    target.cancelActive(reason);
                }
                catch (RuntimeException ignored) {
                    // One broken tunnel must not prevent sibling cancellation.
                }
            }
        }
    }

    private static final class TargetRegistration {
        private final long epoch;

        private TargetRegistration(long epoch) {
            this.epoch = epoch;
        }
    }

    private static final class LeaseFence {
        private final boolean allowed;
        private final long version;
        private final LeaseFenceReason reason;

        private LeaseFence(boolean allowed, long version, LeaseFenceReason reason) {
            this.allowed = allowed;
            this.version = version;
            this.reason = reason;
        }
    }

    /**
     * Aggregate only process-local extension state.  A source is registered
     * when its lease protocol is created, so an idle lease is still reported
     * as zero activity and can be distinguished from missing evidence.
     */
    static ActivitySnapshot[] activitySnapshot() {
        Map<String, int[]> totals = new TreeMap<String, int[]>();
        synchronized (ACTIVITY_LOCK) {
            for (ActivitySource source : ACTIVITY_SOURCES.keySet()) {
                String leaseId = source.activityLeaseId();
                if (leaseId == null || leaseId.trim().isEmpty())
                    continue;
                int[] counts = totals.get(leaseId);
                if (counts == null) {
                    counts = new int[] {0, 0};
                    totals.put(leaseId, counts);
                }
                counts[0] = boundedAdd(counts[0], source.activityTransferCount());
                counts[1] = boundedAdd(counts[1], source.activityRdpSocketCount());
            }
            for (Map.Entry<String, ActivitySnapshot> entry
                    : RETIRED_ACTIVITY_SOURCES.entrySet()) {
                if (!totals.containsKey(entry.getKey()))
                    totals.put(entry.getKey(), new int[] {0, 0});
            }
        }
        ActivitySnapshot[] result = new ActivitySnapshot[totals.size()];
        int index = 0;
        for (Map.Entry<String, int[]> entry : totals.entrySet())
            result[index++] = new ActivitySnapshot(entry.getKey(), entry.getValue()[0],
                    entry.getValue()[1]);
        return result;
    }

    /** Remove retired zero sources only after the HTTPS reporter succeeded. */
    static void acknowledgeActivityReport(ActivitySnapshot[] snapshots) {
        if (snapshots == null)
            return;
        Map<String, Boolean> zeroLeases = new TreeMap<String, Boolean>();
        for (ActivitySnapshot snapshot : snapshots) {
            if (snapshot != null && snapshot.getActiveTransferCount() == 0
                    && snapshot.getRdpSocketCount() == 0)
                zeroLeases.put(snapshot.getLeaseId(), Boolean.TRUE);
        }
        synchronized (ACTIVITY_LOCK) {
            for (String leaseId : zeroLeases.keySet())
                RETIRED_ACTIVITY_SOURCES.remove(leaseId);
        }
    }

    private static int boundedAdd(int current, int value) {
        if (value < 0)
            return current;
        if (value > 1024 - current)
            return 1024;
        return current + value;
    }
}
