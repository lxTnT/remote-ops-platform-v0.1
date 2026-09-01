package org.apache.guacamole.remoteops;

import java.time.Instant;
import java.util.ArrayList;
import java.util.Collections;
import java.util.List;
import java.util.Queue;
import java.util.UUID;
import java.util.concurrent.ConcurrentLinkedQueue;
import java.util.concurrent.CountDownLatch;
import java.util.concurrent.TimeUnit;
import org.apache.guacamole.GuacamoleException;
import org.apache.guacamole.io.GuacamoleReader;
import org.apache.guacamole.io.GuacamoleWriter;
import org.apache.guacamole.net.GuacamoleSocket;
import org.apache.guacamole.protocol.GuacamoleInstruction;
import org.junit.Assert;
import org.junit.Test;

/** Regression coverage for transfer epochs on a reused formal RDP socket. */
public final class LeaseTransferStreamEpochTest {

    private static final String DRIVE_PATH =
            "/transfer/0123456789abcdef0123456789abcdef";

    @Test
    public void olderGlobalCancellationCannotCancelNewTransferOnSameSocket()
            throws Exception {
        String leaseId = UUID.randomUUID().toString();
        List<String> cancelledTransfers =
                Collections.synchronizedList(new ArrayList<String>());
        LeaseTransferEventBridge bridge = new LeaseTransferEventBridge(
                (context, kind, byteCount, reasonCode) -> {
                    if (kind == LeaseTransferEventBridge.EventKind.CANCEL)
                        cancelledTransfers.add(context.getTransferId());
                });
        LeaseTransferProtocol protocol = new LeaseTransferProtocol(
                new LeaseDrivePolicy(true, true, "RemoteOps 文件中转", DRIVE_PATH, true),
                bridge, leaseId, "operator-redacted");
        MemorySocket raw = new MemorySocket();
        LeaseTransferSocket socket = null;
        CountDownLatch cancellationPaused = new CountDownLatch(1);
        CountDownLatch releaseCancellation = new CountDownLatch(1);
        Thread globalCancellation = null;
        LeaseTransferRegistry.setTransfersEnabled(true);
        LeaseTransferRegistry.initializeLease(leaseId, true);
        try {
            socket = (LeaseTransferSocket) protocol.decorate(raw);
            Assert.assertTrue(protocol.observeServer(socket,
                    new GuacamoleInstruction("file", "1", "text/plain",
                            "old.txt")));
            Assert.assertEquals(1, protocol.activeTransferCount());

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
            globalCancellation = new Thread(() ->
                    LeaseTransferRegistry.cancelAllActive("old-global"));
            globalCancellation.start();
            Assert.assertTrue(cancellationPaused.await(2L, TimeUnit.SECONDS));

            long enabledVersion = Math.max(100L,
                    LeaseTransferRegistry.globalStateVersion() + 1L);
            LeaseTransferRegistry.applyTransferStatus(leaseId,
                    new TransferStatus(false, enabledVersion, true, "IN_USE", "OK",
                            Instant.now(), "GLOBAL"));
            Assert.assertTrue(LeaseTransferRegistry.isTransferAllowed(leaseId));

            // The direction gate permits one upload and one download on the
            // same socket. This models a new browser upload while the old
            // server download is still waiting for the stale cancellation.
            Assert.assertTrue(protocol.observeClient(socket,
                    new GuacamoleInstruction("file", "2", "text/plain",
                            "new.txt")));
            Assert.assertEquals(2, protocol.activeTransferCount());

            releaseCancellation.countDown();
            globalCancellation.join(2000L);
            Assert.assertFalse(globalCancellation.isAlive());
            Assert.assertEquals(Collections.singletonList("1"), cancelledTransfers);
            Assert.assertEquals(1, protocol.activeTransferCount());
            Assert.assertTrue(raw.containsInstruction("ack", "1"));
            Assert.assertFalse(raw.containsInstruction("end", "2"));
            Assert.assertEquals(1, LeaseTransferRegistry.liveSocketCount());
        }
        finally {
            releaseCancellation.countDown();
            if (globalCancellation != null && globalCancellation.isAlive())
                globalCancellation.interrupt();
            LeaseTransferRegistry.setGlobalCancellationSnapshotHookForTesting(null);
            if (socket != null && socket.isOpen())
                socket.close();
            LeaseTransferRegistry.setTransfersEnabled(true);
        }
    }

