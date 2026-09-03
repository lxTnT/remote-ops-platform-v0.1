package org.apache.guacamole.remoteops;

import java.util.ArrayList;
import java.util.Collections;
import java.util.List;
import java.util.Queue;
import java.util.UUID;
import java.util.concurrent.ConcurrentLinkedQueue;
import org.apache.guacamole.GuacamoleException;
import org.apache.guacamole.io.GuacamoleReader;
import org.apache.guacamole.io.GuacamoleWriter;
import org.apache.guacamole.net.GuacamoleSocket;
import org.apache.guacamole.protocol.GuacamoleInstruction;
import org.junit.Assert;
import org.junit.Test;

/**
 * Versioned pre-FE-012-10 RED fixture.  This source intentionally uses only
 * the constructor and protocol surface that exists at b7d1c0f.  It is copied
 * into the old checkout for one run and is not part of the production tree.
 */
public final class Fe012010LegacyStreamZeroIdentityRedTest {

    private static final String DRIVE_PATH =
            "/transfer/0123456789abcdef0123456789abcdef";

    @Test
    public void streamZeroMustNotBeBusinessIdentity() throws Exception {
        String leaseId = UUID.randomUUID().toString();
        List<String> firstIds =
                Collections.synchronizedList(new ArrayList<String>());
        List<String> secondIds =
                Collections.synchronizedList(new ArrayList<String>());
        LeaseTransferEventBridge firstBridge = new LeaseTransferEventBridge(
                (context, kind, byteCount, reasonCode) -> {
                    if (kind == LeaseTransferEventBridge.EventKind.START)
                        firstIds.add(context.getTransferId());
                });
        LeaseTransferEventBridge secondBridge = new LeaseTransferEventBridge(
                (context, kind, byteCount, reasonCode) -> {
                    if (kind == LeaseTransferEventBridge.EventKind.START)
                        secondIds.add(context.getTransferId());
                });
        LeaseDrivePolicy policy = new LeaseDrivePolicy(
                true, true, "RemoteOps 文件中转", DRIVE_PATH, true);
        LeaseTransferProtocol firstProtocol = new LeaseTransferProtocol(
                policy, firstBridge, leaseId, "operator-redacted");
        LeaseTransferProtocol secondProtocol = new LeaseTransferProtocol(
                policy, secondBridge, leaseId, "operator-redacted");
        LeaseTransferSocket firstSocket = null;
        LeaseTransferSocket secondSocket = null;
        LeaseTransferRegistry.setTransfersEnabled(true);
        LeaseTransferRegistry.initializeLease(leaseId, true);
        try {
            firstSocket = (LeaseTransferSocket) firstProtocol.decorate(new MemorySocket());
            secondSocket = (LeaseTransferSocket) secondProtocol.decorate(new MemorySocket());
            Assert.assertTrue(firstProtocol.observeClient(firstSocket,
                    new GuacamoleInstruction("file", "0", "text/plain", "first.txt")));
            Assert.assertTrue(secondProtocol.observeClient(secondSocket,
                    new GuacamoleInstruction("file", "0", "text/plain", "second.txt")));

            Assert.assertEquals(1, firstIds.size());
            Assert.assertEquals(1, secondIds.size());
            // This is the desired invariant.  b7d1c0f fails here because the
            // legacy implementation stores the protocol stream as transfer_id.
            Assert.assertNotEquals("stream=0 must produce a fresh business transfer ID",
                    firstIds.get(0), secondIds.get(0));
        }
        finally {
            if (firstSocket != null && firstSocket.isOpen())
                firstSocket.close();
            if (secondSocket != null && secondSocket.isOpen())
                secondSocket.close();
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
    }

    private static final class MemoryWriter implements GuacamoleWriter {
        private final List<GuacamoleInstruction> writes;

        private MemoryWriter(List<GuacamoleInstruction> writes) {
            this.writes = writes;
        }

        @Override
        public void write(char[] chars, int offset, int length) {
            // The fixture exercises the instruction seam directly.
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
