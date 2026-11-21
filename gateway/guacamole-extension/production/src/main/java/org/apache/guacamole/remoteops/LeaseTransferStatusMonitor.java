package org.apache.guacamole.remoteops;

import java.time.Clock;
import java.util.concurrent.ScheduledExecutorService;
import java.util.concurrent.ScheduledFuture;
import java.util.concurrent.TimeUnit;
import java.util.concurrent.atomic.AtomicBoolean;
import org.slf4j.Logger;
import org.slf4j.LoggerFactory;

/**
 * Bounded live transfer-status poller for one authenticated lease tunnel.
 *
 * <p>The poller owns no RDP lifecycle.  A failed/expired status enters a
 * process-wide transfer-only fence and asks active file streams to abort.  A
 * subsequent explicit global snapshot may prove recovery; the tunnel remains
 * available for a status or reconnect action throughout.</p>
 */
final class LeaseTransferStatusMonitor implements AutoCloseable {

    private static final Logger LOGGER =
            LoggerFactory.getLogger(LeaseTransferStatusMonitor.class);
    private static final long MIN_FRESHNESS_MILLIS = 30_000L;

    interface StatusSource {
        TransferStatus fetch() throws Exception;
    }

    private final String leaseId;
    private final StatusSource source;
    private final ScheduledExecutorService executor;
    private final long intervalMillis;
    private final Clock clock;
    private final LeaseTransferDiagnostics.Sink diagnostics;
    private final AtomicBoolean closed = new AtomicBoolean(false);
    private final Object lifecycleLock = new Object();
    private boolean started;
    private long monitorGeneration;
    private String lastDiagnosticResult;
    private String lastDiagnosticReason;
    private volatile ScheduledFuture<?> future;

    LeaseTransferStatusMonitor(String leaseId, ExtensionGateway gateway,
            String ticket, String browserSession, ScheduledExecutorService executor,
            long intervalMillis) {
        this(leaseId, new GatewayStatusSource(gateway, ticket, browserSession), executor,
                intervalMillis, Clock.systemUTC(), LeaseTransferDiagnostics.defaultSink(leaseId));
    }

    LeaseTransferStatusMonitor(String leaseId, StatusSource source,
            ScheduledExecutorService executor, long intervalMillis) {
        this(leaseId, source, executor, intervalMillis, Clock.systemUTC());
    }

    LeaseTransferStatusMonitor(String leaseId, StatusSource source,
            ScheduledExecutorService executor, long intervalMillis, Clock clock) {
        this(leaseId, source, executor, intervalMillis, clock,
                LeaseTransferDiagnostics.defaultSink(leaseId));
    }

    LeaseTransferStatusMonitor(String leaseId, StatusSource source,
            ScheduledExecutorService executor, long intervalMillis, Clock clock,
            LeaseTransferDiagnostics.Sink diagnostics) {
        if (leaseId == null || leaseId.trim().isEmpty() || source == null || executor == null
                || intervalMillis <= 0 || clock == null || diagnostics == null)
            throw new IllegalArgumentException("transfer status monitor configuration is invalid");
        this.leaseId = leaseId;
        this.source = source;
        this.executor = executor;
        this.intervalMillis = intervalMillis;
        this.clock = clock;
        this.diagnostics = diagnostics;
    }

    void start() {
        synchronized (lifecycleLock) {
            // A protocol can decorate more than one Guacamole socket for a
            // shared connection.  One monitor per protocol keeps polling
            // bounded and avoids duplicate cancellation races.
            if (closed.get() || started)
                return;
            started = true;
            monitorGeneration = LeaseTransferRegistry.activateStatusMonitor(leaseId);
        }
        // The first check is synchronous: a stream must not be admitted while
        // the initial redeem snapshot is already stale or revoked.
        checkOnce();
        synchronized (lifecycleLock) {
            if (closed.get())
                return;
            try {
                future = executor.scheduleWithFixedDelay(new Runnable() {
                    @Override
                    public void run() {
                        checkOnce();
                    }
                }, intervalMillis, intervalMillis, TimeUnit.MILLISECONDS);
            }
            catch (RuntimeException failure) {
                // A rejected scheduler is equivalent to an unavailable
                // control status source.  Keep the process-wide transfer
                // fence fail-closed, but preserve a separately recoverable
                // status-outage reason and leave all RDP tunnels alive.
                future = null;
            }
        }
        if (future == null)
            markUnavailable("TRANSFER_STATUS_UNAVAILABLE");
    }

    long generation() {
        synchronized (lifecycleLock) {
            return monitorGeneration;
        }
    }

    private void checkOnce() {
        if (closed.get())
            return;
        try {
            TransferStatus status = source.fetch();
            if (!fresh(status, clock)) {
                markUnavailable("TRANSFER_STATUS_STALE");
                return;
            }
            synchronized (lifecycleLock) {
                if (closed.get())
                    return;
                LeaseTransferRegistry.applyTransferStatus(
                        leaseId, status, monitorGeneration);
                emitStatusTransition("SUCCESS", "TRANSFER_STATUS_HEALTHY");
            }
        }
        catch (Exception failure) {
            markUnavailable("TRANSFER_STATUS_UNAVAILABLE");
        }
    }

    private void markUnavailable(String reason) {
        synchronized (lifecycleLock) {
            if (closed.get())
                return;
            LeaseTransferRegistry.markStatusUnavailable(
                    leaseId, monitorGeneration, reason, clock.instant());
            emitStatusTransition("FAILED", reason);
            LOGGER.warn("REMOTE_OPS_TRANSFER_STATUS_FAILED reason={}", reason);
        }
    }

    /** Emit only state transitions so a long outage cannot exhaust diagnostics capacity. */
    private void emitStatusTransition(String result, String reason) {
        if (result.equals(lastDiagnosticResult) && reason.equals(lastDiagnosticReason))
            return;
        lastDiagnosticResult = result;
        lastDiagnosticReason = reason;
        LeaseTransferDiagnostics.statusPoll(diagnostics, generationDigest(),
                LeaseTransferDiagnostics.generationDigest(leaseId), result, reason);
    }

    private String generationDigest() {
        return LeaseTransferDiagnostics.generationDigest(
                leaseId + ":" + Long.toString(monitorGeneration));
    }

    private static boolean fresh(TransferStatus status, Clock clock) {
        if (status == null || status.getObservedAt() == null)
            return false;
        long age = java.time.Duration.between(status.getObservedAt(), clock.instant()).toMillis();
        return age >= 0L && age <= MIN_FRESHNESS_MILLIS;
    }

    @Override
    public void close() {
        ScheduledFuture<?> current;
        long generation;
        synchronized (lifecycleLock) {
            if (!closed.compareAndSet(false, true))
                return;
            current = future;
            future = null;
            generation = monitorGeneration;
            monitorGeneration = 0L;
        }
        if (current != null)
            current.cancel(false);
        LeaseTransferRegistry.deactivateStatusMonitor(leaseId, generation);
    }

    private static final class GatewayStatusSource implements StatusSource {
        private final ExtensionGateway gateway;
        private final String ticket;
        private final String browserSession;

        private GatewayStatusSource(ExtensionGateway gateway, String ticket,
                String browserSession) {
            if (gateway == null || ticket == null || browserSession == null)
                throw new IllegalArgumentException("transfer status gateway arguments are required");
            this.gateway = gateway;
            this.ticket = ticket;
            this.browserSession = browserSession;
        }

        @Override
        public TransferStatus fetch() throws Exception {
            return gateway.transferStatus(ticket, browserSession);
        }
    }
}
