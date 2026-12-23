package org.apache.guacamole.remoteops;

import java.time.Instant;
import java.util.ArrayDeque;
import java.util.ArrayList;
import java.util.Arrays;
import java.util.Collections;
import java.util.List;
import java.util.Queue;
import java.util.UUID;
import java.util.concurrent.ConcurrentLinkedQueue;
import java.util.concurrent.CountDownLatch;
import java.util.concurrent.Executors;
import java.util.concurrent.ScheduledExecutorService;
import java.util.concurrent.TimeUnit;
import java.util.concurrent.atomic.AtomicBoolean;
import java.util.concurrent.atomic.AtomicReference;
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
    private static final String FILESYSTEM_INDEX_MIME =
            "application/vnd.glyptodon.guacamole.stream-index+json";

    @Test
    public void olderGlobalCancellationCannotCancelNewTransferOnSameSocket()
            throws Exception {
        String leaseId = UUID.randomUUID().toString();
        List<String> startedTransfers =
                Collections.synchronizedList(new ArrayList<String>());
        List<String> cancelledTransfers =
                Collections.synchronizedList(new ArrayList<String>());
        LeaseTransferEventBridge bridge = new LeaseTransferEventBridge(
                (context, kind, byteCount, reasonCode) -> {
                    if (kind == LeaseTransferEventBridge.EventKind.START)
                        startedTransfers.add(context.getTransferId());
                    else if (kind == LeaseTransferEventBridge.EventKind.CANCEL)
                        cancelledTransfers.add(context.getTransferId());
                });
        LeaseTransferProtocol protocol = new LeaseTransferProtocol(
                new LeaseDrivePolicy(true, true,
                        LeaseDrivePolicy.DEFAULT_DRIVE_NAME, DRIVE_PATH, true),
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
            Assert.assertEquals(2, startedTransfers.size());
            Assert.assertEquals(Collections.singletonList(startedTransfers.get(0)),
                    cancelledTransfers);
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
        List<String> startedTransfers =
                Collections.synchronizedList(new ArrayList<String>());
        List<String> cancelledTransfers =
                Collections.synchronizedList(new ArrayList<String>());
        LeaseTransferEventBridge bridge = new LeaseTransferEventBridge(
                (context, kind, byteCount, reasonCode) -> {
                    if (kind == LeaseTransferEventBridge.EventKind.START)
                        startedTransfers.add(context.getTransferId());
                    else if (kind == LeaseTransferEventBridge.EventKind.CANCEL)
                        cancelledTransfers.add(context.getTransferId());
                });
        LeaseTransferProtocol protocol = new LeaseTransferProtocol(
                new LeaseDrivePolicy(true, true,
                        LeaseDrivePolicy.DEFAULT_DRIVE_NAME, DRIVE_PATH, true),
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
            Assert.assertEquals(1, startedTransfers.size());
            Assert.assertEquals(Collections.singletonList(startedTransfers.get(0)),
                    cancelledTransfers);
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

    @Test
    public void sameLeaseDifferentTunnelsMayReuseStreamZeroWithDistinctBusinessIds()
            throws Exception {
        String leaseId = UUID.randomUUID().toString();
        UUID firstBusinessId = UUID.fromString(
                "11111111-1111-4111-8111-111111111111");
        UUID secondBusinessId = UUID.fromString(
                "22222222-2222-4222-8222-222222222222");
        List<String> firstEventIds =
                Collections.synchronizedList(new ArrayList<String>());
        List<LeaseTransferEventBridge.EventKind> firstEventKinds =
                Collections.synchronizedList(
                        new ArrayList<LeaseTransferEventBridge.EventKind>());
        List<String> secondEventIds =
                Collections.synchronizedList(new ArrayList<String>());
        List<LeaseTransferEventBridge.EventKind> secondEventKinds =
                Collections.synchronizedList(
                        new ArrayList<LeaseTransferEventBridge.EventKind>());
        LeaseTransferEventBridge firstBridge = new LeaseTransferEventBridge(
                (context, kind, byteCount, reasonCode) -> {
                    firstEventIds.add(context.getTransferId());
                    firstEventKinds.add(kind);
                });
        LeaseTransferEventBridge secondBridge = new LeaseTransferEventBridge(
                (context, kind, byteCount, reasonCode) -> {
                    secondEventIds.add(context.getTransferId());
                    secondEventKinds.add(kind);
                });
        LeaseDrivePolicy policy = new LeaseDrivePolicy(
                true, true, LeaseDrivePolicy.DEFAULT_DRIVE_NAME, DRIVE_PATH, true);
        LeaseTransferProtocol firstProtocol = new LeaseTransferProtocol(
                policy, firstBridge, leaseId, "operator-redacted", System::nanoTime,
                LeaseTransferInterpreter.DEFAULT_METADATA_TERMINAL_CAPACITY,
                LeaseTransferInterpreter.DEFAULT_METADATA_TERMINAL_TTL_NANOS,
                LeaseTransferDiagnostics.loggingSink(), null, null,
                () -> firstBusinessId);
        LeaseTransferProtocol secondProtocol = new LeaseTransferProtocol(
                policy, secondBridge, leaseId, "operator-redacted", System::nanoTime,
                LeaseTransferInterpreter.DEFAULT_METADATA_TERMINAL_CAPACITY,
                LeaseTransferInterpreter.DEFAULT_METADATA_TERMINAL_TTL_NANOS,
                LeaseTransferDiagnostics.loggingSink(), null, null,
                () -> secondBusinessId);
        LeaseTransferSocket firstSocket = null;
        LeaseTransferSocket secondSocket = null;
        LeaseTransferRegistry.setTransfersEnabled(true);
        LeaseTransferRegistry.initializeLease(leaseId, true);
        try {
            firstSocket = (LeaseTransferSocket) firstProtocol.decorate(new MemorySocket());
            secondSocket = (LeaseTransferSocket) secondProtocol.decorate(new MemorySocket());
            completeUpload(firstProtocol, firstSocket, "0", "first.txt");
            completeUpload(secondProtocol, secondSocket, "0", "second.txt");

            Assert.assertEquals(2, firstEventIds.size());
            Assert.assertEquals(2, secondEventIds.size());
            Assert.assertNotEquals("protocol stream numbers must not be business IDs",
                    firstEventIds.get(0), secondEventIds.get(0));
            Assert.assertEquals(firstBusinessId.toString(), firstEventIds.get(0));
            Assert.assertEquals(secondBusinessId.toString(), secondEventIds.get(0));
            Assert.assertEquals(Arrays.asList(firstEventIds.get(0), firstEventIds.get(0)),
                    firstEventIds);
            Assert.assertEquals(Arrays.asList(secondEventIds.get(0), secondEventIds.get(0)),
                    secondEventIds);
            Assert.assertEquals(Arrays.asList(
                    LeaseTransferEventBridge.EventKind.START,
                    LeaseTransferEventBridge.EventKind.COMPLETE), firstEventKinds);
            Assert.assertEquals(Arrays.asList(
                    LeaseTransferEventBridge.EventKind.START,
                    LeaseTransferEventBridge.EventKind.COMPLETE), secondEventKinds);
            Assert.assertEquals(0, firstProtocol.activeTransferCount());
            Assert.assertEquals(0, secondProtocol.activeTransferCount());
        }
        finally {
            if (firstSocket != null && firstSocket.isOpen())
                firstSocket.close();
            if (secondSocket != null && secondSocket.isOpen())
                secondSocket.close();
            LeaseTransferRegistry.setTransfersEnabled(true);
        }
    }

    @Test
    public void generatedBusinessIdIsStableAcrossTransferLifecycleAndChangesOnReuse()
            throws Exception {
        String leaseId = UUID.randomUUID().toString();
        UUID firstId = UUID.fromString("11111111-1111-4111-8111-111111111111");
        UUID secondId = UUID.fromString("22222222-2222-4222-8222-222222222222");
        Queue<UUID> generated = new ArrayDeque<UUID>(Arrays.asList(firstId, secondId));
        List<String> eventIds = Collections.synchronizedList(new ArrayList<String>());
        List<LeaseTransferEventBridge.EventKind> eventKinds =
                Collections.synchronizedList(
                        new ArrayList<LeaseTransferEventBridge.EventKind>());
        LeaseTransferEventBridge bridge = new LeaseTransferEventBridge(
                (context, kind, byteCount, reasonCode) -> {
                    eventIds.add(context.getTransferId());
                    eventKinds.add(kind);
                });
        LeaseTransferProtocol protocol = new LeaseTransferProtocol(
                new LeaseDrivePolicy(true, true,
                        LeaseDrivePolicy.DEFAULT_DRIVE_NAME, DRIVE_PATH, true),
                bridge, leaseId, "operator-redacted", System::nanoTime,
                LeaseTransferInterpreter.DEFAULT_METADATA_TERMINAL_CAPACITY,
                LeaseTransferInterpreter.DEFAULT_METADATA_TERMINAL_TTL_NANOS,
                LeaseTransferDiagnostics.loggingSink(), null, null, generated::remove);
        LeaseTransferSocket socket = null;
        LeaseTransferRegistry.setTransfersEnabled(true);
        LeaseTransferRegistry.initializeLease(leaseId, true);
        try {
            socket = (LeaseTransferSocket) protocol.decorate(new MemorySocket());
            completeUpload(protocol, socket, "0", "first.txt");
            completeUpload(protocol, socket, "0", "second.txt");

            Assert.assertEquals(Arrays.asList(firstId.toString(), firstId.toString(),
                    secondId.toString(), secondId.toString()), eventIds);
            Assert.assertEquals(Arrays.asList(
                    LeaseTransferEventBridge.EventKind.START,
                    LeaseTransferEventBridge.EventKind.COMPLETE,
                    LeaseTransferEventBridge.EventKind.START,
                    LeaseTransferEventBridge.EventKind.COMPLETE), eventKinds);
            Assert.assertEquals(0, protocol.activeTransferCount());
        }
        finally {
            if (socket != null && socket.isOpen())
                socket.close();
            LeaseTransferRegistry.setTransfersEnabled(true);
        }
    }

    @Test
    public void generatedBusinessIdIsStableForFailureAndCancellation()
            throws Exception {
        String leaseId = UUID.randomUUID().toString();
        UUID failedId = UUID.fromString("44444444-4444-4444-8444-444444444444");
        UUID cancelledId = UUID.fromString("55555555-5555-4555-8555-555555555555");
        Queue<UUID> generated = new ArrayDeque<UUID>(Arrays.asList(failedId, cancelledId));
        List<String> eventIds = Collections.synchronizedList(new ArrayList<String>());
        List<LeaseTransferEventBridge.EventKind> eventKinds =
                Collections.synchronizedList(
                        new ArrayList<LeaseTransferEventBridge.EventKind>());
        LeaseTransferEventBridge bridge = new LeaseTransferEventBridge(
                (context, kind, byteCount, reasonCode) -> {
                    eventIds.add(context.getTransferId());
                    eventKinds.add(kind);
                });
        LeaseTransferProtocol protocol = new LeaseTransferProtocol(
                new LeaseDrivePolicy(true, true,
                        LeaseDrivePolicy.DEFAULT_DRIVE_NAME, DRIVE_PATH, true),
                bridge, leaseId, "operator-redacted", System::nanoTime,
                LeaseTransferInterpreter.DEFAULT_METADATA_TERMINAL_CAPACITY,
                LeaseTransferInterpreter.DEFAULT_METADATA_TERMINAL_TTL_NANOS,
                LeaseTransferDiagnostics.loggingSink(), null, null, generated::remove);
        LeaseTransferSocket socket = null;
        LeaseTransferRegistry.setTransfersEnabled(true);
        LeaseTransferRegistry.initializeLease(leaseId, true);
        try {
            socket = (LeaseTransferSocket) protocol.decorate(new MemorySocket());
            Assert.assertTrue(protocol.observeClient(socket,
                    new GuacamoleInstruction("file", "1", "text/plain", "failed.txt")));
            try {
                protocol.observeClient(socket,
                        new GuacamoleInstruction("blob", "1", "not-base64"));
                Assert.fail("invalid upload data must fail the current transfer");
            }
            catch (GuacamoleException expected) {
                Assert.assertEquals("INVALID_BLOB_BASE64", expected.getMessage());
            }

            Assert.assertTrue(protocol.observeClient(socket,
                    new GuacamoleInstruction("file", "2", "text/plain", "cancelled.txt")));
            protocol.cancelSocket(socket, "TEST_CANCEL");

            Assert.assertEquals(Arrays.asList(failedId.toString(), failedId.toString(),
                    cancelledId.toString(), cancelledId.toString()), eventIds);
            Assert.assertEquals(Arrays.asList(
                    LeaseTransferEventBridge.EventKind.START,
                    LeaseTransferEventBridge.EventKind.FAIL,
                    LeaseTransferEventBridge.EventKind.START,
                    LeaseTransferEventBridge.EventKind.CANCEL), eventKinds);
            Assert.assertEquals(0, protocol.activeTransferCount());
        }
        finally {
            if (socket != null && socket.isOpen())
                socket.close();
            LeaseTransferRegistry.setTransfersEnabled(true);
        }
    }

    @Test
    public void unavailableBusinessIdAbortsOnlyTheCurrentStream()
            throws Exception {
        String leaseId = UUID.randomUUID().toString();
        LeaseTransferProtocol protocol = new LeaseTransferProtocol(
                new LeaseDrivePolicy(true, true,
                        LeaseDrivePolicy.DEFAULT_DRIVE_NAME, DRIVE_PATH, true),
                new LeaseTransferEventBridge((context, kind, byteCount, reasonCode) -> {
                    Assert.fail("an unavailable business ID must not emit an audit event");
                }), leaseId, "operator-redacted", System::nanoTime,
                LeaseTransferInterpreter.DEFAULT_METADATA_TERMINAL_CAPACITY,
                LeaseTransferInterpreter.DEFAULT_METADATA_TERMINAL_TTL_NANOS,
                LeaseTransferDiagnostics.loggingSink(), null, null, () -> {
                    throw new IllegalStateException("generator unavailable");
                });
        MemorySocket raw = new MemorySocket();
        LeaseTransferSocket socket = null;
        LeaseTransferRegistry.setTransfersEnabled(true);
        LeaseTransferRegistry.initializeLease(leaseId, true);
        try {
            socket = (LeaseTransferSocket) protocol.decorate(raw);
            Assert.assertFalse(protocol.observeClient(socket,
                    new GuacamoleInstruction("file", "0", "text/plain", "blocked.txt")));
            Assert.assertEquals(0, protocol.activeTransferCount());
            Assert.assertTrue(raw.containsInstruction("end", "0"));
            GuacamoleInstruction browserAbort = socket.pollQueuedAbort();
            Assert.assertNotNull(browserAbort);
            Assert.assertEquals("ack", browserAbort.getOpcode());
            Assert.assertTrue(browserAbort.getArgs().contains("0"));
            Assert.assertTrue(raw.isOpen());
            Assert.assertTrue(socket.isOpen());
        }
        finally {
            if (socket != null && socket.isOpen())
                socket.close();
            LeaseTransferRegistry.setTransfersEnabled(true);
        }
    }

    @Test
    public void metadataStreamZeroCanBeImmediatelyReusedByAFileTransfer()
            throws Exception {
        String leaseId = UUID.randomUUID().toString();
        UUID transferId = UUID.fromString("33333333-3333-4333-8333-333333333333");
        List<String> eventIds = Collections.synchronizedList(new ArrayList<String>());
        List<LeaseTransferEventBridge.EventKind> eventKinds =
                Collections.synchronizedList(
                        new ArrayList<LeaseTransferEventBridge.EventKind>());
        LeaseTransferEventBridge bridge = new LeaseTransferEventBridge(
                (context, kind, byteCount, reasonCode) -> {
                    eventIds.add(context.getTransferId());
                    eventKinds.add(kind);
                });
        LeaseTransferProtocol protocol = new LeaseTransferProtocol(
                new LeaseDrivePolicy(true, true,
                        LeaseDrivePolicy.DEFAULT_DRIVE_NAME, DRIVE_PATH, true),
                bridge, leaseId, "operator-redacted", System::nanoTime,
                LeaseTransferInterpreter.DEFAULT_METADATA_TERMINAL_CAPACITY,
                LeaseTransferInterpreter.DEFAULT_METADATA_TERMINAL_TTL_NANOS,
                LeaseTransferDiagnostics.loggingSink(), null, null, () -> transferId);
        LeaseTransferSocket socket = null;
        LeaseTransferRegistry.setTransfersEnabled(true);
        LeaseTransferRegistry.initializeLease(leaseId, true);
        try {
            socket = (LeaseTransferSocket) protocol.decorate(new MemorySocket());

            // This is the production filesystem index sequence observed on
            // the server side. The root name is protocol metadata, not a file.
            Assert.assertTrue(protocol.observeServer(socket,
                    new GuacamoleInstruction("body", "object-0", "0",
                            FILESYSTEM_INDEX_MIME, "/")));
            Assert.assertTrue(protocol.observeServer(socket,
                    new GuacamoleInstruction("blob", "0", "e30=")));
            Assert.assertTrue(protocol.observeServer(socket,
                    new GuacamoleInstruction("end", "0")));
            Assert.assertEquals(0, protocol.metadataStreamCount());
            Assert.assertEquals(1, protocol.metadataTerminalCount());

            // Browsers may send one or more late ACKs after the server closed
            // the metadata stream. They are protocol duplicates, not upload
            // acknowledgements and must not poison the tunnel.
            Assert.assertTrue(protocol.observeClient(socket,
                    new GuacamoleInstruction("ack", "0", "index", "0")));
            Assert.assertTrue(protocol.observeClient(socket,
                    new GuacamoleInstruction("ack", "0", "index", "0")));

            // Guacamole immediately reuses stream zero for a real upload.
            completePutUpload(protocol, socket, "0", "after-index.txt");
            Assert.assertEquals(Arrays.asList(
                    transferId.toString(), transferId.toString()), eventIds);
            Assert.assertEquals(Arrays.asList(
                    LeaseTransferEventBridge.EventKind.START,
                    LeaseTransferEventBridge.EventKind.COMPLETE), eventKinds);
            Assert.assertEquals(0, protocol.activeTransferCount());
            Assert.assertTrue(socket.isOpen());
        }
        finally {
            if (socket != null && socket.isOpen())
                socket.close();
            LeaseTransferRegistry.setTransfersEnabled(true);
        }
    }

    @Test
    public void companySharedDriveSequenceKeepsSameStreamDownloadAlive()
            throws Exception {
        String leaseId = UUID.randomUUID().toString();
        List<LeaseTransferEventBridge.EventKind> eventKinds =
                Collections.synchronizedList(
                        new ArrayList<LeaseTransferEventBridge.EventKind>());
        LeaseTransferProtocol protocol = new LeaseTransferProtocol(
                new LeaseDrivePolicy(true, true,
                        LeaseDrivePolicy.DEFAULT_DRIVE_NAME, DRIVE_PATH, true),
                new LeaseTransferEventBridge((context, kind, byteCount, reasonCode) ->
                        eventKinds.add(kind)), leaseId, "operator-redacted");
        LeaseTransferSocket socket = null;
        LeaseTransferRegistry.setTransfersEnabled(true);
        LeaseTransferRegistry.initializeLease(leaseId, true);
        try {
            socket = (LeaseTransferSocket) protocol.decorate(new MemorySocket());

            // Company capture order: server filesystem metadata, browser ACK,
            // metadata bytes/end, then a real file on the same stream number.
            Assert.assertTrue(protocol.observeServer(socket,
                    new GuacamoleInstruction("body", "index-object", "0",
                            FILESYSTEM_INDEX_MIME, "/")));
            Assert.assertTrue(protocol.observeClient(socket,
                    new GuacamoleInstruction("ack", "0", "index-ready", "0")));
            Assert.assertTrue(protocol.observeServer(socket,
                    new GuacamoleInstruction("blob", "0", "e30=")));
            Assert.assertTrue(protocol.observeServer(socket,
                    new GuacamoleInstruction("end", "0")));
            Assert.assertEquals(0, protocol.activeTransferCount());

            Assert.assertTrue(protocol.observeServer(socket,
                    new GuacamoleInstruction("file", "0", "text/plain",
                            "menu-download.txt")));
            Assert.assertEquals(1, protocol.activeTransferCount());
            Assert.assertFalse("the same stream cannot reverse direction while active",
                    protocol.observeClient(socket,
                            new GuacamoleInstruction("file", "0", "text/plain",
                                    "menu-upload.txt")));
            GuacamoleInstruction reverseAbort = socket.pollQueuedAbort();
            Assert.assertNotNull(reverseAbort);
            Assert.assertEquals("ack", reverseAbort.getOpcode());
            Assert.assertEquals("FILE_TRANSFER_STREAM_BUSY", reverseAbort.getArgs().get(1));
            Assert.assertEquals("1", reverseAbort.getArgs().get(2));
            Assert.assertEquals(1, protocol.activeTransferCount());
            Assert.assertTrue(protocol.observeClient(socket,
                    new GuacamoleInstruction("ack", "0", "ready", "0")));
            Assert.assertTrue(protocol.observeServer(socket,
                    new GuacamoleInstruction("blob", "0", "aGk=")));
            Assert.assertTrue(protocol.observeServer(socket,
                    new GuacamoleInstruction("end", "0")));

            Assert.assertEquals(Arrays.asList(
                    LeaseTransferEventBridge.EventKind.START,
                    LeaseTransferEventBridge.EventKind.COMPLETE), eventKinds);
            Assert.assertEquals(0, protocol.activeTransferCount());
            Assert.assertTrue(socket.isOpen());
        }
        finally {
            if (socket != null && socket.isOpen())
                socket.close();
            LeaseTransferRegistry.setTransfersEnabled(true);
        }
    }

    @Test
    public void companySharedDriveClientFileSequenceUsesDecoratedReaderAndWriter()
            throws Exception {
        String leaseId = UUID.randomUUID().toString();
        List<LeaseTransferEventBridge.EventKind> eventKinds =
                Collections.synchronizedList(
                        new ArrayList<LeaseTransferEventBridge.EventKind>());
        LeaseTransferProtocol protocol = new LeaseTransferProtocol(
                new LeaseDrivePolicy(true, true,
                        LeaseDrivePolicy.DEFAULT_DRIVE_NAME, DRIVE_PATH, true),
                new LeaseTransferEventBridge((context, kind, byteCount, reasonCode) ->
                        eventKinds.add(kind)), leaseId, "operator-redacted");
        MemorySocket raw = new MemorySocket(
                new GuacamoleInstruction("body", "index-object", "0",
                        FILESYSTEM_INDEX_MIME, "/"),
                new GuacamoleInstruction("blob", "0", "e30="),
                new GuacamoleInstruction("end", "0"),
                new GuacamoleInstruction("ack", "0", "upload-ready", "0"));
        LeaseTransferSocket socket = null;
        LeaseTransferRegistry.setTransfersEnabled(true);
        LeaseTransferRegistry.initializeLease(leaseId, true);
        try {
            socket = (LeaseTransferSocket) protocol.decorate(raw);
            GuacamoleReader reader = socket.getReader();
            GuacamoleWriter writer = socket.getWriter();

            // Reproduce the captured company order through the production
            // decorator seams: server metadata, client ACK, server metadata
            // payload/end, then client file/blob/end on stream zero and the
            // server completion ACK.
            Assert.assertEquals("body", reader.readInstruction().getOpcode());
            writer.writeInstruction(new GuacamoleInstruction(
                    "ack", "0", "index-ready", "0"));
            Assert.assertEquals("blob", reader.readInstruction().getOpcode());
            Assert.assertEquals("end", reader.readInstruction().getOpcode());
            writer.writeInstruction(new GuacamoleInstruction(
                    "file", "0", "text/plain", "menu-upload.txt"));
            writer.writeInstruction(new GuacamoleInstruction(
                    "blob", "0", "aGk="));
            writer.writeInstruction(new GuacamoleInstruction(
                    "end", "0"));
            Assert.assertEquals(1, protocol.activeTransferCount());
            Assert.assertEquals("ack", reader.readInstruction().getOpcode());

            Assert.assertEquals(Arrays.asList(
                    LeaseTransferEventBridge.EventKind.START,
                    LeaseTransferEventBridge.EventKind.COMPLETE), eventKinds);
            Assert.assertEquals(0, protocol.activeTransferCount());
            Assert.assertTrue(raw.containsInstruction("file", "0"));
            Assert.assertTrue(raw.containsInstruction("end", "0"));
            Assert.assertTrue(socket.isOpen());
        }
        finally {
            if (socket != null && socket.isOpen())
                socket.close();
            LeaseTransferRegistry.setTransfersEnabled(true);
        }
    }

    @Test
    public void blockedTransferTerminalRejectsOppositeDirectionControl()
            throws Exception {
        String leaseId = UUID.randomUUID().toString();
        List<LeaseTransferDiagnostics.Event> rejections =
                Collections.synchronizedList(new ArrayList<LeaseTransferDiagnostics.Event>());
        LeaseTransferDiagnostics.Sink diagnostics = new LeaseTransferDiagnostics.Sink() {
            @Override
            public void rejected(LeaseTransferDiagnostics.Event event) {
                rejections.add(event);
            }
        };
        LeaseTransferProtocol protocol = new LeaseTransferProtocol(
                new LeaseDrivePolicy(false, true,
                        LeaseDrivePolicy.DEFAULT_DRIVE_NAME, DRIVE_PATH, true),
                new LeaseTransferEventBridge((context, kind, byteCount, reasonCode) -> {
                }), leaseId, "operator-redacted", System::nanoTime,
                LeaseTransferInterpreter.DEFAULT_METADATA_TERMINAL_CAPACITY,
                LeaseTransferInterpreter.DEFAULT_METADATA_TERMINAL_TTL_NANOS,
                diagnostics);
        LeaseTransferSocket socket = null;
        LeaseTransferRegistry.setTransfersEnabled(true);
        LeaseTransferRegistry.initializeLease(leaseId, true);
        try {
            socket = (LeaseTransferSocket) protocol.decorate(new MemorySocket());
            Assert.assertFalse(protocol.observeClient(socket,
                    new GuacamoleInstruction("file", "0", "text/plain", "blocked.txt")));

            // A blocked upload reserves the socket/stream identity until an
            // explicit new transfer reuses it. An opposite-direction ACK in
            // that interval is not an unrelated RDP control instruction.
            Assert.assertFalse(protocol.observeClient(socket,
                    new GuacamoleInstruction("ack", "0", "foreign", "0")));
            Assert.assertTrue(rejections.size() >= 2);
            LeaseTransferDiagnostics.Event late = rejections.get(rejections.size() - 1);
            Assert.assertEquals("FOREIGN_OR_LATE_STREAM_DROPPED", late.getErrorCode());
            Assert.assertEquals("REJECTED", late.getAdmissionResult());
        }
        finally {
            if (socket != null && socket.isOpen())
                socket.close();
            LeaseTransferRegistry.setTransfersEnabled(true);
        }
    }

    @Test
    public void foreignProtocolSocketCannotReserveTransferState()
            throws Exception {
        String ownerLeaseId = UUID.randomUUID().toString();
        String foreignLeaseId = UUID.randomUUID().toString();
        List<LeaseTransferDiagnostics.Event> ownerRejections =
                Collections.synchronizedList(new ArrayList<LeaseTransferDiagnostics.Event>());
        LeaseTransferDiagnostics.Sink ownerDiagnostics = new LeaseTransferDiagnostics.Sink() {
            @Override
            public void rejected(LeaseTransferDiagnostics.Event event) {
                ownerRejections.add(event);
            }
        };
        LeaseTransferProtocol owner = new LeaseTransferProtocol(
                new LeaseDrivePolicy(true, true,
                        LeaseDrivePolicy.DEFAULT_DRIVE_NAME, DRIVE_PATH, true),
                new LeaseTransferEventBridge((context, kind, byteCount, reasonCode) -> {
                    Assert.fail("foreign protocol socket must not emit audit events");
                }), ownerLeaseId, "operator-redacted", System::nanoTime,
                LeaseTransferInterpreter.DEFAULT_METADATA_TERMINAL_CAPACITY,
                LeaseTransferInterpreter.DEFAULT_METADATA_TERMINAL_TTL_NANOS,
                ownerDiagnostics, null, null);
        LeaseTransferProtocol foreign = new LeaseTransferProtocol(
                new LeaseDrivePolicy(true, true,
                        LeaseDrivePolicy.DEFAULT_DRIVE_NAME, DRIVE_PATH, true),
                new LeaseTransferEventBridge((context, kind, byteCount, reasonCode) -> {
                    Assert.fail("foreign protocol socket must not emit audit events");
                }), foreignLeaseId, "operator-redacted");
        LeaseTransferSocket socket = null;
        LeaseTransferRegistry.setTransfersEnabled(true);
        LeaseTransferRegistry.initializeLease(ownerLeaseId, true);
        LeaseTransferRegistry.initializeLease(foreignLeaseId, true);
        try {
            socket = (LeaseTransferSocket) foreign.decorate(new MemorySocket());
            try {
                owner.observeClient(socket,
                        new GuacamoleInstruction("file", "0", "text/plain",
                                "foreign.txt"));
                Assert.fail("a socket from another protocol generation must be rejected");
            }
            catch (GuacamoleException expected) {
                Assert.assertEquals("FILE_TRANSFER_SOCKET_NOT_REGISTERED",
                        expected.getMessage());
            }
            Assert.assertEquals(1, ownerRejections.size());
            LeaseTransferDiagnostics.Event rejection = ownerRejections.get(0);
            Assert.assertEquals("REJECTION", rejection.getEventType());
            Assert.assertEquals("FILE_TRANSFER_SOCKET_NOT_REGISTERED",
                    rejection.getErrorCode());
            Assert.assertEquals("FILE_TRANSFER_SOCKET_NOT_REGISTERED", rejection.getReason());
            Assert.assertEquals("REJECTED", rejection.getAdmissionResult());
            Assert.assertEquals("NOT_ATTEMPTED", rejection.getBridgeResult());
            Assert.assertEquals(0, owner.activeTransferCount());
            Assert.assertEquals(0, foreign.activeTransferCount());
            Assert.assertTrue(socket.isOpen());
        }
        finally {
            if (socket != null && socket.isOpen())
                socket.close();
            LeaseTransferRegistry.setTransfersEnabled(true);
        }
    }

    @Test
    public void closeCannotRaceOwnedSocketCheck() throws Exception {
        String leaseId = UUID.randomUUID().toString();
        LeaseTransferProtocol protocol = new LeaseTransferProtocol(
                new LeaseDrivePolicy(true, true,
                        LeaseDrivePolicy.DEFAULT_DRIVE_NAME, DRIVE_PATH, true),
                new LeaseTransferEventBridge((context, kind, byteCount, reasonCode) -> {
                }), leaseId, "operator-redacted");
        LeaseTransferSocket socket = null;
        CountDownLatch ownershipChecked = new CountDownLatch(1);
        CountDownLatch releaseOwnership = new CountDownLatch(1);
        CountDownLatch closeFinished = new CountDownLatch(1);
        AtomicReference<Throwable> observerFailure = new AtomicReference<Throwable>();
        AtomicReference<Throwable> closeFailure = new AtomicReference<Throwable>();
        Thread observer = null;
        Thread closer = null;
        LeaseTransferRegistry.setTransfersEnabled(true);
        LeaseTransferRegistry.initializeLease(leaseId, true);
        LeaseTransferProtocol.setOwnershipCheckHookForTesting(() -> {
            ownershipChecked.countDown();
            try {
                if (!releaseOwnership.await(2L, TimeUnit.SECONDS))
                    throw new AssertionError("ownership hook was not released");
            }
            catch (InterruptedException exception) {
                Thread.currentThread().interrupt();
                throw new AssertionError("ownership hook was interrupted", exception);
            }
        });
        try {
            socket = (LeaseTransferSocket) protocol.decorate(new MemorySocket());
            LeaseTransferSocket ownedSocket = socket;
            observer = new Thread(() -> {
                try {
                    protocol.observeServer(ownedSocket,
                            new GuacamoleInstruction("file", "0", "text/plain",
                                    "race.txt"));
                }
                catch (Throwable exception) {
                    observerFailure.set(exception);
                }
            });
            closer = new Thread(() -> {
                try {
                    ownedSocket.close();
                }
                catch (Throwable exception) {
                    closeFailure.set(exception);
                }
                finally {
                    closeFinished.countDown();
                }
            });
            observer.start();
            Assert.assertTrue(ownershipChecked.await(2L, TimeUnit.SECONDS));
            closer.start();
            Assert.assertTrue("close must not wait for an ownership hook",
                    closeFinished.await(300L, TimeUnit.MILLISECONDS));
            releaseOwnership.countDown();
            observer.join(2000L);
            closer.join(2000L);
            Assert.assertFalse(observer.isAlive());
            Assert.assertFalse(closer.isAlive());
            Assert.assertNull(closeFailure.get());
            Throwable observedFailure = observerFailure.get();
            if (observedFailure != null)
                Assert.assertEquals("FILE_TRANSFER_SOCKET_NOT_REGISTERED",
                        observedFailure.getMessage());
            Assert.assertEquals(0, protocol.activeTransferCount());
        }
        finally {
            releaseOwnership.countDown();
            if (observer != null && observer.isAlive())
                observer.interrupt();
            if (closer != null && closer.isAlive())
                closer.interrupt();
            if (observer != null)
                observer.join(2000L);
            if (closer != null)
                closer.join(2000L);
            LeaseTransferProtocol.setOwnershipCheckHookForTesting(null);
            if (socket != null && socket.isOpen())
                socket.close();
            LeaseTransferRegistry.setTransfersEnabled(true);
        }
    }

    @Test
    public void slowTransferAuditDoesNotBlockOppositeDirectionControl()
            throws Exception {
        String leaseId = UUID.randomUUID().toString();
        CountDownLatch auditEntered = new CountDownLatch(1);
        CountDownLatch releaseAudit = new CountDownLatch(1);
        CountDownLatch controlFinished = new CountDownLatch(1);
        AtomicReference<Throwable> observerFailure = new AtomicReference<Throwable>();
        AtomicReference<Throwable> closeFailure = new AtomicReference<Throwable>();
        LeaseTransferEventBridge bridge = new LeaseTransferEventBridge(
                (context, kind, byteCount, reasonCode) -> {
                    if (kind != LeaseTransferEventBridge.EventKind.START)
                        return;
                    auditEntered.countDown();
                    try {
                        if (!releaseAudit.await(2L, TimeUnit.SECONDS))
                            throw new AssertionError("audit callback was not released");
                    }
                    catch (InterruptedException exception) {
                        Thread.currentThread().interrupt();
                        throw new AssertionError("audit callback was interrupted", exception);
                    }
                });
        LeaseTransferProtocol protocol = new LeaseTransferProtocol(
                new LeaseDrivePolicy(true, true,
                        LeaseDrivePolicy.DEFAULT_DRIVE_NAME, DRIVE_PATH, true),
                bridge, leaseId, "operator-redacted");
        LeaseTransferSocket socket = null;
        Thread transfer = null;
        Thread control = null;
        LeaseTransferRegistry.setTransfersEnabled(true);
        LeaseTransferRegistry.initializeLease(leaseId, true);
        try {
            socket = (LeaseTransferSocket) protocol.decorate(new MemorySocket());
            LeaseTransferSocket observedSocket = socket;
            transfer = new Thread(() -> {
                try {
                    Assert.assertTrue(protocol.observeClient(observedSocket,
                            new GuacamoleInstruction("file", "0", "text/plain",
                                    "slow-audit.txt")));
                }
                catch (Throwable exception) {
                    observerFailure.set(exception);
                }
            });
            control = new Thread(() -> {
                try {
                    Assert.assertTrue(protocol.observeServer(observedSocket,
                            new GuacamoleInstruction("sync", "keepalive")));
                }
                catch (Throwable exception) {
                    closeFailure.set(exception);
                }
                finally {
                    controlFinished.countDown();
                }
            });
            transfer.start();
            Assert.assertTrue(auditEntered.await(2L, TimeUnit.SECONDS));
            control.start();
            Assert.assertTrue("ordinary control must not wait for transfer audit",
                    controlFinished.await(300L, TimeUnit.MILLISECONDS));
            releaseAudit.countDown();
            transfer.join(2000L);
            control.join(2000L);
            Assert.assertFalse(transfer.isAlive());
            Assert.assertFalse(control.isAlive());
            Assert.assertNull(observerFailure.get());
            Assert.assertNull(closeFailure.get());
            Assert.assertEquals(1, protocol.activeTransferCount());
        }
        finally {
            releaseAudit.countDown();
            if (transfer != null && transfer.isAlive())
                transfer.interrupt();
            if (control != null && control.isAlive())
                control.interrupt();
            if (transfer != null)
                transfer.join(2000L);
            if (control != null)
                control.join(2000L);
            if (socket != null && socket.isOpen())
                socket.close();
            LeaseTransferRegistry.setTransfersEnabled(true);
        }
    }

    @Test
    public void writableParticipantRequiresConfirmedDriveAndExplicitFileStreams()
            throws Exception {
        String leaseId = UUID.randomUUID().toString();
        List<String> events = new ArrayList<>();
        List<Long> observedBytes = new ArrayList<>();
        ScheduledExecutorService executor = Executors.newSingleThreadScheduledExecutor();
        long statusVersion = Math.max(0, LeaseTransferRegistry.globalStateVersion());
        LeaseTransferStatusMonitor monitor = new LeaseTransferStatusMonitor(leaseId,
                () -> new TransferStatus(false, statusVersion, true, "IN_USE",
                        "TRANSFER_ALLOWED", Instant.now(), "LEASE"), executor, 60000);
        LeaseTransferProtocol protocol = new LeaseTransferProtocol(
                new LeaseDrivePolicy(true, true, LeaseDrivePolicy.DEFAULT_DRIVE_NAME,
                        DRIVE_PATH, true),
                new LeaseTransferEventBridge((context, kind, bytes, reason) -> {
                    events.add(context.getDirection().name() + ":" + kind.name());
                    observedBytes.add(bytes);
                }),
                leaseId, "synthetic-writer", null, monitor);
        MemorySocket guacd = new MemorySocket(
                new GuacamoleInstruction("filesystem", "0", "Shared Drive"),
                new GuacamoleInstruction("sync", "42"));
        AtomicBoolean live = new AtomicBoolean(true);
        AtomicBoolean confirmed = new AtomicBoolean(false);
        LeaseTransferRegistry.setTransfersEnabled(true);
        LeaseTransferRegistry.initializeLease(leaseId, true);
        LeaseTransferSocket socket = protocol.decorate(guacd,
                new CollaborationFileFilter(live::get, confirmed::get, true,
                        () -> {
                            protocol.startCollaborationStatusMonitor();
                            confirmed.set(true);
                        }));
        try {
            GuacamoleReader reader = socket.getReader();
            GuacamoleWriter writer = socket.getWriter();
            Assert.assertArrayEquals(new char[0], reader.read());
            writer.writeInstruction(new GuacamoleInstruction("get", "0", "first.txt"));
            Assert.assertTrue(guacd.writes.isEmpty());
            Assert.assertEquals("sync", reader.readInstruction().getOpcode());
            Assert.assertEquals("filesystem", reader.readInstruction().getOpcode());

            writer.writeInstruction(new GuacamoleInstruction("put", "3", "1", "text/plain",
                    "blocked.txt"));
            writer.writeInstruction(new GuacamoleInstruction("blob", "1", "aGk="));
            Assert.assertTrue(guacd.writes.isEmpty());
            writer.writeInstruction(new GuacamoleInstruction("put", "0", "1", "text/plain",
                    "allowed.txt"));
            writer.writeInstruction(new GuacamoleInstruction("blob", "1", "aGk="));
            writer.writeInstruction(new GuacamoleInstruction("end", "1"));
            guacd.reads.add(new GuacamoleInstruction("ack", "1", "ok", "0"));
            Assert.assertEquals("ack", reader.readInstruction().getOpcode());
            Assert.assertTrue(guacd.containsInstruction("blob", "1"));

            writer.writeInstruction(new GuacamoleInstruction("get", "0", "explicit.txt"));
            guacd.reads.add(new GuacamoleInstruction("file", "2", "text/plain", "automatic.txt"));
            guacd.reads.add(new GuacamoleInstruction("blob", "2", "aGk="));
            guacd.reads.add(new GuacamoleInstruction("body", "0", "3", "text/plain",
                    "unsolicited.txt"));
            guacd.reads.add(new GuacamoleInstruction("body", "0", "4", "text/plain",
                    "explicit.txt"));
            guacd.reads.add(new GuacamoleInstruction("blob", "4", "aGk="));
            guacd.reads.add(new GuacamoleInstruction("end", "4"));
            Assert.assertEquals("4", reader.readInstruction().getArgs().get(1));
            Assert.assertEquals("4", reader.readInstruction().getArgs().get(0));
            Assert.assertEquals("end", reader.readInstruction().getOpcode());
            Assert.assertEquals(Arrays.asList("UPLOAD:START", "UPLOAD:COMPLETE",
                    "DOWNLOAD:START", "DOWNLOAD:COMPLETE"), events);
            Assert.assertEquals(Arrays.asList(0L, 2L, 0L, 2L), observedBytes);

            writer.writeInstruction(new GuacamoleInstruction("file", "5", "text/plain",
                    "cancelled.txt"));
            Assert.assertEquals(1, protocol.activeTransferCount());
            LeaseTransferRegistry.applyTransferStatus(leaseId,
                    new TransferStatus(false, statusVersion, false, "DISCONNECTED",
                            "TRANSFER_DENIED", Instant.now(), "LEASE"), monitor.generation());
            Assert.assertEquals(0, protocol.activeTransferCount());
            Assert.assertEquals("UPLOAD:CANCEL", events.get(events.size() - 1));

            live.set(false);
            writer.writeInstruction(new GuacamoleInstruction("file", "6", "text/plain",
                    "denied.txt"));
            Assert.assertFalse(guacd.containsInstruction("file", "6"));
        }
        finally {
            socket.close();
            executor.shutdownNow();
        }
    }

    private static void completeUpload(LeaseTransferProtocol protocol,
            LeaseTransferSocket socket, String stream, String filename)
            throws Exception {
        Assert.assertTrue(protocol.observeClient(socket,
                new GuacamoleInstruction("file", stream, "text/plain", filename)));
        Assert.assertTrue(protocol.observeClient(socket,
                new GuacamoleInstruction("blob", stream, "aGk=")));
        Assert.assertTrue(protocol.observeClient(socket,
                new GuacamoleInstruction("end", stream)));
        Assert.assertTrue(protocol.observeServer(socket,
                new GuacamoleInstruction("ack", stream, "ok", "0")));
    }

    private static void completePutUpload(LeaseTransferProtocol protocol,
            LeaseTransferSocket socket, String stream, String filename)
            throws Exception {
        Assert.assertTrue(protocol.observeClient(socket,
                new GuacamoleInstruction("put", "object-0", stream,
                        "text/plain", filename)));
        Assert.assertTrue(protocol.observeClient(socket,
                new GuacamoleInstruction("blob", stream, "aGk=")));
        Assert.assertTrue(protocol.observeClient(socket,
                new GuacamoleInstruction("end", stream)));
        Assert.assertTrue(protocol.observeServer(socket,
                new GuacamoleInstruction("ack", stream, "ok", "0")));
    }

    private static final class MemorySocket implements GuacamoleSocket {
        private final List<GuacamoleInstruction> writes =
                Collections.synchronizedList(new ArrayList<GuacamoleInstruction>());
        private final Queue<GuacamoleInstruction> reads =
                new ConcurrentLinkedQueue<GuacamoleInstruction>();
        private final GuacamoleWriter writer = new MemoryWriter(writes);
        private volatile boolean open = true;

        private MemorySocket(GuacamoleInstruction... initialReads) {
            if (initialReads != null)
                for (GuacamoleInstruction instruction : initialReads)
                    reads.add(instruction);
        }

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
