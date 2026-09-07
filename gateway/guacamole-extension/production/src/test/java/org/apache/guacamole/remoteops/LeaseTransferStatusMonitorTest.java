package org.apache.guacamole.remoteops;

import java.time.Instant;
import java.time.Clock;
import java.time.ZoneOffset;
import java.util.ArrayList;
import java.util.Collections;
import java.util.List;
import java.util.concurrent.CountDownLatch;
import java.util.UUID;
import java.util.concurrent.Executors;
import java.util.concurrent.ScheduledExecutorService;
import java.util.concurrent.TimeUnit;
import java.util.concurrent.atomic.AtomicInteger;
import java.util.concurrent.atomic.AtomicReference;
import org.junit.Assert;
import org.junit.Test;

/** Monotonic and lease-scoped status-fence regression tests. */
public final class LeaseTransferStatusMonitorTest {

    @Test
    public void controlledDiagnosticsCorrelateFailureAndRecoveryWithoutRawLease() throws Exception {
        String lease = "00000000-0000-0000-0000-000000000123";
        ScheduledExecutorService executor = Executors.newSingleThreadScheduledExecutor();
        AtomicInteger polls = new AtomicInteger();
        CountDownLatch recovered = new CountDownLatch(1);
        RecordingDiagnosticSink recorded = new RecordingDiagnosticSink();
        LeaseTransferDiagnostics.Sink diagnostics = LeaseTransferDiagnostics.controlled(
                recorded, 16, () -> 1000L, lease);
        Instant now = Instant.parse("2026-09-07T00:00:00Z");
        LeaseTransferRegistry.setTransfersEnabled(true);
        LeaseTransferRegistry.initializeLease(lease, true);
        LeaseTransferStatusMonitor monitor = new LeaseTransferStatusMonitor(
                lease,
                () -> {
                    if (polls.incrementAndGet() == 1)
                        throw new IllegalStateException("fictional-secret-host.example");
                    recovered.countDown();
                    return status(false, nextGlobalVersion(), true, now, "GLOBAL");
                },
                executor,
                1L,
                Clock.fixed(now, ZoneOffset.UTC),
                diagnostics);
        try {
            monitor.start();
            Assert.assertTrue(recovered.await(5L, TimeUnit.SECONDS));
            Assert.assertTrue(recorded.awaitStatus("SUCCESS", "TRANSFER_STATUS_HEALTHY", 5L));
            LeaseTransferDiagnostics.awaitIdle(diagnostics);
            List<LeaseTransferDiagnostics.Event> events = recorded.snapshot();
            Assert.assertTrue(hasStatusEvent(events, "FAILED", "TRANSFER_STATUS_UNAVAILABLE"));
            Assert.assertTrue(hasStatusEvent(events, "SUCCESS", "TRANSFER_STATUS_HEALTHY"));
            Assert.assertEquals(1, countStatusEvents(events, "FAILED",
                    "TRANSFER_STATUS_UNAVAILABLE"));
            Assert.assertEquals(1, countStatusEvents(events, "SUCCESS",
                    "TRANSFER_STATUS_HEALTHY"));
            for (LeaseTransferDiagnostics.Event event : events) {
                Assert.assertFalse(event.toString().contains(lease));
                Assert.assertFalse(event.toString().contains("fictional-secret-host.example"));
                Assert.assertTrue(event.getConnectionGeneration().matches("[0-9a-f]{16}"));
                Assert.assertEquals(LeaseTransferDiagnostics.generationDigest(lease),
                        event.getProtocolGeneration());
            }
        }
        finally {
            monitor.close();
            LeaseTransferDiagnostics.close(diagnostics);
            LeaseTransferRegistry.setTransfersEnabled(true);
            executor.shutdownNow();
        }
    }

