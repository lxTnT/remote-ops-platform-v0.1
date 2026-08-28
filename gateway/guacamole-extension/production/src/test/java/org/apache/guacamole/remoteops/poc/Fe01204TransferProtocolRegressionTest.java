/* FE012-04 POC ONLY. */
package org.apache.guacamole.remoteops.poc;

import java.io.IOException;
import java.nio.charset.StandardCharsets;
import java.nio.file.Files;
import java.nio.file.LinkOption;
import java.nio.file.Path;
import java.util.ArrayList;
import java.util.Arrays;
import java.util.Collections;
import java.util.LinkedList;
import java.util.List;
import java.util.Queue;
import java.util.concurrent.Executors;
import java.util.concurrent.ScheduledExecutorService;
import org.apache.guacamole.GuacamoleException;
import org.apache.guacamole.io.GuacamoleReader;
import org.apache.guacamole.io.GuacamoleWriter;
import org.apache.guacamole.net.GuacamoleSocket;
import org.apache.guacamole.net.GuacamoleTunnel;
import org.apache.guacamole.protocol.GuacamoleClientInformation;
import org.apache.guacamole.protocol.GuacamoleConfiguration;
import org.apache.guacamole.protocol.GuacamoleInstruction;
import org.apache.guacamole.protocol.GuacamoleProtocolVersion;
import org.junit.Assert;
import org.junit.After;
import org.junit.Assume;
import org.junit.Test;

/** Regression coverage for the review findings in the POC runtime. */
public final class Fe01204TransferProtocolRegressionTest {

    @After
    public void resetGlobalAdmissionGate() {
        Fe01204TransferProtocol.setGlobalTransfersEnabled(true);
    }

    private static final String DRIVE_PATH =
            "/transfer/0123456789abcdef0123456789abcdef";
    private static final String DIGEST =
            "0123456789abcdef0123456789abcdef0123456789abcdef0123456789abcdef";

    @Test
    public void uploadCompletesOnlyAfterEndAndSuccessAck() throws Exception {
        RecordingAuditStore audit = new RecordingAuditStore();
        Fe01204TransferProtocol protocol = protocol(audit);
        MemorySocket raw = raw();
        GuacamoleTunnel tunnel = connect(protocol, raw);

        tunnel.getSocket().getWriter().writeInstruction(new GuacamoleInstruction(
                "file", "4", "text/plain", "report.txt"));
        tunnel.getSocket().getWriter().writeInstruction(
                new GuacamoleInstruction("blob", "4", "aGk="));
        tunnel.getSocket().getWriter().writeInstruction(new GuacamoleInstruction("end", "4"));
        Assert.assertEquals(1, audit.events.size());
        raw.reads.add(new GuacamoleInstruction("ack", "4", "ok", "0"));
        Assert.assertEquals("ack", tunnel.getSocket().getReader().readInstruction().getOpcode());
        Assert.assertEquals(2, audit.events.size());
        Assert.assertEquals(Fe01204TransferEventBridge.EventKind.COMPLETE,
                audit.events.get(1).getKind());
        tunnel.close();
    }

    @Test
    public void uploadErrorAckAfterEndCannotBecomeComplete() throws Exception {
        RecordingAuditStore audit = new RecordingAuditStore();
        Fe01204TransferProtocol protocol = protocol(audit);
        MemorySocket raw = raw();
        raw.reads.add(new GuacamoleInstruction("ack", "5", "rejected", "23"));
        GuacamoleTunnel tunnel = connect(protocol, raw);

        tunnel.getSocket().getWriter().writeInstruction(new GuacamoleInstruction(
                "file", "5", "text/plain", "report.txt"));
        tunnel.getSocket().getWriter().writeInstruction(new GuacamoleInstruction("end", "5"));
        tunnel.getSocket().getReader().readInstruction();
        Assert.assertEquals(2, audit.events.size());
        Assert.assertEquals(Fe01204TransferEventBridge.EventKind.FAIL,
                audit.events.get(1).getKind());
        tunnel.close();
    }

