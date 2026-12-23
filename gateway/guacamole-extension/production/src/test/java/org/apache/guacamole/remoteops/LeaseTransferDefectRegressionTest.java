package org.apache.guacamole.remoteops;

import java.io.ByteArrayOutputStream;
import java.nio.charset.StandardCharsets;
import java.nio.file.Files;
import java.nio.file.Path;
import java.time.Instant;
import java.util.ArrayList;
import java.util.Arrays;
import java.util.Base64;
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
import org.apache.guacamole.protocol.GuacamoleParser;
import org.junit.Assert;
import org.junit.Test;

/** Deterministic protocol replays for the FE-012-13 field defects. */
public final class LeaseTransferDefectRegressionTest {

    private static final String DRIVE_PATH =
            "/transfer/0123456789abcdef0123456789abcdef";

    @Test
    public void rawSplitUploadAndDownloadCountOnlyDecodedFileBytes() throws Exception {
        String leaseId = UUID.randomUUID().toString();
        RecordingAudit audit = new RecordingAudit();
        LeaseTransferProtocol protocol = protocol(new LeaseDrivePolicy(true, true,
                LeaseDrivePolicy.DEFAULT_DRIVE_NAME, DRIVE_PATH, true),
                leaseId, audit, new RecordingDiagnostics());
        LeaseTransferRegistry.setTransfersEnabled(true);
        LeaseTransferRegistry.initializeLease(leaseId, true);
        byte[] expected = new byte[16387];
        for (int index = 0; index < expected.length; index++)
            expected[index] = (byte) (index * 73 + 11);
        MemorySocket raw = new MemorySocket();
        LeaseTransferSocket socket = decorate(protocol, raw);
        try {
            GuacamoleWriter writer = socket.getWriter();
            GuacamoleReader reader = socket.getReader();
            StringBuilder payload = new StringBuilder(
                    new GuacamoleInstruction("put", "8", "0", "application/octet-stream",
                            "sample.bin").toString());
            raw.reads.add(new GuacamoleInstruction("body", "8", "2",
                    "application/octet-stream", "sample.bin"));
            for (int offset = 0; offset < expected.length; offset += 4093) {
                String encoded = Base64.getEncoder().encodeToString(Arrays.copyOfRange(
                        expected, offset, Math.min(offset + 4093, expected.length)));
                payload.append(new GuacamoleInstruction("blob", "0", encoded));
                raw.reads.add(new GuacamoleInstruction("blob", "2", encoded));
            }
            raw.reads.add(new GuacamoleInstruction("end", "2"));
            payload.append(new GuacamoleInstruction("end", "0"));
            char[] frames = payload.toString().toCharArray();
            for (int offset = 0; offset < frames.length; offset += 337)
                writer.write(frames, offset, Math.min(337, frames.length - offset));
            ByteArrayOutputStream uploaded = new ByteArrayOutputStream();
            for (GuacamoleInstruction frame : raw.writes)
                if ("blob".equals(frame.getOpcode()))
                    uploaded.write(Base64.getDecoder().decode(frame.getArgs().get(1)));
            Assert.assertArrayEquals(expected, uploaded.toByteArray());
            ByteArrayOutputStream downloaded = new ByteArrayOutputStream();
            while (reader.available()) {
                char[] data = reader.read();
                GuacamoleInstruction frame = parseFrame(data, 0, data.length);
                if ("blob".equals(frame.getOpcode()))
                    downloaded.write(Base64.getDecoder().decode(frame.getArgs().get(1)));
            }
            Assert.assertArrayEquals(expected, downloaded.toByteArray());
            Assert.assertEquals(1, protocol.activeTransferCount());
            raw.reads.add(new GuacamoleInstruction("ack", "0", "ok", "0"));
            reader.readInstruction();
            Assert.assertEquals(Arrays.asList("DOWNLOAD:TRANSFER_COMPLETED:16387",
                    "UPLOAD:TRANSFER_COMPLETED:16387"), audit.terminals);
        }
        finally {
            socket.close();
        }
    }