    @Test
    public void olderEnabledSnapshotCannotReopenAfterNewerDisabledSnapshot() {
        String lease = UUID.randomUUID().toString();
        LeaseTransferRegistry.setTransfersEnabled(true);
        LeaseTransferRegistry.initializeLease(lease, true);
        long version = nextGlobalVersion();
        LeaseTransferRegistry.applyTransferStatus(
                lease, status(false, version, true));
        LeaseTransferRegistry.applyTransferStatus(
                lease, status(true, version + 1L, false));
        LeaseTransferRegistry.applyTransferStatus(
                lease, status(false, version, true));

        Assert.assertFalse(LeaseTransferRegistry.isTransferAllowed(lease));
        Assert.assertTrue(LeaseTransferRegistry.globalStateVersion() >= version + 1L);
        LeaseTransferRegistry.setTransfersEnabled(true);
    }

    @Test
    public void globalDisabledStatusCancelsEveryLease() {
        String firstLease = UUID.randomUUID().toString();
        String secondLease = UUID.randomUUID().toString();
        LeaseTransferRegistry.setTransfersEnabled(true);
        LeaseTransferRegistry.initializeLease(firstLease, true);
        LeaseTransferRegistry.initializeLease(secondLease, true);
        AtomicInteger firstCancelled = new AtomicInteger();
        AtomicInteger secondCancelled = new AtomicInteger();
        LeaseTransferRegistry.Target first = target(firstLease, firstCancelled);
        LeaseTransferRegistry.Target second = target(secondLease, secondCancelled);
        LeaseTransferRegistry.register(first);
        LeaseTransferRegistry.register(second);
        try {
            long version = nextGlobalVersion();
            LeaseTransferRegistry.applyTransferStatus(
                    firstLease, status(true, version, false));
            Assert.assertFalse(LeaseTransferRegistry.isTransferAllowed(firstLease));
            Assert.assertFalse(LeaseTransferRegistry.isTransferAllowed(secondLease));
            Assert.assertEquals("FILE_TRANSFER_GLOBAL_DISABLED",
                    LeaseTransferRegistry.transferRejectionReason(firstLease));
            Assert.assertEquals("FILE_TRANSFER_GLOBAL_DISABLED",
                    LeaseTransferRegistry.transferRejectionReason(secondLease));
            Assert.assertEquals(1, firstCancelled.get());
            Assert.assertEquals(1, secondCancelled.get());
        }
        finally {
            LeaseTransferRegistry.unregister(first);
            LeaseTransferRegistry.unregister(second);
            LeaseTransferRegistry.setTransfersEnabled(true);
        }
    }

    @Test
    public void leaseScopedDisabledStatusCancelsOnlyTargetLease() {
        String firstLease = UUID.randomUUID().toString();
        String secondLease = UUID.randomUUID().toString();
        LeaseTransferRegistry.setTransfersEnabled(true);
        LeaseTransferRegistry.initializeLease(firstLease, true);
        LeaseTransferRegistry.initializeLease(secondLease, true);
        AtomicInteger firstCancelled = new AtomicInteger();
        AtomicInteger secondCancelled = new AtomicInteger();
        LeaseTransferRegistry.Target first = target(firstLease, firstCancelled);
        LeaseTransferRegistry.Target second = target(secondLease, secondCancelled);
        LeaseTransferRegistry.register(first);
        LeaseTransferRegistry.register(second);
        try {
            long version = nextGlobalVersion();
            LeaseTransferRegistry.applyTransferStatus(
                    firstLease, status(false, version, false, "LEASE"));
            Assert.assertFalse(LeaseTransferRegistry.isTransferAllowed(firstLease));
            Assert.assertTrue(LeaseTransferRegistry.isTransferAllowed(secondLease));
            Assert.assertEquals("FILE_TRANSFER_LEASE_DISABLED",
                    LeaseTransferRegistry.transferRejectionReason(firstLease));
            Assert.assertEquals(1, firstCancelled.get());
            Assert.assertEquals(0, secondCancelled.get());
        }
        finally {
            LeaseTransferRegistry.unregister(first);
            LeaseTransferRegistry.unregister(second);
            LeaseTransferRegistry.setTransfersEnabled(true);
        }
    }