    @Test
    public void downloadErrorBeforeEndCannotBecomeComplete() throws Exception {
        RecordingAuditStore audit = new RecordingAuditStore();
        Fe01204TransferProtocol protocol = protocol(audit);
        MemorySocket raw = raw(new GuacamoleInstruction("body", "object-8", "8", "text/plain", "in.txt"),
                new GuacamoleInstruction("blob", "8", "aGk="),
                new GuacamoleInstruction("ack", "8", "failed", "19"),
                new GuacamoleInstruction("end", "8"));
        GuacamoleTunnel tunnel = connect(protocol, raw);
        GuacamoleReader reader = tunnel.getSocket().getReader();
        reader.readInstruction();
        reader.readInstruction();
        reader.readInstruction();
        try {
            reader.readInstruction();
            Assert.fail("end after error must be rejected");
        }
        catch (GuacamoleException expected) {
            Assert.assertEquals("FILE_TRANSFER_STREAM_NOT_STARTED", expected.getMessage());
        }
        Assert.assertEquals(2, audit.events.size());
        Assert.assertEquals(Fe01204TransferEventBridge.EventKind.FAIL,
                audit.events.get(1).getKind());
        tunnel.close();
    }

    @Test
    public void browserFailureAckImmediatelyFailsTheActiveDownload() throws Exception {
        RecordingAuditStore audit = new RecordingAuditStore();
        Fe01204TransferProtocol protocol = protocol(audit);
        MemorySocket raw = raw(
                new GuacamoleInstruction("body", "object-18", "18", "text/plain", "in.txt"),
                new GuacamoleInstruction("end", "18"));
        GuacamoleTunnel tunnel = connect(protocol, raw);
        GuacamoleReader reader = tunnel.getSocket().getReader();
        Assert.assertEquals("body", reader.readInstruction().getOpcode());

        tunnel.getSocket().getWriter().writeInstruction(
                new GuacamoleInstruction("ack", "18", "browser write failed", "19"));

        Assert.assertTrue(raw.isOpen());
        Assert.assertTrue(raw.containsInstruction("ack", "18"));
        Assert.assertEquals(2, audit.events.size());
        Assert.assertEquals(Fe01204TransferEventBridge.EventKind.FAIL,
                audit.events.get(1).getKind());
        Assert.assertEquals("GUAC_ACK_19", audit.events.get(1).getReasonCode());
        try {
            reader.readInstruction();
            Assert.fail("end after browser failure ACK must be rejected");
        }
        catch (GuacamoleException expected) {
            Assert.assertEquals("FILE_TRANSFER_STREAM_NOT_STARTED", expected.getMessage());
        }
        Assert.assertTrue(tunnel.isOpen());
        tunnel.close();
    }

