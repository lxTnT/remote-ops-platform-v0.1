package org.apache.guacamole.remoteops;

import java.util.concurrent.Executor;
import java.util.concurrent.ScheduledExecutorService;
import java.util.concurrent.ScheduledFuture;
import java.util.concurrent.TimeUnit;
import org.slf4j.Logger;
import org.slf4j.LoggerFactory;

/** Enforces the freshness deadline independently from remote status polling. */
final class SessionAuthorizationWatchdog {

    private static final Logger LOGGER =
            LoggerFactory.getLogger(SessionAuthorizationWatchdog.class);
    private static final long CLOSE_RETRY_MILLIS = 500L;

    private final ScheduledExecutorService timer;
    private final Executor closer;
    private final long graceNanos;
    private final SessionRevocationMonitor.TunnelControl tunnel;
    private final long startedAt = System.nanoTime();
    private long validUntil;
    private ScheduledFuture<?> pending;
    private boolean started;
    private boolean cancelled;
    private boolean revoked;
    private boolean closing;

    SessionAuthorizationWatchdog(ScheduledExecutorService timer, Executor closer,
            long graceMillis, SessionRevocationMonitor.TunnelControl tunnel) {
        if (graceMillis <= 0)
            throw new IllegalArgumentException("authorization freshness must be positive");
        this.timer = timer;
        this.closer = closer;
        this.graceNanos = TimeUnit.MILLISECONDS.toNanos(graceMillis);
        this.tunnel = tunnel;
        validUntil = startedAt + graceNanos;
    }

    synchronized void start() {
        if (started || cancelled)
            return;
        started = true;
        scheduleCheck();
    }

    synchronized void observeActive(long observationStarted) {
        long now = System.nanoTime();
        long next = observationStarted + graceNanos;
        // A late reply cannot resume a revoked tunnel or move a newer observation backwards.
        if (started && !cancelled && !revoked && observationStarted - startedAt >= 0
                && validUntil - now > 0 && next - validUntil > 0)
            validUntil = next;
    }

    synchronized void revoke() {
        if (cancelled || revoked)
            return;
        revoked = true;
        if (pending != null)
            pending.cancel(false);
        dispatchClose();
    }

    synchronized void cancel() {
        cancelled = true;
        if (pending != null)
            pending.cancel(false);
    }

    private void scheduleCheck() {
        long remaining = validUntil - System.nanoTime();
        pending = timer.schedule(this::checkDeadline, Math.max(0L, remaining),
                TimeUnit.NANOSECONDS);
    }

    private synchronized void checkDeadline() {
        if (cancelled || revoked)
            return;
        if (validUntil - System.nanoTime() > 0) {
            scheduleCheck();
            return;
        }
        LOGGER.warn("REMOTE_OPS_SESSION_AUTHORIZATION_EXPIRED action=TUNNEL_CLOSE");
        revoke();
    }

    private synchronized void dispatchClose() {
        if (cancelled || closing)
            return;
        closing = true;
        // Closing may wait on protocol or lifecycle callbacks. Keep the deadline timer free.
        closer.execute(this::attemptClose);
    }

    private void attemptClose() {
        synchronized (this) {
            if (cancelled)
                return;
        }
        try {
            tunnel.close();
            cancel();
        }
        catch (Exception ignored) {
            LOGGER.warn("REMOTE_OPS_SESSION_STATUS_FAILED reason=TUNNEL_CLOSE_FAILED");
            synchronized (this) {
                closing = false;
                if (!cancelled)
                    pending = timer.schedule(
                            this::dispatchClose, CLOSE_RETRY_MILLIS, TimeUnit.MILLISECONDS);
            }
        }
    }
}