    @Test
    public void olderGlobalEnabledSnapshotCancelsEveryLease() {
        assertOlderGlobalSnapshotCancelsEveryLease(false);
    }

    @Test
    public void olderGlobalDisabledSnapshotCancelsEveryLease() {
        assertOlderGlobalSnapshotCancelsEveryLease(true);
    }

    @Test
    public void olderGlobalCancellationCannotCancelTargetFromNewEnabledEpoch()
            throws Exception {
        String oldLease = UUID.randomUUID().toString();
        String newLease = UUID.randomUUID().toString();
        long enabledVersion = Math.max(100L,
                LeaseTransferRegistry.globalStateVersion() + 5L);
        AtomicInteger oldCancelled = new AtomicInteger();
        AtomicInteger newCancelled = new AtomicInteger();
        LeaseTransferRegistry.setTransfersEnabled(true);
        LeaseTransferRegistry.initializeLease(oldLease, true);
        LeaseTransferRegistry.initializeLease(newLease, true);
        LeaseTransferRegistry.Target oldTarget = target(oldLease, oldCancelled);
        LeaseTransferRegistry.Target newTarget = target(newLease, newCancelled);
        LeaseTransferRegistry.register(oldTarget);
        CountDownLatch cancellationPaused = new CountDownLatch(1);
        CountDownLatch releaseCancellation = new CountDownLatch(1);
        AtomicReference<Throwable> failure = new AtomicReference<Throwable>();
        Thread staleObserver = null;
        try {
            LeaseTransferRegistry.applyTransferStatus(
                    oldLease, status(false, enabledVersion, true, "GLOBAL"));
            LeaseTransferRegistry.setGlobalCancellationSnapshotHookForTesting(() -> {
                cancellationPaused.countDown();
                try {
                    if (!releaseCancellation.await(2L, TimeUnit.SECONDS))
                        throw new AssertionError("cancellation hook was not released");
                }
                catch (InterruptedException exception) {
                    Thread.currentThread().interrupt();
                    throw new AssertionError("cancellation hook was interrupted", exception);
                }
            });
            staleObserver = new Thread(() -> {
                try {
                    LeaseTransferRegistry.applyTransferStatus(
                            oldLease,
                            status(false, enabledVersion - 1L, true, "GLOBAL"));
                }
                catch (Throwable exception) {
                    failure.set(exception);
                }
            });
            staleObserver.start();
            Assert.assertTrue(cancellationPaused.await(2L, TimeUnit.SECONDS));

            LeaseTransferRegistry.applyTransferStatus(
                    newLease, status(false, enabledVersion + 1L, true, "GLOBAL"));
            LeaseTransferRegistry.register(newTarget);
            releaseCancellation.countDown();
            staleObserver.join(2000L);
            Assert.assertFalse(staleObserver.isAlive());
            Assert.assertNull(failure.get());
            Assert.assertEquals(1, oldCancelled.get());
            Assert.assertEquals(0, newCancelled.get());
            Assert.assertTrue(LeaseTransferRegistry.isTransferAllowed(newLease));
            Assert.assertEquals(2, LeaseTransferRegistry.liveSocketCount());
        }
        finally {
            releaseCancellation.countDown();
            if (staleObserver != null && staleObserver.isAlive())
                staleObserver.interrupt();
            LeaseTransferRegistry.setGlobalCancellationSnapshotHookForTesting(null);
            LeaseTransferRegistry.unregister(oldTarget);
            LeaseTransferRegistry.unregister(newTarget);
            LeaseTransferRegistry.setTransfersEnabled(true);
        }
    }