    @Test
    public void globalCancelAbortsTwoLiveTunnelsAndKeepsRdpOpen() throws Exception {
        RecordingAuditStore uploadAudit = new RecordingAuditStore();
        RecordingAuditStore downloadAudit = new RecordingAuditStore();
        Fe01204TransferProtocol uploadProtocol = protocol(uploadAudit);
        Fe01204TransferProtocol downloadProtocol = protocol(downloadAudit);
        MemorySocket uploadRaw = raw();
        MemorySocket downloadRaw = raw(
                new GuacamoleInstruction("body", "object-9", "9", "text/plain", "download.txt"),
                new GuacamoleInstruction("blob", "9", "aGk="));
        GuacamoleTunnel uploadTunnel = connect(uploadProtocol, uploadRaw);
        GuacamoleTunnel downloadTunnel = connect(downloadProtocol, downloadRaw);
        downloadTunnel.getSocket().getReader().readInstruction();
        downloadTunnel.getSocket().getReader().readInstruction();
        uploadTunnel.getSocket().getWriter().writeInstruction(new GuacamoleInstruction(
                "file", "3", "text/plain", "upload.txt"));
        Assert.assertEquals(2, Fe01204TransferProtocol.liveSocketCount());

        Fe01204TransferProtocol.cancelAllActive("operator-kill");

        Assert.assertTrue(uploadRaw.containsInstruction("end", "3"));
        Assert.assertTrue(uploadRaw.isOpen());
        Assert.assertTrue(downloadRaw.isOpen());
        Assert.assertTrue(uploadTunnel.getSocket().getReader().available());
        GuacamoleInstruction uploadAbort = uploadTunnel.getSocket().getReader()
                .readInstruction();
        Assert.assertEquals("ack", uploadAbort.getOpcode());
        Assert.assertEquals(Arrays.asList("3", "operator-kill", "1"), uploadAbort.getArgs());
        Assert.assertTrue(downloadTunnel.getSocket().getReader().available());
        GuacamoleInstruction downloadAbort = downloadTunnel.getSocket().getReader()
                .readInstruction();
        Assert.assertEquals("end", downloadAbort.getOpcode());
        Assert.assertEquals(Collections.singletonList("9"), downloadAbort.getArgs());
        Assert.assertTrue(downloadRaw.containsInstruction("ack", "9"));
        Assert.assertFalse(uploadRaw.containsOpcode("error"));
        Assert.assertFalse(downloadRaw.containsOpcode("error"));
        Assert.assertEquals(Fe01204TransferEventBridge.EventKind.CANCEL,
                uploadAudit.events.get(1).getKind());
        Assert.assertEquals(Fe01204TransferEventBridge.EventKind.CANCEL,
                downloadAudit.events.get(1).getKind());
        Assert.assertEquals("operator-kill", uploadAudit.events.get(1).getReasonCode());
        Assert.assertEquals("operator-kill", downloadAudit.events.get(1).getReasonCode());

        assertRejectedAfterCancel(uploadTunnel, "3");
        assertRejectedAfterCancel(downloadTunnel, "9");
        uploadTunnel.close();
        Assert.assertEquals(1, Fe01204TransferProtocol.liveSocketCount());
        downloadTunnel.close();
        Assert.assertEquals(0, Fe01204TransferProtocol.liveSocketCount());
    }

    @Test
    public void companionMonitorUsesTheLiveRegistryAndKeepsBothRdpSocketsOpen()
            throws Exception {
        Fe01204TransferProtocol.setGlobalTransfersEnabled(true);
        RecordingAuditStore uploadAudit = new RecordingAuditStore();
        RecordingAuditStore downloadAudit = new RecordingAuditStore();
        Fe01204TransferProtocol uploadProtocol = protocol(uploadAudit);
        Fe01204TransferProtocol downloadProtocol = protocol(downloadAudit);
        MemorySocket uploadRaw = raw();
        MemorySocket downloadRaw = raw(
                new GuacamoleInstruction("body", "object-10", "10", "text/plain", "d.txt"),
                new GuacamoleInstruction("blob", "10", "aGk="));
        GuacamoleTunnel uploadTunnel = connect(uploadProtocol, uploadRaw);
        GuacamoleTunnel downloadTunnel = connect(downloadProtocol, downloadRaw);
        ScheduledExecutorService executor = Executors.newSingleThreadScheduledExecutor();
        Fe01204CompanionMonitor monitor = new Fe01204CompanionMonitor(
                () -> false, executor, 250L, false);
        try {
            uploadTunnel.getSocket().getWriter().writeInstruction(new GuacamoleInstruction(
                    "file", "6", "text/plain", "u.txt"));
            downloadTunnel.getSocket().getReader().readInstruction();
            downloadTunnel.getSocket().getReader().readInstruction();
            Assert.assertEquals(2, Fe01204TransferProtocol.liveSocketCount());
            monitor.pollOnce();
            Assert.assertTrue(uploadRaw.isOpen());
            Assert.assertTrue(downloadRaw.isOpen());
            Assert.assertEquals("ack", uploadTunnel.getSocket().getReader()
                    .readInstruction().getOpcode());
            Assert.assertEquals("end", downloadTunnel.getSocket().getReader()
                    .readInstruction().getOpcode());
            Assert.assertFalse(uploadRaw.containsOpcode("error"));
            Assert.assertFalse(downloadRaw.containsOpcode("error"));
        }
        finally {
            monitor.close();
            executor.shutdownNow();
            uploadTunnel.close();
            downloadTunnel.close();
        }
    }

