package org.apache.guacamole.remoteops;

import java.time.Clock;
import java.time.Duration;
import java.time.Instant;
import java.time.ZoneId;
import java.time.ZoneOffset;
import java.util.Collections;
import java.util.List;
import java.util.Queue;
import java.util.UUID;
import java.util.concurrent.AbstractExecutorService;
import java.util.concurrent.ConcurrentLinkedQueue;
import java.util.concurrent.ScheduledExecutorService;
import java.util.concurrent.ScheduledFuture;
import java.util.concurrent.TimeUnit;
import java.util.concurrent.atomic.AtomicInteger;
import org.apache.guacamole.GuacamoleException;
import org.apache.guacamole.io.GuacamoleReader;
import org.apache.guacamole.io.GuacamoleWriter;
import org.apache.guacamole.net.GuacamoleSocket;
import org.apache.guacamole.protocol.GuacamoleInstruction;
import org.junit.Assert;
import org.junit.Test;

/** Follow-up runtime-gate regressions for monitor identity and full admission. */
public final class LeaseTransferRuntimeGateFollowupTest {

    private static final String DRIVE_PATH =
            "/transfer/0123456789abcdef0123456789abcdef";
    private static final Instant START = Instant.parse("2026-09-05T00:00:00Z");

    @Test
    public void transientFailureRecoveryUsesRealMonitorRegistryAndSocket()
            throws Exception {
        String leaseId = UUID.randomUUID().toString();
        MutableClock clock = new MutableClock(START);
        ManualScheduler scheduler = new ManualScheduler();
        AtomicInteger polls = new AtomicInteger();
        long version = Math.max(100L,
                LeaseTransferRegistry.globalStateVersion() + 1L);
        LeaseTransferStatusMonitor monitor = new LeaseTransferStatusMonitor(
                leaseId,
                () -> {
                    int poll = polls.incrementAndGet();
                    if (poll == 1)
                        return status(false, version, true, clock.instant(), "GLOBAL");
                    if (poll == 2)
                        throw new IllegalStateException("transient status failure");
                    return status(false, version, true, clock.instant(), "GLOBAL");
                },
                scheduler, 1000L, clock);
        LeaseTransferProtocol protocol = new LeaseTransferProtocol(
                new LeaseDrivePolicy(true, false, LeaseDrivePolicy.DEFAULT_DRIVE_NAME,
                        DRIVE_PATH, true),
                new LeaseTransferEventBridge((context, kind, bytes, reason) -> { }),
                leaseId, "operator-redacted", System::nanoTime,
                LeaseTransferInterpreter.DEFAULT_METADATA_TERMINAL_CAPACITY,
                LeaseTransferInterpreter.DEFAULT_METADATA_TERMINAL_TTL_NANOS,
                LeaseTransferDiagnostics.disabled(), null, monitor);
        LeaseTransferRegistry.setTransfersEnabled(true);
        LeaseTransferRegistry.initializeLease(leaseId, true);
        LeaseTransferSocket socket = null;
        try {
            socket = (LeaseTransferSocket) protocol.decorate(new MemorySocket());
            Assert.assertTrue("initial monitor snapshot must admit transfer",
                    LeaseTransferRegistry.isTransferAllowed(leaseId));

            scheduler.runNext();
            Assert.assertFalse("status outage must fence new transfers",
                    LeaseTransferRegistry.isTransferAllowed(leaseId));
            Assert.assertEquals("FILE_TRANSFER_STATUS_UNAVAILABLE",
                    LeaseTransferRegistry.transferRejectionReason(leaseId));
            Assert.assertTrue("RDP socket must remain open during transfer fence",
                    socket.isOpen());
            Assert.assertFalse(protocol.observeClient(socket,
                    new GuacamoleInstruction("file", "0", "text/plain", "blocked.txt")));
            GuacamoleInstruction abort = socket.pollQueuedAbort();
            Assert.assertNotNull(abort);
            Assert.assertEquals("FILE_TRANSFER_STATUS_UNAVAILABLE", abort.getArgs().get(1));
            Assert.assertTrue(socket.isOpen());

            clock.advance(Duration.ofSeconds(1L));
            scheduler.runNext();
            Assert.assertTrue("same-version fresh GLOBAL status must recover",
                    LeaseTransferRegistry.isTransferAllowed(leaseId));
            Assert.assertNull(LeaseTransferRegistry.transferRejectionReason(leaseId));

            Assert.assertTrue(protocol.observeClient(socket,
                    new GuacamoleInstruction("file", "1", "text/plain", "recovered.txt")));
            Assert.assertTrue(protocol.observeClient(socket,
                    new GuacamoleInstruction("blob", "1", "aGk=")));
            Assert.assertTrue(protocol.observeClient(socket,
                    new GuacamoleInstruction("end", "1")));
            Assert.assertTrue(protocol.observeServer(socket,
                    new GuacamoleInstruction("ack", "1", "ok", "0")));
            Assert.assertTrue("successful transfer must not close RDP",
                    socket.isOpen());
        }
        finally {
            if (socket != null && socket.isOpen())
                socket.close();
            LeaseTransferRegistry.setTransfersEnabled(true);
            scheduler.shutdownNow();
        }
    }