    @Test
    public void statusFailureCancelsEveryLeaseButLeavesRdpTargetsRegistered() {
        String firstLease = UUID.randomUUID().toString();
        String secondLease = UUID.randomUUID().toString();
        ScheduledExecutorService executor = Executors.newSingleThreadScheduledExecutor();
        AtomicInteger firstCancelled = new AtomicInteger();
        AtomicInteger secondCancelled = new AtomicInteger();
        LeaseTransferRegistry.setTransfersEnabled(true);
        LeaseTransferRegistry.initializeLease(firstLease, true);
        LeaseTransferRegistry.initializeLease(secondLease, true);
        LeaseTransferRegistry.Target first = target(firstLease, firstCancelled);
        LeaseTransferRegistry.Target second = target(secondLease, secondCancelled);
        LeaseTransferRegistry.register(first);
        LeaseTransferRegistry.register(second);
        try {
            LeaseTransferStatusMonitor monitor = new LeaseTransferStatusMonitor(
                    firstLease,
                    () -> { throw new IllegalStateException("status unavailable"); },
                    executor,
                    1000L);
            monitor.start();
            Assert.assertFalse(LeaseTransferRegistry.isTransferAllowed(firstLease));
            Assert.assertFalse(LeaseTransferRegistry.isTransferAllowed(secondLease));
            Assert.assertEquals("FILE_TRANSFER_STATUS_UNAVAILABLE",
                    LeaseTransferRegistry.transferRejectionReason(firstLease));
            Assert.assertEquals("FILE_TRANSFER_STATUS_UNAVAILABLE",
                    LeaseTransferRegistry.transferRejectionReason(secondLease));
            Assert.assertEquals(1, firstCancelled.get());
            Assert.assertEquals(1, secondCancelled.get());
            Assert.assertEquals(2, LeaseTransferRegistry.liveSocketCount());
            monitor.close();
        }
        finally {
            LeaseTransferRegistry.unregister(first);
            LeaseTransferRegistry.unregister(second);
            LeaseTransferRegistry.setTransfersEnabled(true);
            executor.shutdownNow();
        }
    }

    @Test
    public void schedulerRejectionCancelsEveryLeaseButLeavesRdpTargetsRegistered() {
        String firstLease = UUID.randomUUID().toString();
        String secondLease = UUID.randomUUID().toString();
        ScheduledExecutorService executor = Executors.newSingleThreadScheduledExecutor();
        executor.shutdownNow();
        AtomicInteger firstCancelled = new AtomicInteger();
        AtomicInteger secondCancelled = new AtomicInteger();
        LeaseTransferRegistry.setTransfersEnabled(true);
        LeaseTransferRegistry.initializeLease(firstLease, true);
        LeaseTransferRegistry.initializeLease(secondLease, true);
        LeaseTransferRegistry.Target first = target(firstLease, firstCancelled);
        LeaseTransferRegistry.Target second = target(secondLease, secondCancelled);
        LeaseTransferRegistry.register(first);
        LeaseTransferRegistry.register(second);
        try {
            long version = nextGlobalVersion();
            LeaseTransferStatusMonitor monitor = new LeaseTransferStatusMonitor(
                    firstLease,
                    () -> status(false, version, true),
                    executor,
                    1000L);
            monitor.start();
            Assert.assertFalse(LeaseTransferRegistry.isTransferAllowed(firstLease));
            Assert.assertFalse(LeaseTransferRegistry.isTransferAllowed(secondLease));
            Assert.assertEquals("FILE_TRANSFER_STATUS_UNAVAILABLE",
                    LeaseTransferRegistry.transferRejectionReason(firstLease));
            Assert.assertEquals("FILE_TRANSFER_STATUS_UNAVAILABLE",
                    LeaseTransferRegistry.transferRejectionReason(secondLease));
            Assert.assertEquals(1, firstCancelled.get());
            Assert.assertEquals(1, secondCancelled.get());
            Assert.assertEquals(2, LeaseTransferRegistry.liveSocketCount());
            monitor.close();
        }
        finally {
            LeaseTransferRegistry.unregister(first);
            LeaseTransferRegistry.unregister(second);
            LeaseTransferRegistry.setTransfersEnabled(true);
        }
    }