    @Test
    public void disabledCompanionStillPublishesPostCancelActivityWithoutClosingRdp()
            throws Exception {
        Fe01204TransferProtocol.setGlobalTransfersEnabled(true);
        RecordingAuditStore audit = new RecordingAuditStore();
        Fe01204TransferProtocol protocol = protocol(audit);
        MemorySocket raw = raw();
        GuacamoleTunnel tunnel = connect(protocol, raw);
        final List<Fe01204TransferRegistry.ActivitySnapshot[]> reports =
                new ArrayList<Fe01204TransferRegistry.ActivitySnapshot[]>();
        ScheduledExecutorService executor = Executors.newSingleThreadScheduledExecutor();
        Fe01204CompanionMonitor monitor = new Fe01204CompanionMonitor(
                () -> false, executor, 250L, false,
                snapshots -> reports.add(snapshots));
        try {
            tunnel.getSocket().getWriter().writeInstruction(new GuacamoleInstruction(
                    "file", "13", "text/plain", "cancelled.txt"));
            monitor.pollOnce();
            Assert.assertEquals(1, reports.size());
            Assert.assertEquals(1, reports.get(0).length);
            Assert.assertEquals(0, reports.get(0)[0].getActiveTransferCount());
            Assert.assertEquals(1, reports.get(0)[0].getRdpSocketCount());
            Assert.assertTrue(raw.isOpen());
        }
        finally {
            monitor.close();
            executor.shutdownNow();
            tunnel.close();
        }
    }

    @Test
    public void activitySourceRegistryHasAConcreteBound() {
        List<Fe01204TransferRegistry.ActivitySource> sources =
                new ArrayList<Fe01204TransferRegistry.ActivitySource>();
        try {
            Fe01204TransferRegistry.ActivitySnapshot[] pending =
                    Fe01204TransferRegistry.activitySnapshot();
            Fe01204TransferRegistry.acknowledgeActivityReport(pending);
            int existingCount = Fe01204TransferRegistry.activitySnapshot().length;
            int available = Fe01204TransferRegistry.MAX_ACTIVITY_SOURCES - existingCount;
            Assert.assertTrue("activity registry must leave room for the bound test", available > 0);
            for (int index = 0; index < available; index++) {
                final String leaseId = "lease-" + index;
                Fe01204TransferRegistry.ActivitySource source =
                        new Fe01204TransferRegistry.ActivitySource() {
                            @Override
                            public String activityLeaseId() {
                                return leaseId;
                            }

                            @Override
                            public int activityTransferCount() {
                                return 0;
                            }

                            @Override
                            public int activityRdpSocketCount() {
                                return 1;
                            }
                        };
                Fe01204TransferRegistry.registerActivitySource(source);
                sources.add(source);
            }
            try {
                Fe01204TransferRegistry.registerActivitySource(
                        new Fe01204TransferRegistry.ActivitySource() {
                            @Override
                            public String activityLeaseId() {
                                return "lease-overflow";
                            }

                            @Override
                            public int activityTransferCount() {
                                return 0;
                            }

                            @Override
                            public int activityRdpSocketCount() {
                                return 1;
                            }
                        });
                Assert.fail("activity registry overflow must fail closed");
            }
            catch (IllegalStateException expected) {
                Assert.assertTrue(expected.getMessage().contains("bounded"));
            }
            Assert.assertEquals(Fe01204TransferRegistry.MAX_ACTIVITY_SOURCES,
                    Fe01204TransferRegistry.activitySnapshot().length);
        }
        finally {
            for (Fe01204TransferRegistry.ActivitySource source : sources)
                Fe01204TransferRegistry.unregisterActivitySource(source);
        }
    }

