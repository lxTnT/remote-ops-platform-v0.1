package org.apache.guacamole.remoteops;

import java.time.Instant;
import java.util.UUID;
import java.util.concurrent.Executors;
import java.util.concurrent.ScheduledExecutorService;
import java.util.concurrent.atomic.AtomicInteger;
import org.junit.Assert;
import org.junit.Test;

/** Monotonic and lease-scoped status-fence regression tests. */
public final class LeaseTransferStatusMonitorTest {

    @Test
    public void olderEnabledSnapshotCannotReopenAfterNewerDisabledSnapshot() {
        String lease = UUID.randomUUID().toString();
        LeaseTransferRegistry.setTransfersEnabled(true);
        LeaseTransferRegistry.initializeLease(lease, true);
        LeaseTransferRegistry.applyTransferStatus(
                lease, status(false, 12, true));
        LeaseTransferRegistry.applyTransferStatus(
                lease, status(true, 13, false));
        LeaseTransferRegistry.applyTransferStatus(
                lease, status(false, 12, true));

        Assert.assertFalse(LeaseTransferRegistry.isTransferAllowed(lease));
        Assert.assertTrue(LeaseTransferRegistry.globalStateVersion() >= 13L);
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
            LeaseTransferRegistry.applyTransferStatus(
                    firstLease, status(true, 15, false));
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
            LeaseTransferRegistry.applyTransferStatus(
                    firstLease, status(false, 17, false, "LEASE"));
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
            LeaseTransferStatusMonitor monitor = new LeaseTransferStatusMonitor(
                    firstLease,
                    () -> status(false, 16, true),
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
            LeaseTransferStatusMonitor monitor = new LeaseTransferStatusMonitor(
                    lease,
                    () -> status(false, 14, true, Instant.now().minusSeconds(60)),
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
            LeaseTransferRegistry.applyTransferStatus(
                    firstLease, status(false, 15, true, "GLOBAL"));
            Assert.assertTrue(LeaseTransferRegistry.isTransferAllowed(firstLease));
            Assert.assertTrue(LeaseTransferRegistry.isTransferAllowed(secondLease));

            LeaseTransferRegistry.applyTransferStatus(
                    firstLease, status(killSwitch, 14, false, "GLOBAL"));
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