    @Test
    public void disconnectBatchForwardsOnlyThroughDisconnectAndIsolatesReusedStream()
            throws Exception {
        String leaseId = UUID.randomUUID().toString();
        RecordingAudit audit = new RecordingAudit();
        LeaseTransferProtocol protocol = protocol(new LeaseDrivePolicy(true, true,
                LeaseDrivePolicy.DEFAULT_DRIVE_NAME, DRIVE_PATH, true),
                leaseId, audit, new RecordingDiagnostics());
        LeaseTransferRegistry.setTransfersEnabled(true);
        LeaseTransferRegistry.initializeLease(leaseId, true);
        MemorySocket raw = new MemorySocket();
        LeaseTransferSocket old = decorate(protocol, raw);
        LeaseTransferSocket current = null;
        try {
            GuacamoleInstruction blob = new GuacamoleInstruction("blob", "0", "AQID");
            String batch = new GuacamoleInstruction("file", "0", "text/plain", "batch.txt")
                    .toString() + blob + new GuacamoleInstruction("disconnect") + blob
                    + new GuacamoleInstruction("end", "0");
            old.getWriter().write(batch.toCharArray());
            Assert.assertEquals(1, raw.writes.stream()
                    .filter(frame -> "blob".equals(frame.getOpcode())).count());
            Assert.assertEquals("disconnect", raw.writes.get(raw.writes.size() - 1).getOpcode());
            Assert.assertEquals(Arrays.asList("UPLOAD:TUNNEL_DISCONNECTED:3"), audit.terminals);
            current = decorate(protocol, new MemorySocket());
            Assert.assertTrue(protocol.observeClient(current,
                    new GuacamoleInstruction("file", "0", "text/plain", "new.txt")));
            Assert.assertThrows(GuacamoleException.class, () -> protocol.observeClient(old, blob));
            Assert.assertTrue(protocol.observeClient(current, new GuacamoleInstruction("blob", "0", "AQ==")));
            Assert.assertTrue(protocol.observeServer(current, new GuacamoleInstruction("ack", "0", "ok", "0")));
            current.getWriter().writeInstruction(new GuacamoleInstruction("end", "0"));
            Assert.assertEquals("UPLOAD:TRANSFER_COMPLETED:1", audit.terminals.get(1));
        }
        finally {
            old.close();
            if (current != null)
                current.close();
        }
    }

    @Test
    public void headerAckDoesNotCompleteDataAndWriteFailuresDoNotClaimDelivery() throws Exception {
        String leaseId = UUID.randomUUID().toString();
        RecordingAudit audit = new RecordingAudit();
        LeaseTransferProtocol protocol = protocol(new LeaseDrivePolicy(true, true,
                LeaseDrivePolicy.DEFAULT_DRIVE_NAME, DRIVE_PATH, true),
                leaseId, audit, new RecordingDiagnostics());
        LeaseTransferRegistry.setTransfersEnabled(true);
        LeaseTransferRegistry.initializeLease(leaseId, true);
        MemorySocket raw = new MemorySocket();
        LeaseTransferSocket socket = decorate(protocol, raw);
        try {
            GuacamoleWriter writer = socket.getWriter();
            GuacamoleInstruction ack = new GuacamoleInstruction("ack", "0", "ok", "0");
            GuacamoleInstruction start = new GuacamoleInstruction("file", "0", "text/plain", "test.txt");
            GuacamoleInstruction end = new GuacamoleInstruction("end", "0");
            GuacamoleInstruction blob = new GuacamoleInstruction("blob", "0", "aGk=");
            writer.writeInstruction(start);
            protocol.observeServer(socket, ack);
            writer.writeInstruction(blob);
            writer.writeInstruction(end);
            Assert.assertTrue(audit.terminals.isEmpty());
            writer.writeInstruction(blob);
            protocol.observeServer(socket, ack);
            Assert.assertEquals("UPLOAD:TRANSFER_COMPLETED:2", audit.terminals.get(0));
            writer.writeInstruction(start);
            protocol.observeServer(socket, ack);
            writer.writeInstruction(end);
            Assert.assertEquals("UPLOAD:TRANSFER_NO_BLOB:0", audit.terminals.get(1));
            writer.writeInstruction(start);
            writer.writeInstruction(new GuacamoleInstruction("blob", "0", ""));
            protocol.observeServer(socket, ack);
            writer.writeInstruction(end);
            Assert.assertEquals("UPLOAD:TRANSFER_ZERO_BYTES:0", audit.terminals.get(2));
            writer.writeInstruction(start);
            writer.writeInstruction(blob);
            protocol.observeServer(socket, ack);
            raw.writer.failEnd = true;
            Assert.assertThrows(GuacamoleException.class, () -> writer.writeInstruction(end));
            Assert.assertEquals("UPLOAD:TRANSFER_END_WRITE_FAILED:2", audit.terminals.get(3));
            Assert.assertEquals(0, protocol.activeTransferCount());
            raw.writer.failEnd = false;
            writer.writeInstruction(start);
            writer.writeInstruction(blob);
            protocol.observeServer(socket, ack);
            raw.writer.duringEnd = () -> protocol.closeSocket(socket);
            writer.writeInstruction(end);
            Assert.assertEquals("UPLOAD:TUNNEL_CLOSED:2", audit.terminals.get(4));
            Assert.assertEquals(5, audit.terminals.size());
            Assert.assertThrows(GuacamoleException.class, () -> writer.writeInstruction(blob));
            LeaseTransferSocket replacement = decorate(protocol, new MemorySocket());
            try {
                completeUpload(protocol, replacement, "0", "new.txt");
                Assert.assertEquals("UPLOAD:TRANSFER_COMPLETED:2", audit.terminals.get(5));
            }
            finally {
                replacement.close();
            }
        }
        finally {
            socket.close();
        }
    }