    @Test
    public void lateLeaseRejectionFromClosedOldMonitorCannotCancelNewSocket()
            throws Exception {
        String leaseId = UUID.randomUUID().toString();
        ManualScheduler oldScheduler = new ManualScheduler();
        ManualScheduler newScheduler = new ManualScheduler();
        java.util.concurrent.CountDownLatch oldApplicationEntered =
                new java.util.concurrent.CountDownLatch(1);
        java.util.concurrent.CountDownLatch releaseOldApplication =
                new java.util.concurrent.CountDownLatch(1);
        java.util.concurrent.atomic.AtomicBoolean blockFirstApplication =
                new java.util.concurrent.atomic.AtomicBoolean(true);
        AtomicInteger newCancelled = new AtomicInteger();
        AtomicReferenceFailure failure = new AtomicReferenceFailure();
        LeaseTransferRegistry.setTransfersEnabled(true);
        LeaseTransferRegistry.initializeLease(leaseId, true);
        long version = Math.max(100L,
                LeaseTransferRegistry.globalStateVersion() + 1L);
        LeaseTransferRegistry.applyTransferStatus(leaseId,
                status(false, version, true, START, "GLOBAL"));
        LeaseTransferStatusMonitor oldMonitor = new LeaseTransferStatusMonitor(
                leaseId,
                () -> {
                    return status(false, version, false, START.plusSeconds(1L), "LEASE");
                },
                oldScheduler, 1000L, Clock.fixed(START.plusSeconds(1L), ZoneId.of("UTC")));
        LeaseTransferStatusMonitor newMonitor = new LeaseTransferStatusMonitor(
                leaseId,
                () -> status(false, version, true, START.plusSeconds(1L), "GLOBAL"),
                newScheduler, 1000L, Clock.fixed(START.plusSeconds(1L), ZoneId.of("UTC")));
        Thread oldPoll = new Thread(() -> {
            try {
                oldMonitor.start();
            }
            catch (Throwable exception) {
                failure.value = exception;
            }
        });
        LeaseTransferRegistry.setStatusApplicationHookForTesting(() -> {
            if (blockFirstApplication.compareAndSet(true, false)) {
                oldApplicationEntered.countDown();
                try {
                    if (!releaseOldApplication.await(2L, TimeUnit.SECONDS))
                        throw new AssertionError("old application was not released");
                }
                catch (InterruptedException exception) {
                    Thread.currentThread().interrupt();
                    throw new AssertionError("old application was interrupted", exception);
                }
            }
        });
        Thread closeOldMonitor = new Thread(oldMonitor::close);
        LeaseTransferRegistry.Target newTarget = target(leaseId, newCancelled);
        try {
            oldPoll.start();
            Assert.assertTrue(oldApplicationEntered.await(2L, TimeUnit.SECONDS));

            // The new connection supersedes the old monitor before the old
            // response is allowed to touch the registry. Its real monitor
            // establishes a healthy global snapshot and the new socket is then
            // registered. close() waits behind the old in-flight check, so the
            // registry generation check is the first and decisive guard.
            newMonitor.start();
            LeaseTransferRegistry.register(newTarget);
            closeOldMonitor.start();
            releaseOldApplication.countDown();
            oldPoll.join(2000L);
            closeOldMonitor.join(2000L);
            Assert.assertFalse(oldPoll.isAlive());
            Assert.assertFalse(closeOldMonitor.isAlive());
            Assert.assertNull(failure.value);
            Assert.assertTrue(LeaseTransferRegistry.isTransferAllowed(leaseId));
            Assert.assertEquals("late old LEASE refusal must not cancel new socket",
                    0, newCancelled.get());
        }
        finally {
            releaseOldApplication.countDown();
            if (oldPoll.isAlive())
                oldPoll.interrupt();
            if (closeOldMonitor.isAlive())
                closeOldMonitor.interrupt();
            LeaseTransferRegistry.setStatusApplicationHookForTesting(null);
            oldMonitor.close();
            newMonitor.close();
            LeaseTransferRegistry.unregister(newTarget);
            LeaseTransferRegistry.setTransfersEnabled(true);
            oldScheduler.shutdownNow();
            newScheduler.shutdownNow();
        }
    }