    @Test
    public void companionMonitorReportsSameJvmActivityBeforeOpeningAdmission()
            throws Exception {
        Fe01204TransferProtocol.setGlobalTransfersEnabled(true);
        RecordingAuditStore audit = new RecordingAuditStore();
        Fe01204TransferProtocol protocol = protocol(audit);
        MemorySocket raw = raw();
        GuacamoleTunnel tunnel = connect(protocol, raw);
        final List<Fe01204TransferRegistry.ActivitySnapshot[]> reports =
                new ArrayList<Fe01204TransferRegistry.ActivitySnapshot[]>();
        ScheduledExecutorService executor = Executors.newSingleThreadScheduledExecutor();
        Fe01204CompanionMonitor monitor = new Fe01204CompanionMonitor(
                () -> true, executor, 250L, false,
                snapshots -> reports.add(snapshots));
        try {
            tunnel.getSocket().getWriter().writeInstruction(new GuacamoleInstruction(
                    "file", "12", "text/plain", "activity.txt"));
            monitor.pollOnce();
            Assert.assertEquals(1, reports.size());
            Fe01204TransferRegistry.ActivitySnapshot[] snapshot = reports.get(0);
            Fe01204TransferRegistry.ActivitySnapshot leaseReport = null;
            for (Fe01204TransferRegistry.ActivitySnapshot candidate : snapshot) {
                if ("lease-redacted".equals(candidate.getLeaseId()))
                    leaseReport = candidate;
            }
            Assert.assertNotNull("the live lease must be reported", leaseReport);
            Assert.assertEquals(1, leaseReport.getActiveTransferCount());
            Assert.assertEquals(1, leaseReport.getRdpSocketCount());
            Assert.assertTrue(raw.isOpen());
        }
        finally {
            monitor.close();
            executor.shutdownNow();
            tunnel.close();
        }
    }

    @Test
    public void finalSocketCloseProducesAcknowledgedZeroActivitySnapshot()
            throws Exception {
        Fe01204TransferProtocol.setGlobalTransfersEnabled(true);
        Fe01204TransferProtocol protocol = protocol(new RecordingAuditStore());
        GuacamoleTunnel tunnel = connect(protocol, raw());
        final List<Fe01204TransferRegistry.ActivitySnapshot[]> reports =
                new ArrayList<Fe01204TransferRegistry.ActivitySnapshot[]>();
        ScheduledExecutorService executor = Executors.newSingleThreadScheduledExecutor();
        Fe01204CompanionMonitor monitor = new Fe01204CompanionMonitor(
                () -> true, executor, 250L, false,
                snapshots -> reports.add(snapshots));
        try {
            monitor.pollOnce();
            tunnel.close();
            monitor.pollOnce();
            Fe01204TransferRegistry.ActivitySnapshot[] finalReport = reports.get(1);
            Assert.assertEquals(1, finalReport.length);
            Assert.assertEquals("lease-redacted", finalReport[0].getLeaseId());
            Assert.assertEquals(0, finalReport[0].getActiveTransferCount());
            Assert.assertEquals(0, finalReport[0].getRdpSocketCount());
            Assert.assertEquals(0, Fe01204TransferRegistry.activitySnapshot().length);
        }
        finally {
            monitor.close();
            executor.shutdownNow();
            if (tunnel.isOpen())
                tunnel.close();
        }
    }

    @Test
    public void unconnectedProtocolDoesNotLeakIntoGlobalRegistry() {
        int before = Fe01204TransferProtocol.liveSocketCount();
        Fe01204TransferProtocol protocol = protocol(new RecordingAuditStore());
        Assert.assertEquals(before, Fe01204TransferProtocol.liveSocketCount());
        Assert.assertEquals(0, protocol.activeTransferCount());
    }

    @Test
    public void closingOneTunnelLeavesSiblingLiveAndRegistered() throws Exception {
        Fe01204TransferProtocol protocol = protocol(new RecordingAuditStore());
        MemorySocket firstRaw = raw();
        MemorySocket secondRaw = raw();
        GuacamoleTunnel first = connect(protocol, firstRaw);
        GuacamoleTunnel second = connect(protocol, secondRaw);
        Assert.assertEquals(2, Fe01204TransferProtocol.liveSocketCount());
        first.close();
        Assert.assertEquals(1, Fe01204TransferProtocol.liveSocketCount());
        Assert.assertTrue(second.isOpen());
        Assert.assertTrue(secondRaw.isOpen());
        second.close();
        Assert.assertEquals(0, Fe01204TransferProtocol.liveSocketCount());
    }

