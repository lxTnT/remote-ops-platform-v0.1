package org.apache.guacamole.remoteops;

import java.util.UUID;
import java.util.concurrent.ConcurrentHashMap;
import java.util.concurrent.ConcurrentMap;
import java.util.concurrent.ScheduledExecutorService;
import java.util.concurrent.ScheduledFuture;
import java.util.concurrent.TimeUnit;

/** Owns exactly one revocation status task per active Guacamole tunnel. */
final class SessionStatusScheduler {

    private final ScheduledExecutorService executor;
    private final long intervalMillis;
    private final ConcurrentMap<UUID, ScheduledFuture<?>> checks =
            new ConcurrentHashMap<UUID, ScheduledFuture<?>>();
    private final ConcurrentMap<UUID, Boolean> closed =
            new ConcurrentHashMap<UUID, Boolean>();

    SessionStatusScheduler(ScheduledExecutorService executor, long intervalMillis) {
        if (executor == null || intervalMillis <= 0)
            throw new IllegalArgumentException("status scheduler configuration is invalid");
        this.executor = executor;
        this.intervalMillis = intervalMillis;
    }

    synchronized void watch(UUID tunnelId, Runnable check) {
        if (closed.containsKey(tunnelId))
            return;
        ScheduledFuture<?> existing = checks.remove(tunnelId);
        if (existing != null)
            existing.cancel(false);
        ScheduledFuture<?> future = executor.scheduleWithFixedDelay(
                check, intervalMillis, intervalMillis, TimeUnit.MILLISECONDS);
        checks.put(tunnelId, future);
    }

    synchronized void stop(UUID tunnelId) {
        closed.put(tunnelId, Boolean.TRUE);
        ScheduledFuture<?> future = checks.remove(tunnelId);
        if (future != null)
            future.cancel(false);
    }

    int activeCount() {
        return checks.size();
    }

    synchronized boolean isClosed(UUID tunnelId) {
        return closed.containsKey(tunnelId);
    }
}