    @Test
    public void staleStatusFailsClosedWithoutClosingRdp() {
        String lease = UUID.randomUUID().toString();
        ScheduledExecutorService executor = Executors.newSingleThreadScheduledExecutor();
        AtomicInteger cancelled = new AtomicInteger();
        LeaseTransferRegistry.setTransfersEnabled(true);
        LeaseTransferRegistry.initializeLease(lease, true);
        LeaseTransferRegistry.Target target = target(lease, cancelled);
        LeaseTransferRegistry.register(target);
        try {
            long version = nextGlobalVersion();
            LeaseTransferStatusMonitor monitor = new LeaseTransferStatusMonitor(
                    lease,
                    () -> status(false, version, true, Instant.now().minusSeconds(60)),
                    executor,
                    1000L);
            monitor.start();
            Assert.assertFalse(LeaseTransferRegistry.isTransferAllowed(lease));
            Assert.assertEquals("FILE_TRANSFER_STATUS_STALE",
                    LeaseTransferRegistry.transferRejectionReason(lease));
            Assert.assertEquals(1, cancelled.get());
            monitor.close();
        }
        finally {
            LeaseTransferRegistry.unregister(target);
            LeaseTransferRegistry.setTransfersEnabled(true);
            executor.shutdownNow();
        }
    }

    @Test
    public void futureStatusFailsClosedWithoutClosingRdp() {
        String lease = UUID.randomUUID().toString();
        ScheduledExecutorService executor = Executors.newSingleThreadScheduledExecutor();
        AtomicInteger cancelled = new AtomicInteger();
        LeaseTransferRegistry.setTransfersEnabled(true);
        LeaseTransferRegistry.initializeLease(lease, true);
        LeaseTransferRegistry.Target target = target(lease, cancelled);
        LeaseTransferRegistry.register(target);
        try {
            long version = nextGlobalVersion();
            LeaseTransferStatusMonitor monitor = new LeaseTransferStatusMonitor(
                    lease,
                    () -> status(false, version, true, Instant.now().plusSeconds(60L)),
                    executor,
                    1000L);
            monitor.start();
            Assert.assertFalse(LeaseTransferRegistry.isTransferAllowed(lease));
            Assert.assertEquals("FILE_TRANSFER_STATUS_STALE",
                    LeaseTransferRegistry.transferRejectionReason(lease));
            Assert.assertEquals(1, cancelled.get());
            monitor.close();
        }
        finally {
            LeaseTransferRegistry.unregister(target);
            LeaseTransferRegistry.setTransfersEnabled(true);
            executor.shutdownNow();
        }
    }

    @Test
    public void transientStatusFailureRecoversAfterSameVersionHealthyGlobalStatus()
            throws Exception {
        String lease = UUID.randomUUID().toString();
        ScheduledExecutorService executor = Executors.newSingleThreadScheduledExecutor();
        AtomicInteger polls = new AtomicInteger();
        CountDownLatch thirdPoll = new CountDownLatch(1);
        AtomicInteger cancelled = new AtomicInteger();
        LeaseTransferRegistry.setTransfersEnabled(true);
        LeaseTransferRegistry.initializeLease(lease, true);
        LeaseTransferRegistry.Target target = target(lease, cancelled);
        LeaseTransferRegistry.register(target);
        long version = nextGlobalVersion();
        try {
            LeaseTransferStatusMonitor monitor = new LeaseTransferStatusMonitor(
                    lease,
                    () -> {
                        int poll = polls.incrementAndGet();
                        if (poll == 1)
                            return status(false, version, true, "GLOBAL");
                        if (poll == 2)
                            throw new IllegalStateException("transient status failure");
                        thirdPoll.countDown();
                        return status(false, version, true, "GLOBAL");
                    },
                    executor,
                    1L);
            monitor.start();
            Assert.assertTrue(thirdPoll.await(5L, TimeUnit.SECONDS));
            Assert.assertTrue("a later healthy snapshot must recover the lease",
                    awaitTransferAllowed(lease, 5L));
            Assert.assertEquals(1, cancelled.get());
            monitor.close();
        }
        finally {
            LeaseTransferRegistry.unregister(target);
            LeaseTransferRegistry.setTransfersEnabled(true);
            executor.shutdownNow();
        }
    }