    @Test
    public void rejectsWindowsUnsafeFilenamesBeforeForwarding() throws Exception {
        for (String filename : new String[] {
                "bad\0name.txt", "folder/file.txt", "folder\\file.txt", "..", "a..b.txt",
                "CON", "con.txt", "PRN.log", "AUX", "NUL.txt", "COM1", "LPT9",
                "line\nfeed.txt", "trailing."
        }) {
            RecordingAuditStore audit = new RecordingAuditStore();
            MemorySocket raw = raw();
            GuacamoleTunnel tunnel = connect(protocol(audit), raw);
            try {
                tunnel.getSocket().getWriter().writeInstruction(new GuacamoleInstruction(
                        "file", "1", "text/plain", filename));
                Assert.fail("filename should be rejected: " + filename);
            }
            catch (GuacamoleException expected) {
                Assert.assertEquals("FILE_TRANSFER_FILENAME_INVALID", expected.getMessage());
            }
            Assert.assertFalse(raw.containsInstruction("file", "1"));
            Assert.assertTrue(audit.events.isEmpty());
            tunnel.close();
        }
    }

    @Test
    public void putUsesSecondArgumentAsStreamAndRejectsInvalidArgumentsBeforeForwarding()
            throws Exception {
        for (GuacamoleInstruction instruction : new GuacamoleInstruction[] {
                new GuacamoleInstruction("put", "object-7", "not-a-stream",
                        "application/octet-stream", "upload.txt"),
                new GuacamoleInstruction("put", "object\n7", "7",
                        "application/octet-stream", "upload.txt")
        }) {
            RecordingAuditStore audit = new RecordingAuditStore();
            MemorySocket raw = raw();
            GuacamoleTunnel tunnel = connect(protocol(audit), raw);
            try {
                tunnel.getSocket().getWriter().writeInstruction(instruction);
                Assert.fail("invalid put arguments must be rejected");
            }
            catch (GuacamoleException expected) {
                Assert.assertTrue(expected.getMessage().contains("FILE_TRANSFER_"));
            }
            Assert.assertFalse(raw.containsInstruction("put", "7"));
            Assert.assertTrue(audit.events.isEmpty());
            tunnel.close();
        }
    }

    @Test
    public void auditIsStructuredJsonlAndRejectsControlInjection() throws Exception {
        Path directory = Files.createTempDirectory("fe01204-audit-test");
        Path path = directory.resolve("audit.jsonl");
        try {
            Fe01204AuditStore store = new Fe01204AuditStore(path);
            Fe01204TransferEventBridge.EventContext context =
                    new Fe01204TransferEventBridge.EventContext(
                            "lease-\"quoted", "operator-\\quoted", "transfer-1",
                            Fe01204TransferEventBridge.Direction.UPLOAD, "txt", DIGEST);
            new Fe01204TransferEventBridge(store).start(context);
            String line = new String(Files.readAllBytes(path), StandardCharsets.UTF_8);
            Assert.assertTrue(line.startsWith("{\"event\":\"START\""));
            Assert.assertTrue(line.contains("\\\"quoted"));
            Assert.assertTrue(line.contains("\\\\quoted"));
            try {
                new Fe01204TransferEventBridge.EventContext(
                        "lease\nforged", "operator", "transfer",
                        Fe01204TransferEventBridge.Direction.UPLOAD, "txt", DIGEST);
                Assert.fail("control characters must be rejected");
            }
            catch (IllegalArgumentException expected) {
                // expected
            }
            try {
                new Fe01204TransferEventBridge(store).cancel(context, "reason\nforged");
                Assert.fail("reason controls must be rejected");
            }
            catch (IllegalArgumentException expected) {
                // expected
            }
        }
        finally {
            Files.deleteIfExists(path);
            Files.deleteIfExists(directory);
        }
    }