    @Test
    public void transientGlobalStatusFenceRejectsUploadWithoutClosingTunnel()
            throws Exception {
        String leaseId = UUID.randomUUID().toString();
        RecordingAudit audit = new RecordingAudit();
        RecordingDiagnostics diagnostics = new RecordingDiagnostics();
        LeaseTransferProtocol protocol = protocol(
                new LeaseDrivePolicy(true, false,
                        LeaseDrivePolicy.DEFAULT_DRIVE_NAME, DRIVE_PATH, true),
                leaseId, audit, diagnostics);
        LeaseTransferSocket socket = null;
        LeaseTransferRegistry.setTransfersEnabled(true);
        LeaseTransferRegistry.initializeLease(leaseId, true);
        try {
            long version = Math.max(100L,
                    LeaseTransferRegistry.globalStateVersion() + 1L);
            LeaseTransferRegistry.applyTransferStatus(leaseId,
                    new TransferStatus(false, version, true, "IN_USE", "OK",
                            Instant.now(), "GLOBAL"));
            LeaseTransferRegistry.markStatusUnavailable("TRANSFER_STATUS_UNAVAILABLE");

            MemorySocket raw = new MemorySocket();
            socket = decorate(protocol, raw);
            Assert.assertFalse(protocol.observeClient(socket,
                    new GuacamoleInstruction("file", "0", "text/plain", "blocked.txt")));
            GuacamoleInstruction browserAbort = socket.pollQueuedAbort();
            Assert.assertNotNull(browserAbort);
            Assert.assertEquals("ack", browserAbort.getOpcode());
            Assert.assertEquals("FILE_TRANSFER_STATUS_UNAVAILABLE",
                    browserAbort.getArgs().get(1));
            Assert.assertEquals("1", browserAbort.getArgs().get(2));
            Assert.assertEquals(0, protocol.activeTransferCount());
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
    public void reconnectAfterDisconnectMustNotInheritStaleUploadState()
            throws Exception {
        String leaseId = UUID.randomUUID().toString();
        RecordingAudit audit = new RecordingAudit();
        RecordingDiagnostics diagnostics = new RecordingDiagnostics();
        LeaseTransferProtocol protocol = protocol(
                new LeaseDrivePolicy(true, false,
                        LeaseDrivePolicy.DEFAULT_DRIVE_NAME, DRIVE_PATH, true),
                leaseId, audit, diagnostics);
        LeaseTransferSocket first = null;
        LeaseTransferSocket repeated = null;
        LeaseTransferSocket reconnect = null;
        LeaseTransferRegistry.setTransfersEnabled(true);
        LeaseTransferRegistry.initializeLease(leaseId, true);
        try {
            MemorySocket firstRaw = new MemorySocket();
            first = decorate(protocol, firstRaw);

            completeUpload(protocol, first, "0", "initial.txt");
            Assert.assertEquals(0, protocol.activeTransferCount());

            // The next upload is deliberately left in-flight. A real tunnel
            // can receive its disconnect control frame before the wrapper's
            // close callback; this is the narrow lifecycle seam reported by
            // the field sequence.
            Assert.assertTrue(protocol.observeClient(first,
                    new GuacamoleInstruction("file", "1", "text/plain",
                            "interrupted.txt")));
            Assert.assertEquals(1, protocol.activeTransferCount());
            Assert.assertTrue(protocol.observeServer(first,
                    new GuacamoleInstruction("disconnect")));
            try {
                protocol.observeClient(first,
                        new GuacamoleInstruction("file", "9", "text/plain",
                                "late.txt"));
                Assert.fail("frames after protocol disconnect must be rejected");
            }
            catch (GuacamoleException expected) {
                Assert.assertEquals("FILE_TRANSFER_SOCKET_NOT_REGISTERED",
                        expected.getMessage());
            }
            Assert.assertEquals(0, protocol.activeTransferCount());
            Assert.assertTrue("disconnect retirement must not close RDP",
                    firstRaw.isOpen());
            Assert.assertTrue("late frame rejection must be audited",
                    diagnostics.hasError("FILE_TRANSFER_SOCKET_NOT_REGISTERED"));

            // Two short-window reconnect attempts witness that the stale
            // generation cannot reserve the UPLOAD direction forever.
            repeated = decorate(protocol, new MemorySocket());
            reconnect = decorate(protocol, new MemorySocket());
            repeated.close();

            boolean admitted = protocol.observeClient(reconnect,
                    new GuacamoleInstruction("file", "0", "text/plain",
                            "after-reconnect.txt"));
            boolean blobForwarded = protocol.observeClient(reconnect,
                    new GuacamoleInstruction("blob", "0", "aGk="));
            boolean endForwarded = protocol.observeClient(reconnect,
                    new GuacamoleInstruction("end", "0"));
            boolean ackForwarded = protocol.observeServer(reconnect,
                    new GuacamoleInstruction("ack", "0", "ok", "0"));

            // Old code fails here: disconnect is transparent, the stale
            // active upload occupies the direction, and the new stream's
            // terminal frames are diagnosed as FOREIGN_OR_LATE. The
            // assertions deliberately inspect both routing and audit state.
            Assert.assertTrue("new upload must be admitted", admitted);
            Assert.assertTrue("new upload blob must be forwarded", blobForwarded);
            Assert.assertTrue("new upload end must be forwarded", endForwarded);
            Assert.assertTrue("new upload ACK must be forwarded", ackForwarded);
            Assert.assertEquals(
                    java.util.Arrays.asList(
                            LeaseTransferEventBridge.EventKind.START,
                            LeaseTransferEventBridge.EventKind.COMPLETE,
                            LeaseTransferEventBridge.EventKind.START,
                            LeaseTransferEventBridge.EventKind.CANCEL,
                            LeaseTransferEventBridge.EventKind.START,
                            LeaseTransferEventBridge.EventKind.COMPLETE),
                    audit.kinds);
            Assert.assertFalse("a legal reconnect must not be late data",
                    diagnostics.hasError("FOREIGN_OR_LATE_STREAM_DROPPED"));
            Assert.assertEquals(0, protocol.activeTransferCount());
            Assert.assertTrue(firstRaw.isOpen());
            Assert.assertTrue(reconnect.isOpen());
        }
        finally {
            if (reconnect != null && reconnect.isOpen())
                reconnect.close();
            if (repeated != null && repeated.isOpen())
                repeated.close();
            if (first != null && first.isOpen())
                first.close();
            LeaseTransferRegistry.setTransfersEnabled(true);
        }
    }

    @Test
    public void sharedDriveMenuDownloadAcceptsRdpBackslashPath() throws Exception {
        Path root = Files.createTempDirectory("remoteops-fe01213-menu-");
        String directory = "0123456789abcdef0123456789abcdef";
        Path lease = Files.createDirectory(root.resolve(directory));
        Files.write(lease.resolve("menu.txt"),
                "menu-download".getBytes(StandardCharsets.UTF_8));
        String leaseId = UUID.randomUUID().toString();
        RecordingAudit audit = new RecordingAudit();
        LeaseTransferProtocol protocol = protocol(
                new LeaseDrivePolicy(true, true,
                        LeaseDrivePolicy.DEFAULT_DRIVE_NAME, DRIVE_PATH, true),
                leaseId, audit, new RecordingDiagnostics(),
                new LeaseTransferPathResolver(root, directory));
        LeaseTransferSocket socket = null;
        LeaseTransferRegistry.setTransfersEnabled(true);
        LeaseTransferRegistry.initializeLease(leaseId, true);
        try {
            MemorySocket raw = new MemorySocket(
                    new GuacamoleInstruction("body", "drive", "0",
                            "application/octet-stream", "\\menu.txt"),
                    new GuacamoleInstruction("blob", "0", "bWVudS1kb3dubG9hZA=="),
                    new GuacamoleInstruction("end", "0"));
            socket = decorate(protocol, raw);

            // ManagedFilesystem.downloadFile() emits get(object, streamName).
            socket.getWriter().writeInstruction(
                    new GuacamoleInstruction("get", "drive", "\\menu.txt"));
            GuacamoleReader reader = socket.getReader();
            Assert.assertEquals("body", reader.readInstruction().getOpcode());
            socket.getWriter().writeInstruction(
                    new GuacamoleInstruction("ack", "0", "ok", "0"));
            GuacamoleInstruction blob = reader.readInstruction();
            Assert.assertEquals("blob", blob.getOpcode());
            Assert.assertEquals("bWVudS1kb3dubG9hZA==", blob.getArgs().get(1));
            Assert.assertEquals("end", reader.readInstruction().getOpcode());
            Assert.assertEquals("get", raw.writes.get(0).getOpcode());
            Assert.assertEquals("ack", raw.writes.get(1).getOpcode());
            Assert.assertEquals(
                    java.util.Arrays.asList(
                            LeaseTransferEventBridge.EventKind.START,
                            LeaseTransferEventBridge.EventKind.COMPLETE),
                    audit.kinds);
            Assert.assertTrue(raw.isOpen());
            Assert.assertTrue(socket.isOpen());
        }
        finally {
            if (socket != null && socket.isOpen())
                socket.close();
            deleteTree(root);
            LeaseTransferRegistry.setTransfersEnabled(true);
        }
    }

    @Test
    public void specialDownloadFileResolvesTheGuacamoleDownloadDirectory()
            throws Exception {
        Path root = Files.createTempDirectory("remoteops-fe01213-special-");
        String directory = "fedcba9876543210fedcba9876543210";
        Path lease = Files.createDirectory(root.resolve(directory));
        // RDPDR creates/moves the source file before guacd emits `file`. The
        // production backend provisions Download as a destination directory,
        // but the `file` instruction carries the original source basename.
        Files.createDirectory(lease.resolve("Download"));
        Files.write(lease.resolve("remote.txt"),
                "special-download".getBytes(StandardCharsets.UTF_8));
        String leaseId = UUID.randomUUID().toString();
        RecordingAudit audit = new RecordingAudit();
        LeaseTransferProtocol protocol = protocol(
                new LeaseDrivePolicy(true, true,
                        LeaseDrivePolicy.DEFAULT_DRIVE_NAME, DRIVE_PATH, true),
                leaseId, audit, new RecordingDiagnostics(),
                new LeaseTransferPathResolver(root, directory));
        LeaseTransferSocket socket = null;
        LeaseTransferRegistry.setTransfersEnabled(true);
        LeaseTransferRegistry.initializeLease(leaseId, true);
        try {
            // guac_rdp_download_to_user() sends only the basename in file;
            // the source is the original file path on the drive, not the
            // fixed Download destination directory.
            MemorySocket raw = new MemorySocket(
                    new GuacamoleInstruction("file", "1", "application/octet-stream",
                            "remote.txt"),
                    new GuacamoleInstruction("blob", "1", "c3BlY2lhbC1kb3dubG9hZA=="),
                    new GuacamoleInstruction("end", "1"));
            socket = decorate(protocol, raw);
            GuacamoleReader reader = socket.getReader();
            Assert.assertEquals("file", reader.readInstruction().getOpcode());
            socket.getWriter().writeInstruction(
                    new GuacamoleInstruction("ack", "1", "ok", "0"));
            GuacamoleInstruction blob = reader.readInstruction();
            Assert.assertEquals("blob", blob.getOpcode());
            Assert.assertEquals("c3BlY2lhbC1kb3dubG9hZA==", blob.getArgs().get(1));
            Assert.assertEquals("end", reader.readInstruction().getOpcode());
            Assert.assertEquals("ack", raw.writes.get(0).getOpcode());
            Assert.assertEquals(
                    java.util.Arrays.asList(
                            LeaseTransferEventBridge.EventKind.START,
                            LeaseTransferEventBridge.EventKind.COMPLETE),
                    audit.kinds);
            Assert.assertTrue(raw.isOpen());
            Assert.assertTrue(socket.isOpen());
        }
        finally {
            if (socket != null && socket.isOpen())
                socket.close();
            deleteTree(root);
            LeaseTransferRegistry.setTransfersEnabled(true);
        }
    }

    @Test
    public void uploadOnlyDownloadEntrancesRemainRejectedWithoutClosingTunnel()
            throws Exception {
        Path root = Files.createTempDirectory("remoteops-fe01213-negative-");
        String directory = "0123456789abcdef0123456789abcdef";
        Path lease = Files.createDirectory(root.resolve(directory));
        Files.write(lease.resolve("menu.txt"),
                "menu-download".getBytes(StandardCharsets.UTF_8));
        Files.write(lease.resolve("remote.txt"),
                "special-download".getBytes(StandardCharsets.UTF_8));
        Path download = Files.createDirectory(lease.resolve("Download"));
        Files.write(download.resolve("remote.txt"),
                "special-download".getBytes(StandardCharsets.UTF_8));
        String leaseId = UUID.randomUUID().toString();
        RecordingAudit audit = new RecordingAudit();
        LeaseTransferProtocol protocol = protocol(
                new LeaseDrivePolicy(true, false,
                        LeaseDrivePolicy.DEFAULT_DRIVE_NAME, DRIVE_PATH, true),
                leaseId, audit, new RecordingDiagnostics(),
                new LeaseTransferPathResolver(root, directory));
        LeaseTransferSocket socket = null;
        LeaseTransferRegistry.setTransfersEnabled(true);
        LeaseTransferRegistry.initializeLease(leaseId, true);
        try {
            MemorySocket raw = new MemorySocket(
                    new GuacamoleInstruction("body", "drive", "0",
                            "application/octet-stream", "\\menu.txt"),
                    new GuacamoleInstruction("file", "1", "application/octet-stream",
                            "remote.txt"));
            socket = decorate(protocol, raw);
            GuacamoleReader reader = socket.getReader();

            GuacamoleInstruction menuAbort = reader.readInstruction();
            Assert.assertEquals("end", menuAbort.getOpcode());
            Assert.assertEquals(Collections.singletonList("0"), menuAbort.getArgs());
            GuacamoleInstruction specialAbort = reader.readInstruction();
            Assert.assertEquals("end", specialAbort.getOpcode());
            Assert.assertEquals(Collections.singletonList("1"), specialAbort.getArgs());
            Assert.assertTrue(raw.isOpen());
            Assert.assertTrue(socket.isOpen());
            Assert.assertTrue(audit.kinds.isEmpty());
        }
        finally {
            if (socket != null && socket.isOpen())
                socket.close();
            deleteTree(root);
            LeaseTransferRegistry.setTransfersEnabled(true);
        }
    }

    @Test
    public void downloadBackslashNormalizationRetainsTraversalRejection()
            throws Exception {
        Path root = Files.createTempDirectory("remoteops-fe01213-traversal-");
        String directory = "fedcba9876543210fedcba9876543210";
        Path lease = Files.createDirectory(root.resolve(directory));
        String leaseId = UUID.randomUUID().toString();
        RecordingAudit audit = new RecordingAudit();
        LeaseTransferProtocol protocol = protocol(
                new LeaseDrivePolicy(true, true,
                        LeaseDrivePolicy.DEFAULT_DRIVE_NAME, DRIVE_PATH, true),
                leaseId, audit, new RecordingDiagnostics(),
                new LeaseTransferPathResolver(root, directory));
        LeaseTransferSocket socket = null;
        LeaseTransferRegistry.setTransfersEnabled(true);
        LeaseTransferRegistry.initializeLease(leaseId, true);
        try {
            socket = decorate(protocol, new MemorySocket(
                    new GuacamoleInstruction("body", "drive", "0",
                            "application/octet-stream", "\\..\\outside.txt")));
            try {
                socket.getReader().readInstruction();
                Assert.fail("RDP traversal path must be rejected");
            }
            catch (GuacamoleException expected) {
                Assert.assertEquals("FILE_TRANSFER_FILENAME_INVALID", expected.getMessage());
            }
            Assert.assertEquals(0, protocol.activeTransferCount());
            Assert.assertTrue(socket.isOpen());
            Assert.assertTrue(audit.kinds.isEmpty());
        }
        finally {
            if (socket != null && socket.isOpen())
                socket.close();
            deleteTree(root);
            LeaseTransferRegistry.setTransfersEnabled(true);
        }
    }

    private static LeaseTransferProtocol protocol(LeaseDrivePolicy policy,
            String leaseId, RecordingAudit audit, RecordingDiagnostics diagnostics)
            {
        return protocol(policy, leaseId, audit, diagnostics, null);
    }

    private static LeaseTransferProtocol protocol(LeaseDrivePolicy policy,
            String leaseId, RecordingAudit audit, RecordingDiagnostics diagnostics,
            LeaseTransferPathResolver resolver) {
        return new LeaseTransferProtocol(policy,
                new LeaseTransferEventBridge((context, kind, byteCount, reasonCode) -> {
                    audit.kinds.add(kind);
                    if (kind != LeaseTransferEventBridge.EventKind.START)
                        audit.terminals.add(context.getDirection() + ":" + reasonCode + ":" + byteCount);
                }), leaseId, "operator-redacted", System::nanoTime,
                LeaseTransferInterpreter.DEFAULT_METADATA_TERMINAL_CAPACITY,
                LeaseTransferInterpreter.DEFAULT_METADATA_TERMINAL_TTL_NANOS,
                diagnostics, resolver, null);
    }

    private static LeaseTransferSocket decorate(LeaseTransferProtocol protocol,
            MemorySocket raw) {
        return (LeaseTransferSocket) protocol.decorate(raw);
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

    private static void deleteTree(Path root) throws Exception {
        if (root == null || !Files.exists(root))
            return;
        Files.walk(root)
                .sorted(java.util.Comparator.reverseOrder())
                .forEach(path -> {
                    try {
                        Files.deleteIfExists(path);
                    }
                    catch (Exception ignored) {
                        // Best-effort cleanup for disposable test state.
                    }
                });
    }

    private static GuacamoleInstruction parseFrame(char[] chars, int offset, int length)
            throws GuacamoleException {
        GuacamoleParser parser = new GuacamoleParser();
        int end = offset + length;
        while (offset < end) {
            int consumed = parser.append(chars, offset, end - offset);
            Assert.assertTrue(consumed > 0);
            offset += consumed;
        }
        GuacamoleInstruction frame = parser.next();
        Assert.assertNotNull(frame);
        return frame;
    }

    private static final class RecordingAudit {
        private final List<String> terminals = Collections.synchronizedList(new ArrayList<>());
        private final List<LeaseTransferEventBridge.EventKind> kinds =
                Collections.synchronizedList(
                        new ArrayList<LeaseTransferEventBridge.EventKind>());
    }

    private static final class RecordingDiagnostics implements LeaseTransferDiagnostics.Sink {
        private final List<LeaseTransferDiagnostics.Event> events =
                Collections.synchronizedList(new ArrayList<LeaseTransferDiagnostics.Event>());

        @Override
        public void rejected(LeaseTransferDiagnostics.Event event) {
            events.add(event);
        }

        private boolean hasError(String errorCode) {
            synchronized (events) {
                for (LeaseTransferDiagnostics.Event event : events) {
                    if (errorCode.equals(event.getErrorCode()))
                        return true;
                }
            }
            return false;
        }
    }

    private static final class MemorySocket implements GuacamoleSocket {
        private final List<GuacamoleInstruction> writes =
                Collections.synchronizedList(new ArrayList<GuacamoleInstruction>());
        private final Queue<GuacamoleInstruction> reads =
                new ConcurrentLinkedQueue<GuacamoleInstruction>();
        private final MemoryWriter writer = new MemoryWriter(writes);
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
                public GuacamoleInstruction readInstruction() {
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
        private boolean failEnd;
        private Runnable duringEnd;

        private MemoryWriter(List<GuacamoleInstruction> writes) {
            this.writes = writes;
        }

        @Override
        public void write(char[] chars, int offset, int length) throws GuacamoleException {
            writeInstruction(parseFrame(chars, offset, length));
        }

        @Override
        public void write(char[] chars) throws GuacamoleException {
            write(chars, 0, chars.length);
        }

        @Override
        public void writeInstruction(GuacamoleInstruction instruction) throws GuacamoleException {
            if ("end".equals(instruction.getOpcode())) {
                if (failEnd)
                    throw new GuacamoleException("synthetic write failure");
                if (duringEnd != null) {
                    Runnable callback = duringEnd;
                    duringEnd = null;
                    callback.run();
                }
            }
            writes.add(instruction);
        }
    }
}