    @Test
    public void closedOldMonitorCannotApplyLateFailureToNewConnection() throws Exception {
        String lease = UUID.randomUUID().toString();
        ScheduledExecutorService executor = Executors.newSingleThreadScheduledExecutor();
        CountDownLatch fetchStarted = new CountDownLatch(1);
        CountDownLatch releaseFetch = new CountDownLatch(1);
        AtomicReference<Throwable> failure = new AtomicReference<Throwable>();
        LeaseTransferRegistry.setTransfersEnabled(true);
        LeaseTransferRegistry.initializeLease(lease, true);
        long version = nextGlobalVersion();
        LeaseTransferRegistry.applyTransferStatus(
                lease, status(false, version, true, "LEASE"));
        LeaseTransferStatusMonitor oldMonitor = new LeaseTransferStatusMonitor(
                lease,
                () -> {
                    fetchStarted.countDown();
                    if (!releaseFetch.await(5L, TimeUnit.SECONDS))
                        throw new IllegalStateException("late fetch was not released");
                    return status(false, version, false, "LEASE");
                },
                executor,
                1000L);
        Thread oldPoll = new Thread(() -> {
            try {
                oldMonitor.start();
            }
            catch (Throwable exception) {
                failure.set(exception);
            }
        });
        try {
            oldPoll.start();
            Assert.assertTrue(fetchStarted.await(2L, TimeUnit.SECONDS));
            // This is the newer connection's current, healthy observation.
            LeaseTransferRegistry.applyTransferStatus(
                    lease, status(false, version, true, "LEASE"));
            oldMonitor.close();
            releaseFetch.countDown();
            oldPoll.join(2000L);
            Assert.assertFalse(oldPoll.isAlive());
            Assert.assertNull(failure.get());
            Assert.assertTrue("late callback from a closed monitor must be ignored",
                    LeaseTransferRegistry.isTransferAllowed(lease));
        }
        finally {
            releaseFetch.countDown();
            if (oldPoll.isAlive())
                oldPoll.interrupt();
            oldMonitor.close();
            LeaseTransferRegistry.setTransfersEnabled(true);
            executor.shutdownNow();
        }
    }

    @Test
    public void sameVersionLeaseStatusCannotRecoverGlobalStatusOutage() {
        String lease = UUID.randomUUID().toString();
        LeaseTransferRegistry.setTransfersEnabled(true);
        LeaseTransferRegistry.initializeLease(lease, true);
        long version = nextGlobalVersion();
        try {
            LeaseTransferRegistry.applyTransferStatus(
                    lease, status(false, version, true, "GLOBAL"));
            Assert.assertEquals(version, LeaseTransferRegistry.globalStateVersion());
            Instant outageMarker = Instant.now();
            LeaseTransferRegistry.markStatusUnavailable("TRANSFER_STATUS_UNAVAILABLE");
            Assert.assertEquals(version, LeaseTransferRegistry.globalStateVersion());

            LeaseTransferRegistry.applyTransferStatus(
                    lease, status(false, version, true, outageMarker, "GLOBAL"));
            Assert.assertFalse("an older observation must not reopen the outage fence",
                    LeaseTransferRegistry.isTransferAllowed(lease));

            LeaseTransferRegistry.applyTransferStatus(
                    lease, status(false, version, true, "LEASE"));
            Assert.assertFalse(LeaseTransferRegistry.isTransferAllowed(lease));
            Assert.assertEquals("FILE_TRANSFER_STATUS_UNAVAILABLE",
                    LeaseTransferRegistry.transferRejectionReason(lease));

            LeaseTransferRegistry.applyTransferStatus(
                    lease, status(false, version, true,
                            nextInstantAfter(outageMarker), "GLOBAL"));
            Assert.assertEquals(version, LeaseTransferRegistry.globalStateVersion());
            Assert.assertTrue(LeaseTransferRegistry.isTransferAllowed(lease));
        }
        finally {
            LeaseTransferRegistry.setTransfersEnabled(true);
        }
    }

