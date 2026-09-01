package org.apache.guacamole.remoteops;

import java.time.Instant;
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
            Assert.assertEquals(1, cancelled.get());
            monitor.close();
        }
        finally {
            LeaseTransferRegistry.unregister(target);
            LeaseTransferRegistry.setTransfersEnabled(true);
            executor.shutdownNow();
        }
    }

    private static TransferStatus status(boolean kill, long version, boolean allowed) {
        return status(kill, version, allowed, Instant.now());
    }

    private static TransferStatus status(
            boolean kill, long version, boolean allowed, Instant observedAt) {
        return new TransferStatus(kill, version, allowed, "IN_USE", "OK", observedAt, "GLOBAL");
    }

    private static TransferStatus status(
            boolean kill, long version, boolean allowed, String scope) {
        return new TransferStatus(kill, version, allowed, "IN_USE", "OK", Instant.now(), scope);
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
}