    @Test
    public void acceptedLeaseRejectionDispatchCancelsOldStreamNotNewStream()
            throws Exception {
        String leaseId = UUID.randomUUID().toString();
        ManualScheduler oldScheduler = new ManualScheduler();
        ManualScheduler newScheduler = new ManualScheduler();
        java.util.concurrent.CountDownLatch cancellationEntered =
                new java.util.concurrent.CountDownLatch(1);
        java.util.concurrent.CountDownLatch releaseCancellation =
                new java.util.concurrent.CountDownLatch(1);
        java.util.concurrent.atomic.AtomicBoolean blockFirstCancellation =
                new java.util.concurrent.atomic.AtomicBoolean(true);
        AtomicInteger oldCancelled = new AtomicInteger();
        AtomicInteger newCancelled = new AtomicInteger();
        AtomicReferenceFailure failure = new AtomicReferenceFailure();
        LeaseTransferRegistry.setTransfersEnabled(true);
        LeaseTransferRegistry.initializeLease(leaseId, true);
        long version = Math.max(100L,
                LeaseTransferRegistry.globalStateVersion() + 1L);
        LeaseTransferRegistry.Target oldTarget = target(leaseId, oldCancelled);
        LeaseTransferRegistry.register(oldTarget);
        LeaseTransferStatusMonitor oldMonitor = new LeaseTransferStatusMonitor(
                leaseId,
                () -> status(false, version, false, START.plusSeconds(1L), "LEASE"),
                oldScheduler, 1000L,
                Clock.fixed(START.plusSeconds(1L), ZoneOffset.UTC));
        LeaseTransferStatusMonitor newMonitor = new LeaseTransferStatusMonitor(
                leaseId,
                () -> status(false, version, true, START.plusSeconds(2L), "GLOBAL"),
                newScheduler, 1000L,
                Clock.fixed(START.plusSeconds(2L), ZoneOffset.UTC));
        LeaseTransferRegistry.setLeaseCancellationBeforeDispatchHookForTesting(() -> {
            if (blockFirstCancellation.compareAndSet(true, false)) {
                cancellationEntered.countDown();
                try {
                    if (!releaseCancellation.await(2L, TimeUnit.SECONDS))
                        throw new AssertionError("lease cancellation was not released");
                }
                catch (InterruptedException exception) {
                    Thread.currentThread().interrupt();
                    throw new AssertionError("lease cancellation was interrupted", exception);
                }
            }
        });
        Thread oldPoll = new Thread(() -> {
            try {
                oldMonitor.start();
            }
            catch (Throwable exception) {
                failure.value = exception;
            }
        });
        LeaseTransferRegistry.Target newTarget = target(leaseId, newCancelled);
        try {
            oldPoll.start();
            Assert.assertTrue("old refusal must reach post-commit window",
                    cancellationEntered.await(2L, TimeUnit.SECONDS));

            // The old refusal is already committed. A replacement monitor and
            // socket may therefore arrive before its cancellation callback is
            // dispatched; only the pre-existing target is eligible.
            newMonitor.start();
            LeaseTransferRegistry.register(newTarget);
            releaseCancellation.countDown();
            oldPoll.join(2000L);
            Assert.assertFalse(oldPoll.isAlive());
            Assert.assertNull(failure.value);
            Assert.assertEquals("accepted old refusal must cancel old stream",
                    1, oldCancelled.get());
            Assert.assertEquals("old refusal must not cancel new stream",
                    0, newCancelled.get());
        }
        finally {
            releaseCancellation.countDown();
            if (oldPoll.isAlive())
                oldPoll.interrupt();
            LeaseTransferRegistry.setLeaseCancellationBeforeDispatchHookForTesting(null);
            oldMonitor.close();
            newMonitor.close();
            LeaseTransferRegistry.unregister(oldTarget);
            LeaseTransferRegistry.unregister(newTarget);
            LeaseTransferRegistry.setTransfersEnabled(true);
            oldScheduler.shutdownNow();
            newScheduler.shutdownNow();
        }
    }

    private static TransferStatus status(boolean kill, long version, boolean allowed,
            Instant observedAt, String scope) {
        return new TransferStatus(kill, version, allowed, "IN_USE", "OK", observedAt, scope);
    }

    private static LeaseTransferRegistry.Target target(
            String leaseId, AtomicInteger cancelled) {
        return new LeaseTransferRegistry.Target() {
            @Override
            public void cancelActive(String reason) {
                cancelled.incrementAndGet();
            }

            @Override
            public String transferLeaseId() {
                return leaseId;
            }
        };
    }