    @Test
    public void realKillSwitchRequiresNewerGlobalVersionToRecover() {
        String lease = UUID.randomUUID().toString();
        LeaseTransferRegistry.setTransfersEnabled(true);
        LeaseTransferRegistry.initializeLease(lease, true);
        long version = nextGlobalVersion();
        try {
            LeaseTransferRegistry.applyTransferStatus(
                    lease, status(false, version, true, "GLOBAL"));
            LeaseTransferRegistry.applyTransferStatus(
                    lease, status(true, version + 1L, false, "GLOBAL"));
            LeaseTransferRegistry.applyTransferStatus(
                    lease, status(false, version + 1L, true, "GLOBAL"));
            Assert.assertFalse("same-version kill-switch reversal must remain fenced",
                    LeaseTransferRegistry.isTransferAllowed(lease));
            Assert.assertEquals("FILE_TRANSFER_GLOBAL_DISABLED",
                    LeaseTransferRegistry.transferRejectionReason(lease));
            LeaseTransferRegistry.applyTransferStatus(
                    lease, status(false, version + 2L, true, "GLOBAL"));
            Assert.assertTrue("a newer authoritative off snapshot may recover",
                    LeaseTransferRegistry.isTransferAllowed(lease));
            Assert.assertNull(LeaseTransferRegistry.transferRejectionReason(lease));
        }
        finally {
            LeaseTransferRegistry.setTransfersEnabled(true);
        }
    }

    private static TransferStatus status(boolean kill, long version, boolean allowed) {
        return status(kill, version, allowed, Instant.now());
    }

    private static TransferStatus status(
            boolean kill, long version, boolean allowed, Instant observedAt) {
        return status(kill, version, allowed, observedAt, "GLOBAL");
    }

    private static TransferStatus status(
            boolean kill, long version, boolean allowed, Instant observedAt, String scope) {
        return new TransferStatus(kill, version, allowed, "IN_USE", "OK", observedAt, scope);
    }

    private static Instant nextInstantAfter(Instant marker) {
        Instant value;
        do {
            value = Instant.now();
            if (!value.isAfter(marker))
                Thread.yield();
        }
        while (!value.isAfter(marker));
        return value;
    }

    private static boolean awaitTransferAllowed(String lease, long timeoutSeconds) {
        long deadline = System.nanoTime() + TimeUnit.SECONDS.toNanos(timeoutSeconds);
        while (!LeaseTransferRegistry.isTransferAllowed(lease)
                && System.nanoTime() < deadline)
            Thread.yield();
        return LeaseTransferRegistry.isTransferAllowed(lease);
    }

    private static TransferStatus status(
            boolean kill, long version, boolean allowed, String scope) {
        return status(kill, version, allowed, Instant.now(), scope);
    }

    private static long nextGlobalVersion() {
        return Math.max(100L, LeaseTransferRegistry.globalStateVersion() + 1L);
    }