    @Test
    public void heldAuditChannelDoesNotFollowSwappedSymlink() throws Exception {
        Path root = Files.createTempDirectory("fe01204-audit-root");
        Path outside = Files.createTempDirectory("fe01204-audit-outside");
        Path path = root.resolve("audit.jsonl");
        Path outsidePath = outside.resolve("escaped.jsonl");
        Fe01204AuditStore store = null;
        try {
            Files.write(path, new byte[0]);
            store = Fe01204AuditStore.withinRoot(root, path);
            Files.delete(path);
            try {
                Files.createSymbolicLink(path, outsidePath);
            }
            catch (UnsupportedOperationException exception) {
                Assume.assumeTrue("symlink support is required", false);
            }
            catch (SecurityException exception) {
                Assume.assumeTrue("symlink permission is required", false);
            }
            new Fe01204TransferEventBridge(store).start(context());
            Assert.assertFalse("swapped symlink must not receive audit data",
                    Files.exists(outsidePath));
        }
        finally {
            if (store != null)
                store.close();
            deleteTree(root);
            deleteTree(outside);
        }
    }

    @Test
    public void transferDirectoryGuardBindsOpaqueLeaseToRealPrecreatedDirectory()
            throws Exception {
        Path root = Files.createTempDirectory("fe01204-transfer-root");
        String lease = "0123456789abcdef0123456789abcdef";
        try {
            Path leasePath = root.resolve(lease);
            Files.createDirectories(leasePath);
            Assert.assertEquals(leasePath.toRealPath(),
                    Fe01204TransferDirectoryGuard.validate(root, DRIVE_PATH));
            for (String invalid : new String[] {
                    "/transfer/short", "/transfer/../outside", "/transfer/a/child",
                    "/other/" + lease
            }) {
                try {
                    Fe01204TransferDirectoryGuard.validate(root, invalid);
                    Assert.fail("invalid transfer path must be rejected: " + invalid);
                }
                catch (IOException expected) {
                    // expected
                }
            }
            Path outside = Files.createTempDirectory("fe01204-transfer-outside");
            try {
                String escapedLease = "fedcba9876543210fedcba9876543210";
                Path escaped = root.resolve(escapedLease);
                try {
                    Files.createSymbolicLink(escaped, outside);
                }
                catch (UnsupportedOperationException exception) {
                    Assume.assumeTrue("symlink support is required", false);
                }
                catch (SecurityException exception) {
                    Assume.assumeTrue("symlink permission is required", false);
                }
                try {
                    Fe01204TransferDirectoryGuard.validate(root, "/transfer/" + escapedLease);
                    Assert.fail("symlink lease directory must be rejected");
                }
                catch (IOException expected) {
                    // expected
                }
            }
            finally {
                deleteTree(outside);
            }
        }
        finally {
            deleteTree(root);
        }
    }

    @Test
    public void transferDirectoryGuardRejectsRootReplacement() throws Exception {
        Path root = Files.createTempDirectory("fe01204-transfer-root-replace");
        String lease = "0123456789abcdef0123456789abcdef";
        Path oldRoot = root.resolveSibling(root.getFileName().toString() + "-old");
        try {
            Files.createDirectories(root.resolve(lease));
            Fe01204TransferDirectoryGuard guard = new Fe01204TransferDirectoryGuard(root);
            Object fileKey = Files.readAttributes(root,
                    java.nio.file.attribute.BasicFileAttributes.class,
                    LinkOption.NOFOLLOW_LINKS).fileKey();
            Assume.assumeTrue("file-key support is required", fileKey != null);
            Files.move(root, oldRoot);
            Files.createDirectories(root.resolve(lease));
            try {
                guard.resolve(DRIVE_PATH);
                Assert.fail("replaced transfer root must be rejected");
            }
            catch (IOException expected) {
                Assert.assertTrue(expected.getMessage().contains("replaced"));
            }
        }
        finally {
            deleteTree(root);
            deleteTree(oldRoot);
        }
    }