    private static final class AtomicReferenceFailure {
        private volatile Throwable value;
    }

    private static final class MutableClock extends Clock {
        private Instant value;

        private MutableClock(Instant initial) {
            value = initial;
        }

        @Override
        public ZoneId getZone() {
            return ZoneOffset.UTC;
        }

        @Override
        public Clock withZone(ZoneId zone) {
            return this;
        }

        @Override
        public Instant instant() {
            return value;
        }

        private void advance(Duration amount) {
            value = value.plus(amount);
        }
    }

    /** Scheduler seam: tests run exactly the captured fixed-delay poll. */
    private static final class ManualScheduler extends AbstractExecutorService
            implements ScheduledExecutorService {
        private Runnable command;
        private boolean shutdown;
        private final ManualFuture future = new ManualFuture();

        @Override
        public ScheduledFuture<?> scheduleWithFixedDelay(Runnable next,
                long initialDelay, long delay, TimeUnit unit) {
            if (shutdown)
                throw new java.util.concurrent.RejectedExecutionException("scheduler stopped");
            if (next == null || initialDelay < 0L || delay <= 0L || unit == null)
                throw new IllegalArgumentException("invalid manual schedule");
            command = next;
            return future;
        }

        private void runNext() {
            Assert.assertNotNull("monitor did not schedule a poll", command);
            command.run();
        }

        @Override
        public void execute(Runnable next) {
            if (shutdown)
                throw new java.util.concurrent.RejectedExecutionException("scheduler stopped");
            next.run();
        }

        @Override
        public ScheduledFuture<?> schedule(Runnable next, long delay, TimeUnit unit) {
            throw new UnsupportedOperationException();
        }

        @Override
        public <V> ScheduledFuture<V> schedule(java.util.concurrent.Callable<V> next,
                long delay, TimeUnit unit) {
            throw new UnsupportedOperationException();
        }

        @Override
        public ScheduledFuture<?> scheduleAtFixedRate(Runnable next, long initialDelay,
                long period, TimeUnit unit) {
            throw new UnsupportedOperationException();
        }

        @Override
        public void shutdown() {
            shutdown = true;
        }

        @Override
        public List<Runnable> shutdownNow() {
            shutdown = true;
            return Collections.emptyList();
        }

        @Override
        public boolean isShutdown() {
            return shutdown;
        }

        @Override
        public boolean isTerminated() {
            return shutdown;
        }

        @Override
        public boolean awaitTermination(long timeout, TimeUnit unit) {
            return shutdown;
        }

        private static final class ManualFuture implements ScheduledFuture<Object> {
            private boolean cancelled;

            @Override
            public long getDelay(TimeUnit unit) {
                return 0L;
            }

            @Override
            public int compareTo(java.util.concurrent.Delayed other) {
                return 0;
            }

            @Override
            public boolean cancel(boolean mayInterruptIfRunning) {
                cancelled = true;
                return true;
            }

            @Override
            public boolean isCancelled() {
                return cancelled;
            }

            @Override
            public boolean isDone() {
                return cancelled;
            }

            @Override
            public Object get() {
                return null;
            }

            @Override
            public Object get(long timeout, TimeUnit unit) {
                return null;
            }
        }
    }

    private static final class MemorySocket implements GuacamoleSocket {
        private final Queue<GuacamoleInstruction> reads =
                new ConcurrentLinkedQueue<GuacamoleInstruction>();
        private volatile boolean open = true;

        @Override
        public String getProtocol() {
            return "rdp";
        }

        @Override
        public GuacamoleReader getReader() {
            return new GuacamoleReader() {
                @Override
                public boolean available() {
                    return !reads.isEmpty();
                }

                @Override
                public char[] read() throws GuacamoleException {
                    GuacamoleInstruction instruction = readInstruction();
                    return instruction == null ? null : instruction.toString().toCharArray();
                }

                @Override
                public GuacamoleInstruction readInstruction() {
                    return reads.poll();
                }
            };
        }

        @Override
        public GuacamoleWriter getWriter() {
            return new GuacamoleWriter() {
                @Override
                public void write(char[] chars, int offset, int length) {
                    // This test asserts admission and tunnel lifetime only.
                }

                @Override
                public void write(char[] chars) {
                    write(chars, 0, chars.length);
                }

                @Override
                public void writeInstruction(GuacamoleInstruction instruction) {
                    // This test does not need to replay guacd output.
                }
            };
        }

        @Override
        public void close() {
            open = false;
        }

        @Override
        public boolean isOpen() {
            return open;
        }
    }
}