    @Test
    public void laterGlobalDisableCancelsNewEpochTransferWithoutClosingRdp()
            throws Exception {
        String leaseId = UUID.randomUUID().toString();
        List<String> cancelledTransfers =
                Collections.synchronizedList(new ArrayList<String>());
        LeaseTransferEventBridge bridge = new LeaseTransferEventBridge(
                (context, kind, byteCount, reasonCode) -> {
                    if (kind == LeaseTransferEventBridge.EventKind.CANCEL)
                        cancelledTransfers.add(context.getTransferId());
                });
        LeaseTransferProtocol protocol = new LeaseTransferProtocol(
                new LeaseDrivePolicy(true, true, "RemoteOps 文件中转", DRIVE_PATH, true),
                bridge, leaseId, "operator-redacted");
        MemorySocket raw = new MemorySocket();
        LeaseTransferSocket socket = null;
        LeaseTransferRegistry.setTransfersEnabled(true);
        LeaseTransferRegistry.initializeLease(leaseId, true);
        try {
            socket = (LeaseTransferSocket) protocol.decorate(raw);
            long enabledVersion = Math.max(100L,
                    LeaseTransferRegistry.globalStateVersion() + 1L);
            LeaseTransferRegistry.applyTransferStatus(leaseId,
                    new TransferStatus(false, enabledVersion, true, "IN_USE", "OK",
                            Instant.now(), "GLOBAL"));
            Assert.assertTrue(LeaseTransferRegistry.isTransferAllowed(leaseId));

            Assert.assertTrue(protocol.observeClient(socket,
                    new GuacamoleInstruction("file", "7", "text/plain",
                            "new-epoch.txt")));
            Assert.assertEquals(1, protocol.activeTransferCount());

            // A newer global unsafe snapshot is allowed to cancel this newer
            // transfer, but must retain the underlying RDP socket.
            LeaseTransferRegistry.applyTransferStatus(leaseId,
                    new TransferStatus(true, enabledVersion + 1L, false, "IN_USE",
                            "KILL_SWITCH", Instant.now(), "GLOBAL"));

            Assert.assertFalse(LeaseTransferRegistry.isTransferAllowed(leaseId));
            Assert.assertEquals(Collections.singletonList("7"), cancelledTransfers);
            Assert.assertEquals(0, protocol.activeTransferCount());
            Assert.assertTrue(raw.containsInstruction("end", "7"));
            Assert.assertTrue(raw.isOpen());
            Assert.assertEquals(1, LeaseTransferRegistry.liveSocketCount());
        }
        finally {
            if (socket != null && socket.isOpen())
                socket.close();
            LeaseTransferRegistry.setTransfersEnabled(true);
        }
    }

    private static final class MemorySocket implements GuacamoleSocket {
        private final List<GuacamoleInstruction> writes =
                Collections.synchronizedList(new ArrayList<GuacamoleInstruction>());
        private final Queue<GuacamoleInstruction> reads =
                new ConcurrentLinkedQueue<GuacamoleInstruction>();
        private final GuacamoleWriter writer = new MemoryWriter(writes);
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
                public GuacamoleInstruction readInstruction() throws GuacamoleException {
                    return reads.poll();
                }
            };
        }

        @Override
        public GuacamoleWriter getWriter() {
            return writer;
        }

        @Override
        public void close() {
            open = false;
        }

        @Override
        public boolean isOpen() {
            return open;
        }

        private boolean containsInstruction(String opcode, String stream) {
            synchronized (writes) {
                for (GuacamoleInstruction instruction : writes) {
                    if (opcode.equals(instruction.getOpcode())
                            && instruction.getArgs() != null
                            && instruction.getArgs().contains(stream))
                        return true;
                }
            }
            return false;
        }
    }

    private static final class MemoryWriter implements GuacamoleWriter {
        private final List<GuacamoleInstruction> writes;

        private MemoryWriter(List<GuacamoleInstruction> writes) {
            this.writes = writes;
        }

        @Override
        public void write(char[] chars, int offset, int length) {
            // This regression exercises the instruction seam directly.
        }

        @Override
        public void write(char[] chars) {
            write(chars, 0, chars.length);
        }

        @Override
        public void writeInstruction(GuacamoleInstruction instruction) {
            writes.add(instruction);
        }
    }
}