    private static void assertRejectedAfterCancel(GuacamoleTunnel tunnel, String stream)
            throws Exception {
        try {
            tunnel.getSocket().getWriter().writeInstruction(new GuacamoleInstruction(
                    "blob", stream, "aGk="));
            Assert.fail("blob after cancellation must be rejected");
        }
        catch (GuacamoleException expected) {
            Assert.assertTrue(expected.getMessage().contains("FILE_TRANSFER_STREAM_"));
        }
        try {
            tunnel.getSocket().getWriter().writeInstruction(new GuacamoleInstruction(
                    "end", stream));
            Assert.fail("end after cancellation must be rejected");
        }
        catch (GuacamoleException expected) {
            Assert.assertTrue(expected.getMessage().contains("FILE_TRANSFER_STREAM_"));
        }
    }

    private static Fe01204TransferEventBridge.EventContext context() {
        return new Fe01204TransferEventBridge.EventContext(
                "lease-redacted", "operator-redacted", "transfer-redacted",
                Fe01204TransferEventBridge.Direction.UPLOAD, "txt", DIGEST);
    }

    private static void deleteTree(Path root) throws IOException {
        if (!Files.exists(root, java.nio.file.LinkOption.NOFOLLOW_LINKS))
            return;
        java.nio.file.DirectoryStream<Path> children = Files.newDirectoryStream(root);
        try {
            for (Path child : children) {
                if (Files.isDirectory(child, java.nio.file.LinkOption.NOFOLLOW_LINKS))
                    deleteTree(child);
                else
                    Files.deleteIfExists(child);
            }
        }
        finally {
            children.close();
        }
        Files.deleteIfExists(root);
    }

    private static Fe01204TransferProtocol protocol(RecordingAuditStore audit) {
        return new Fe01204TransferProtocol(
                new Fe01204DrivePolicy(true, true, "RemoteOps", DRIVE_PATH, true),
                new Fe01204TransferEventBridge(audit), "lease-redacted", "operator-redacted");
    }

    private static GuacamoleTunnel connect(Fe01204TransferProtocol protocol, MemorySocket raw)
            throws Exception {
        GuacamoleConfiguration configuration = new GuacamoleConfiguration();
        configuration.setProtocol("rdp");
        configuration.setParameter("hostname", "target.invalid");
        return new Fe01204Connection("conn", "conn", configuration, protocol, ignored -> raw)
                .connect(new GuacamoleClientInformation(), Collections.<String, String>emptyMap());
    }

    private static MemorySocket raw(GuacamoleInstruction... instructions) {
        List<GuacamoleInstruction> all = new ArrayList<GuacamoleInstruction>();
        all.add(new GuacamoleInstruction("args", GuacamoleProtocolVersion.LATEST.toString()));
        all.add(new GuacamoleInstruction("ready", "guac-connection"));
        all.addAll(Arrays.asList(instructions));
        return new MemorySocket(all.toArray(new GuacamoleInstruction[all.size()]));
    }

    private static final class RecordingAuditStore extends Fe01204AuditStore {
        private final List<Fe01204TransferEventBridge.TransferEvent> events =
                new ArrayList<Fe01204TransferEventBridge.TransferEvent>();

        private RecordingAuditStore() {
            super((Path) null);
        }

        @Override
        public void persist(Fe01204TransferEventBridge.TransferEvent event) {
            events.add(event);
        }
    }

    private static final class MemorySocket implements GuacamoleSocket {
        private final Queue<GuacamoleInstruction> reads = new LinkedList<GuacamoleInstruction>();
        private final List<GuacamoleInstruction> writes =
                new ArrayList<GuacamoleInstruction>();
        private final MemoryWriter writer = new MemoryWriter(writes);
        private boolean open = true;

        private MemorySocket(GuacamoleInstruction... instructions) {
            reads.addAll(Arrays.asList(instructions));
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
                    if (reads.isEmpty())
                        throw new GuacamoleException("no queued test instruction");
                    return reads.remove();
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
            for (GuacamoleInstruction instruction : writes) {
                if (opcode.equals(instruction.getOpcode()) && instruction.getArgs() != null
                        && instruction.getArgs().contains(stream))
                    return true;
            }
            return false;
        }

        private boolean containsOpcode(String opcode) {
            for (GuacamoleInstruction instruction : writes) {
                if (opcode.equals(instruction.getOpcode()))
                    return true;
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
            // Instruction-level calls are used by these protocol tests.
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