    private static void assertOlderGlobalSnapshotCancelsEveryLease(boolean killSwitch) {
        String firstLease = UUID.randomUUID().toString();
        String secondLease = UUID.randomUUID().toString();
        LeaseTransferRegistry.setTransfersEnabled(true);
        LeaseTransferRegistry.initializeLease(firstLease, true);
        LeaseTransferRegistry.initializeLease(secondLease, true);
        AtomicInteger firstCancelled = new AtomicInteger();
        AtomicInteger secondCancelled = new AtomicInteger();
        LeaseTransferRegistry.Target first = target(firstLease, firstCancelled);
        LeaseTransferRegistry.Target second = target(secondLease, secondCancelled);
        LeaseTransferRegistry.register(first);
        LeaseTransferRegistry.register(second);
        try {
            long enabledVersion = Math.max(100L,
                    LeaseTransferRegistry.globalStateVersion() + 5L);
            LeaseTransferRegistry.applyTransferStatus(
                    firstLease, status(false, enabledVersion, true, "GLOBAL"));
            Assert.assertTrue(LeaseTransferRegistry.isTransferAllowed(firstLease));
            Assert.assertTrue(LeaseTransferRegistry.isTransferAllowed(secondLease));

            LeaseTransferRegistry.applyTransferStatus(
                    firstLease, status(killSwitch, enabledVersion - 1L,
                            !killSwitch, "GLOBAL"));
            Assert.assertFalse(LeaseTransferRegistry.isTransferAllowed(firstLease));
            Assert.assertFalse(LeaseTransferRegistry.isTransferAllowed(secondLease));
            Assert.assertEquals(killSwitch ? "FILE_TRANSFER_GLOBAL_DISABLED"
                    : "FILE_TRANSFER_VERSION_FENCE",
                    LeaseTransferRegistry.transferRejectionReason(firstLease));
            Assert.assertEquals(killSwitch ? "FILE_TRANSFER_GLOBAL_DISABLED"
                    : "FILE_TRANSFER_VERSION_FENCE",
                    LeaseTransferRegistry.transferRejectionReason(secondLease));
            Assert.assertEquals(1, firstCancelled.get());
            Assert.assertEquals(1, secondCancelled.get());
            Assert.assertEquals(2, LeaseTransferRegistry.liveSocketCount());
        }
        finally {
            LeaseTransferRegistry.unregister(first);
            LeaseTransferRegistry.unregister(second);
            LeaseTransferRegistry.setTransfersEnabled(true);
        }
    }

    private static LeaseTransferRegistry.Target target(
            String lease, AtomicInteger cancelled) {
        return new LeaseTransferRegistry.Target() {
            @Override
            public void cancelActive(String reason) {
                cancelled.incrementAndGet();
            }

            @Override
            public String transferLeaseId() {
                return lease;
            }
        };
    }

    private static boolean hasStatusEvent(List<LeaseTransferDiagnostics.Event> events,
            String result, String reason) {
        return countStatusEvents(events, result, reason) > 0;
    }

    private static int countStatusEvents(List<LeaseTransferDiagnostics.Event> events,
            String result, String reason) {
        int count = 0;
        for (LeaseTransferDiagnostics.Event event : events) {
            if ("STATUS_POLL".equals(event.getEventType())
                    && result.equals(event.getResult())
                    && reason.equals(event.getReason()))
                count++;
        }
        return count;
    }

    private static final class RecordingDiagnosticSink implements LeaseTransferDiagnostics.Sink {
        private final List<LeaseTransferDiagnostics.Event> events =
                Collections.synchronizedList(new ArrayList<LeaseTransferDiagnostics.Event>());

        @Override
        public void rejected(LeaseTransferDiagnostics.Event event) {
            events.add(event);
        }

        @Override
        public void event(LeaseTransferDiagnostics.Event event) {
            events.add(event);
        }

        private List<LeaseTransferDiagnostics.Event> snapshot() {
            synchronized (events) {
                return new ArrayList<LeaseTransferDiagnostics.Event>(events);
            }
        }

        private boolean awaitStatus(String result, String reason, long timeoutSeconds) {
            long deadline = System.nanoTime() + TimeUnit.SECONDS.toNanos(timeoutSeconds);
            do {
                if (hasStatusEvent(snapshot(), result, reason))
                    return true;
                Thread.yield();
            }
            while (System.nanoTime() < deadline);
            return false;
        }
    }
}
