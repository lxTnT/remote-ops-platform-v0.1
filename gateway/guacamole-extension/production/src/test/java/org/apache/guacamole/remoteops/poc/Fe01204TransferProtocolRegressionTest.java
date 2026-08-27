/* FE012-04 POC ONLY. */
package org.apache.guacamole.remoteops.poc;

import java.io.IOException;
import java.nio.charset.StandardCharsets;
import java.nio.file.Files;
import java.nio.file.Path;
import java.util.ArrayList;
import java.util.Arrays;
import java.util.Collections;
import java.util.LinkedList;
import java.util.List;
import java.util.Queue;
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
import org.junit.Test;

/** Regression coverage for the review findings in the POC runtime. */
public final class Fe01204TransferProtocolRegressionTest {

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
        MemorySocket raw = raw(new GuacamoleInstruction("body", "8", "text/plain", "in.txt"),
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
    public void globalCancelAbortsTwoLiveTunnelsAndKeepsRdpOpen() throws Exception {
        RecordingAuditStore uploadAudit = new RecordingAuditStore();
        RecordingAuditStore downloadAudit = new RecordingAuditStore();
        Fe01204TransferProtocol uploadProtocol = protocol(uploadAudit);
        Fe01204TransferProtocol downloadProtocol = protocol(downloadAudit);
        MemorySocket uploadRaw = raw();
        MemorySocket downloadRaw = raw(
                new GuacamoleInstruction("body", "9", "text/plain", "download.txt"),
                new GuacamoleInstruction("blob", "9", "aGk="));
        GuacamoleTunnel uploadTunnel = connect(uploadProtocol, uploadRaw);
        GuacamoleTunnel downloadTunnel = connect(downloadProtocol, downloadRaw);
        downloadTunnel.getSocket().getReader().readInstruction();
        downloadTunnel.getSocket().getReader().readInstruction();
        uploadTunnel.getSocket().getWriter().writeInstruction(new GuacamoleInstruction(
                "file", "3", "text/plain", "upload.txt"));
        Assert.assertEquals(2, Fe01204TransferProtocol.liveSocketCount());

        Fe01204TransferProtocol.cancelAllActive("operator-kill");

        Assert.assertTrue(uploadRaw.containsInstruction("ack", "3"));
        Assert.assertTrue(uploadRaw.isOpen());
        Assert.assertTrue(downloadRaw.isOpen());
        Assert.assertTrue(downloadTunnel.getSocket().getReader().available());
        Assert.assertEquals("error", downloadTunnel.getSocket().getReader()
                .readInstruction().getOpcode());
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
