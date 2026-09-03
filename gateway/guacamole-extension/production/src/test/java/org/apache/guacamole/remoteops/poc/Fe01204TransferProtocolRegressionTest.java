/* FE012-04 POC ONLY. */
package org.apache.guacamole.remoteops.poc;

import com.sun.net.httpserver.HttpsConfigurator;
import com.sun.net.httpserver.HttpsParameters;
import com.sun.net.httpserver.HttpsServer;
import java.io.IOException;
import java.io.InputStream;
import java.io.OutputStream;
import java.net.InetSocketAddress;
import java.nio.charset.StandardCharsets;
import java.nio.file.Files;
import java.nio.file.LinkOption;
import java.nio.file.Path;
import java.security.KeyPair;
import java.security.KeyPairGenerator;
import java.security.KeyStore;
import java.security.SecureRandom;
import java.security.cert.X509Certificate;
import java.util.ArrayList;
import java.util.Arrays;
import java.util.Collections;
import java.util.HashMap;
import java.util.LinkedList;
import java.util.List;
import java.util.Map;
import java.util.Queue;
import java.util.concurrent.CountDownLatch;
import java.util.concurrent.Executors;
import java.util.concurrent.TimeUnit;
import java.util.concurrent.ScheduledExecutorService;
import java.util.concurrent.atomic.AtomicBoolean;
import java.util.concurrent.atomic.AtomicLong;
import java.util.concurrent.atomic.AtomicReference;
import java.util.function.LongSupplier;
import javax.net.ssl.KeyManagerFactory;
import javax.net.ssl.SSLContext;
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
import sun.security.x509.AlgorithmId;
import sun.security.x509.CertificateAlgorithmId;
import sun.security.x509.CertificateSerialNumber;
import sun.security.x509.CertificateValidity;
import sun.security.x509.CertificateVersion;
import sun.security.x509.CertificateX509Key;
import sun.security.x509.X500Name;
import sun.security.x509.X509CertImpl;
import sun.security.x509.X509CertInfo;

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
    private static final String FILESYSTEM_INDEX_MIME =
            "application/vnd.glyptodon.guacamole.stream-index+json";

    @Test
    public void filesystemRootIndexStreamPassesThroughWithoutTransferState() throws Exception {
        RecordingAuditStore audit = new RecordingAuditStore();
        Fe01204TransferProtocol protocol = protocol(audit);
        MemorySocket raw = raw(
                new GuacamoleInstruction("body", "object-root", "21", FILESYSTEM_INDEX_MIME, "/"),
                new GuacamoleInstruction("blob", "21", "e30="),
                new GuacamoleInstruction("end", "21"));
        GuacamoleTunnel tunnel = connect(protocol, raw);
        try {
            GuacamoleReader reader = tunnel.getSocket().getReader();
            GuacamoleInstruction body = reader.readInstruction();
            Assert.assertEquals("body", body.getOpcode());
            Assert.assertEquals(
                    Arrays.asList("object-root", "21", FILESYSTEM_INDEX_MIME, "/"),
                    body.getArgs());
            GuacamoleInstruction blob = reader.readInstruction();
            Assert.assertEquals("blob", blob.getOpcode());
            Assert.assertEquals(Arrays.asList("21", "e30="), blob.getArgs());
            GuacamoleInstruction end = reader.readInstruction();
            Assert.assertEquals("end", end.getOpcode());
            Assert.assertEquals(Collections.singletonList("21"), end.getArgs());
            Assert.assertEquals(0, protocol.activeTransferCount());
            Assert.assertTrue(raw.isOpen());
            Assert.assertTrue(tunnel.isOpen());
            Assert.assertTrue("filesystem metadata must not create audit events",
                    audit.events.isEmpty());
        }
        finally {
            tunnel.close();
        }
    }

    @Test
    public void companyForeignServerStreamsAfterMetadataRemainTransparent() throws Exception {
        RecordingAuditStore audit = new RecordingAuditStore();
        Fe01204TransferProtocol protocol = protocol(audit);
        MemorySocket raw = raw(
                // Redacted company sequence: filesystem -> metadata body/ack ->
                // metadata data -> audio/clipboard/audioinput -> foreign stream.
                new GuacamoleInstruction("filesystem", "21", "Remote Files"),
                new GuacamoleInstruction("body", "object-root", "21",
                        FILESYSTEM_INDEX_MIME, "/"),
                new GuacamoleInstruction("blob", "21", "e30="),
                new GuacamoleInstruction("end", "21"),
                new GuacamoleInstruction("audio", "audio-1"),
                new GuacamoleInstruction("clipboard", "clipboard-1"),
                new GuacamoleInstruction("audioinput", "audioinput-1"),
                new GuacamoleInstruction("blob", "901", "e30="),
                new GuacamoleInstruction("end", "901"),
                new GuacamoleInstruction("ack", "901", "foreign ack", "19"),
                new GuacamoleInstruction("error", "901", "foreign error", "769"));
        GuacamoleTunnel tunnel = connect(protocol, raw);
        try {
            GuacamoleReader reader = tunnel.getSocket().getReader();
            Assert.assertEquals("filesystem", reader.readInstruction().getOpcode());
            Assert.assertEquals("body", reader.readInstruction().getOpcode());
            tunnel.getSocket().getWriter().writeInstruction(
                    new GuacamoleInstruction("ack", "21", "metadata ready", "0"));
            Assert.assertEquals("blob", reader.readInstruction().getOpcode());
            Assert.assertEquals("end", reader.readInstruction().getOpcode());
            GuacamoleInstruction[] forwardedForeign = new GuacamoleInstruction[] {
                    new GuacamoleInstruction("audio", "audio-1"),
                    new GuacamoleInstruction("clipboard", "clipboard-1"),
                    new GuacamoleInstruction("audioinput", "audioinput-1"),
                    new GuacamoleInstruction("blob", "901", "e30="),
                    new GuacamoleInstruction("end", "901"),
                    new GuacamoleInstruction("ack", "901", "foreign ack", "19"),
                    new GuacamoleInstruction("error", "901", "foreign error", "769")
            };
            for (GuacamoleInstruction expected : forwardedForeign) {
                GuacamoleInstruction actual = reader.readInstruction();
                Assert.assertEquals(expected.getOpcode(), actual.getOpcode());
                Assert.assertEquals(expected.getArgs(), actual.getArgs());
            }
            Assert.assertEquals(0, protocol.activeTransferCount());
            Assert.assertEquals(0, protocol.metadataStreamCount());
            Assert.assertTrue(raw.isOpen());
            Assert.assertTrue(tunnel.isOpen());
            Assert.assertTrue("foreign streams must not create transfer audit events",
                    audit.events.isEmpty());
        }
        finally {
            tunnel.close();
        }
    }

    @Test
    public void lateMetadataAckAfterServerEndIsTransparent() throws Exception {
        RecordingAuditStore audit = new RecordingAuditStore();
        Fe01204TransferProtocol protocol = protocol(audit);
        MemorySocket raw = raw(
                new GuacamoleInstruction("body", "object-root", "23", FILESYSTEM_INDEX_MIME,
                        "/"),
                new GuacamoleInstruction("blob", "23", "e30="),
                new GuacamoleInstruction("end", "23"));
        GuacamoleTunnel tunnel = connect(protocol, raw);
        try {
            GuacamoleReader reader = tunnel.getSocket().getReader();
            GuacamoleWriter writer = tunnel.getSocket().getWriter();
            Assert.assertEquals("body", reader.readInstruction().getOpcode());
            writer.writeInstruction(new GuacamoleInstruction(
                    "ack", "23", "metadata-ready", "0"));
            Assert.assertEquals("blob", reader.readInstruction().getOpcode());
            Assert.assertEquals("end", reader.readInstruction().getOpcode());

            // Real browsers can emit a second ACK after guacd has already
            // closed the filesystem index stream.  The bounded metadata
            // tombstone consumes it instead of falling through to the
            // download ACK path and killing the decorated tunnel.
            writer.writeInstruction(new GuacamoleInstruction(
                    "ack", "23", "metadata-late", "0"));
            Assert.assertEquals(0, protocol.metadataStreamCount());
            Assert.assertEquals(0, protocol.activeTransferCount());
            Assert.assertTrue(raw.isOpen());
            Assert.assertTrue(tunnel.isOpen());
            Assert.assertTrue(audit.events.isEmpty());
        }
        finally {
            tunnel.close();
        }
    }

    @Test
    public void disconnectCancelsUploadBeforeShortWindowReconnectCanReuseStream()
            throws Exception {
        RecordingAuditStore audit = new RecordingAuditStore();
        Fe01204TransferProtocol protocol = new Fe01204TransferProtocol(
                new Fe01204DrivePolicy(true, false, "RemoteOps", DRIVE_PATH, true),
                new Fe01204TransferEventBridge(audit), "lease-reconnect", "operator-redacted");
        MemorySocket firstRaw = raw(
                new GuacamoleInstruction("ack", "0", "upload-complete", "0"),
                new GuacamoleInstruction("disconnect"));
        MemorySocket repeatedRaw = raw();
        MemorySocket reconnectRaw = raw(
                new GuacamoleInstruction("ack", "0", "upload-complete", "0"));
        GuacamoleTunnel firstTunnel = connect(protocol, firstRaw);
        GuacamoleTunnel repeatedTunnel = null;
        GuacamoleTunnel reconnectTunnel = null;
        try {
            GuacamoleWriter firstWriter = firstTunnel.getSocket().getWriter();
            firstWriter.writeInstruction(new GuacamoleInstruction(
                    "file", "0", "text/plain", "initial.txt"));
            firstWriter.writeInstruction(new GuacamoleInstruction("blob", "0", "aGk="));
            firstWriter.writeInstruction(new GuacamoleInstruction("end", "0"));
            Assert.assertEquals("ack", firstTunnel.getSocket().getReader()
                    .readInstruction().getOpcode());

            // Leave a second upload in-flight. The real field sequence can
            // deliver disconnect before the wrapper close callback.
            firstWriter.writeInstruction(new GuacamoleInstruction(
                    "file", "1", "text/plain", "interrupted.txt"));
            Assert.assertTrue(firstRaw.containsInstruction("file", "1"));
            Assert.assertEquals("disconnect", firstTunnel.getSocket().getReader()
                    .readInstruction().getOpcode());

            // Two short-window reconnect attempts must not be blocked by the
            // abandoned stream's direction reservation.
            repeatedTunnel = connect(protocol, repeatedRaw);
            repeatedTunnel.close();
            reconnectTunnel = connect(protocol, reconnectRaw);
            GuacamoleWriter reconnectWriter = reconnectTunnel.getSocket().getWriter();
            reconnectWriter.writeInstruction(new GuacamoleInstruction(
                    "file", "0", "text/plain", "after-reconnect.txt"));
            reconnectWriter.writeInstruction(new GuacamoleInstruction("blob", "0", "aGk="));
            reconnectWriter.writeInstruction(new GuacamoleInstruction("end", "0"));
            GuacamoleInstruction reconnectAck = reconnectTunnel.getSocket().getReader()
                    .readInstruction();

            Assert.assertTrue("new upload must be forwarded after disconnect",
                    reconnectRaw.containsInstruction("file", "0"));
            Assert.assertEquals("ack", reconnectAck.getOpcode());
            Assert.assertEquals(Arrays.asList("0", "upload-complete", "0"),
                    reconnectAck.getArgs());
            Assert.assertEquals(Fe01204TransferEventBridge.EventKind.CANCEL,
                    audit.events.get(3).getKind());
            Assert.assertEquals(6, audit.events.size());
            Assert.assertEquals(0, protocol.activeTransferCount());
            Assert.assertTrue(firstRaw.isOpen());
            Assert.assertTrue(reconnectRaw.isOpen());
        }
        finally {
            if (reconnectTunnel != null)
                reconnectTunnel.close();
            if (repeatedTunnel != null)
                repeatedTunnel.close();
            firstTunnel.close();
        }
    }

    @Test
    public void sharedDriveMenuDownloadNormalizesRdpBackslashPath() throws Exception {
        RecordingAuditStore audit = new RecordingAuditStore();
        Fe01204TransferProtocol protocol = protocol(audit);
        MemorySocket raw = raw(
                new GuacamoleInstruction("body", "object-menu", "0",
                        "application/octet-stream", "\\menu.txt"),
                new GuacamoleInstruction("blob", "0", "bWVudS1kb3dubG9hZA=="),
                new GuacamoleInstruction("end", "0"));
        GuacamoleTunnel tunnel = connect(protocol, raw);
        try {
            GuacamoleWriter writer = tunnel.getSocket().getWriter();
            writer.writeInstruction(new GuacamoleInstruction("get", "drive", "\\menu.txt"));
            GuacamoleReader reader = tunnel.getSocket().getReader();
            Assert.assertEquals("body", reader.readInstruction().getOpcode());
            writer.writeInstruction(new GuacamoleInstruction("ack", "0", "ok", "0"));
            Assert.assertEquals("blob", reader.readInstruction().getOpcode());
            Assert.assertEquals("end", reader.readInstruction().getOpcode());
            Assert.assertEquals(2, audit.events.size());
            Assert.assertEquals(Fe01204TransferEventBridge.EventKind.START,
                    audit.events.get(0).getKind());
            Assert.assertEquals(Fe01204TransferEventBridge.EventKind.COMPLETE,
                    audit.events.get(1).getKind());
            Assert.assertTrue(raw.containsInstruction("get", "\\menu.txt"));
            Assert.assertTrue(raw.containsInstruction("ack", "0"));
            Assert.assertTrue(raw.isOpen());
            Assert.assertTrue(tunnel.isOpen());
        }
        finally {
            tunnel.close();
        }
    }

    @Test
    public void companyForeignClientStreamsRemainTransparent() throws Exception {
        RecordingAuditStore audit = new RecordingAuditStore();
        Fe01204TransferProtocol protocol = protocol(audit);
        MemorySocket raw = raw();
        GuacamoleTunnel tunnel = connect(protocol, raw);
        try {
            GuacamoleInstruction[] foreign = new GuacamoleInstruction[] {
                // The declaration instructions are intentionally from the
                // companion stream family, not file-transfer state.
                new GuacamoleInstruction("filesystem", "22", "Remote Files"),
                new GuacamoleInstruction("audio", "audio-2"),
                new GuacamoleInstruction("clipboard", "clipboard-2"),
                new GuacamoleInstruction("audioinput", "audioinput-2"),
                new GuacamoleInstruction("blob", "902", "e30="),
                new GuacamoleInstruction("end", "902"),
                new GuacamoleInstruction("ack", "902", "foreign ack", "19"),
                new GuacamoleInstruction("error", "902", "foreign error", "769")
            };
            int writesBeforeForeign = raw.writes.size();
            for (GuacamoleInstruction instruction : foreign)
                tunnel.getSocket().getWriter().writeInstruction(instruction);

            Assert.assertEquals(foreign.length, raw.writes.size() - writesBeforeForeign);
            for (int index = 0; index < foreign.length; index++) {
                Assert.assertEquals(foreign[index].getOpcode(),
                        raw.writes.get(index + writesBeforeForeign).getOpcode());
                Assert.assertEquals(foreign[index].getArgs(),
                        raw.writes.get(index + writesBeforeForeign).getArgs());
            }
            Assert.assertEquals(0, protocol.activeTransferCount());
            Assert.assertEquals(0, protocol.metadataStreamCount());
            Assert.assertTrue(raw.isOpen());
            Assert.assertTrue(tunnel.isOpen());
            Assert.assertTrue("foreign streams must not create transfer audit events",
                    audit.events.isEmpty());
        }
        finally {
            tunnel.close();
        }
    }

    @Test
    public void fragmentedRawFramesRemainBufferedAndFramed() throws Exception {
        Fe01204TransferProtocol writerProtocol = protocol(new RecordingAuditStore());
        MemorySocket writerRaw = raw();
        GuacamoleTunnel writerTunnel = connect(writerProtocol, writerRaw);
        String encoded = new GuacamoleInstruction("audio", "fragmented-audio").toString();
        int split = encoded.length() / 2;
        try {
            GuacamoleWriter writer = writerTunnel.getSocket().getWriter();
            writer.write(encoded.substring(0, split).toCharArray());
            Assert.assertEquals("an incomplete frame must remain buffered", "",
                    writerRaw.rawWrites.toString());
            writer.write(encoded.substring(split).toCharArray());
            Assert.assertEquals(encoded, writerRaw.rawWrites.toString());
            Assert.assertTrue(writerRaw.isOpen());
            Assert.assertTrue(writerTunnel.isOpen());
        }
        finally {
            writerTunnel.close();
        }

        Fe01204TransferProtocol readerProtocol = protocol(new RecordingAuditStore());
        MemorySocket readerRaw = raw();
        readerRaw.charReads.add(encoded.substring(0, split).toCharArray());
        readerRaw.charReads.add(encoded.substring(split).toCharArray());
        GuacamoleTunnel readerTunnel = connect(readerProtocol, readerRaw);
        try {
            GuacamoleReader reader = readerTunnel.getSocket().getReader();
            Assert.assertEquals(0, reader.read().length);
            Assert.assertEquals(encoded, new String(reader.read()));
            Assert.assertTrue(readerRaw.isOpen());
            Assert.assertTrue(readerTunnel.isOpen());
        }
        finally {
            readerTunnel.close();
        }
    }

    @Test
    public void oversizedFragmentedFrameFailsClosedWithoutClosingTunnel() throws Exception {
        Fe01204TransferProtocol protocol = protocol(new RecordingAuditStore());
        MemorySocket raw = raw();
        GuacamoleTunnel tunnel = connect(protocol, raw);
        try {
            GuacamoleWriter writer = tunnel.getSocket().getWriter();
            String header = Integer.toString(Fe01204TransferSocket.MAX_INSTRUCTION_BUFFER_CHARS)
                    + ".";
            writer.write(header.toCharArray());
            char[] chunk = new char[Fe01204TransferSocket.MAX_INSTRUCTION_BUFFER_CHARS
                    - header.length()];
            Arrays.fill(chunk, 'x');
            writer.write(chunk);
            try {
                writer.write(new char[] {'x'});
                Assert.fail("incomplete frame must be bounded");
            }
            catch (GuacamoleException expected) {
                Assert.assertEquals("INSTRUCTION_BUFFER_LIMIT_EXCEEDED",
                        expected.getMessage());
            }
            Assert.assertTrue(raw.isOpen());
            Assert.assertTrue(tunnel.isOpen());
            Assert.assertEquals("", raw.rawWrites.toString());
        }
        finally {
            tunnel.close();
        }
    }

    @Test
    public void foreignStreamStillRejectsMalformedEncodingAndArguments() throws Exception {
        RecordingAuditStore audit = new RecordingAuditStore();
        Fe01204TransferProtocol protocol = protocol(audit);
        MemorySocket raw = raw();
        GuacamoleTunnel tunnel = connect(protocol, raw);
        try {
            int writesBeforeInvalid = raw.writes.size();
            try {
                tunnel.getSocket().getWriter().writeInstruction(
                        new GuacamoleInstruction("blob", "903", "not-base64"));
                Assert.fail("foreign invalid blob encoding must be rejected");
            }
            catch (GuacamoleException expected) {
                Assert.assertEquals("INVALID_BLOB_BASE64", expected.getMessage());
            }
            try {
                tunnel.getSocket().getWriter().writeInstruction(
                        new GuacamoleInstruction("ack", "903", "bad status", "not-a-code"));
                Assert.fail("foreign invalid ACK status must be rejected");
            }
            catch (GuacamoleException expected) {
                Assert.assertEquals("Invalid ack code", expected.getMessage());
            }
            try {
                tunnel.getSocket().getWriter().writeInstruction(
                        new GuacamoleInstruction("error", "903", "bad error", "not-a-code"));
                Assert.fail("foreign invalid error status must be rejected");
            }
            catch (GuacamoleException expected) {
                Assert.assertEquals("Invalid error code", expected.getMessage());
            }
            Assert.assertEquals(writesBeforeInvalid, raw.writes.size());
            Assert.assertEquals(0, protocol.activeTransferCount());
            Assert.assertEquals(0, protocol.metadataStreamCount());
            Assert.assertTrue(raw.isOpen());
            Assert.assertTrue(tunnel.isOpen());
            Assert.assertTrue(audit.events.isEmpty());
        }
        finally {
            tunnel.close();
        }
    }

    @Test
    public void lateRegisteredDownloadDataDoesNotKillTunnel() throws Exception {
        RecordingAuditStore audit = new RecordingAuditStore();
        Fe01204TransferProtocol protocol = protocol(audit);
        MemorySocket raw = raw(
                new GuacamoleInstruction("body", "object-late", "904", "text/plain", "late.txt"),
                new GuacamoleInstruction("blob", "904", "aGk="),
                new GuacamoleInstruction("end", "904"),
                new GuacamoleInstruction("blob", "904", "aGk="),
                new GuacamoleInstruction("end", "904"),
                new GuacamoleInstruction("sync", "after-terminal"));
        GuacamoleTunnel tunnel = connect(protocol, raw);
        try {
            GuacamoleReader reader = tunnel.getSocket().getReader();
            GuacamoleWriter writer = tunnel.getSocket().getWriter();
            Assert.assertEquals("body", reader.readInstruction().getOpcode());
            Assert.assertEquals("blob", reader.readInstruction().getOpcode());
            Assert.assertEquals("end", reader.readInstruction().getOpcode());
            Assert.assertEquals("sync", reader.readInstruction().getOpcode());
            Assert.assertEquals(2, audit.events.size());
            Assert.assertEquals(Fe01204TransferEventBridge.EventKind.COMPLETE,
                    audit.events.get(1).getKind());
            Assert.assertEquals(0, protocol.activeTransferCount());
            Assert.assertTrue(raw.isOpen());
            Assert.assertTrue(tunnel.isOpen());
            Assert.assertEquals(1, protocol.transferTerminalCount());

            // A successful terminal is only a late-data guard. Protocol
            // control duplicates (ACK/error) remain transparent and must not
            // be confused with the blocked-stream tombstone used by policy
            // or audit refusals.
            int writesBeforeTerminalControl = raw.writes.size();
            writer.writeInstruction(new GuacamoleInstruction(
                    "ack", "904", "late-success", "0"));
            writer.writeInstruction(new GuacamoleInstruction(
                    "error", "904", "late-success", "19"));
            Assert.assertEquals(writesBeforeTerminalControl + 2, raw.writes.size());
        }
        finally {
            tunnel.close();
        }
    }

    @Test
    public void lateRegisteredUploadDataDoesNotKillTunnel() throws Exception {
        RecordingAuditStore audit = new RecordingAuditStore();
        Fe01204TransferProtocol protocol = protocol(audit);
        MemorySocket raw = raw(new GuacamoleInstruction("ack", "905", "ok", "0"));
        GuacamoleTunnel tunnel = connect(protocol, raw);
        try {
            GuacamoleWriter writer = tunnel.getSocket().getWriter();
            writer.writeInstruction(new GuacamoleInstruction(
                    "file", "905", "text/plain", "late.txt"));
            writer.writeInstruction(new GuacamoleInstruction("blob", "905", "aGk="));
            writer.writeInstruction(new GuacamoleInstruction("end", "905"));
            Assert.assertEquals("ack", tunnel.getSocket().getReader()
                    .readInstruction().getOpcode());
            int writesBeforeLate = raw.writes.size();
            writer.writeInstruction(new GuacamoleInstruction("blob", "905", "aGk="));
            writer.writeInstruction(new GuacamoleInstruction("end", "905"));
            Assert.assertEquals(writesBeforeLate, raw.writes.size());
            Assert.assertEquals(2, audit.events.size());
            Assert.assertEquals(0, protocol.activeTransferCount());
            Assert.assertEquals(1, protocol.transferTerminalCount());
            // A valid new transfer explicitly reuses the stream and replaces
            // the bounded terminal marker instead of being swallowed as late.
            raw.reads.add(new GuacamoleInstruction("ack", "905", "ok", "0"));
            writer.writeInstruction(new GuacamoleInstruction(
                    "file", "905", "text/plain", "reused.txt"));
            writer.writeInstruction(new GuacamoleInstruction("blob", "905", "aGk="));
            writer.writeInstruction(new GuacamoleInstruction("end", "905"));
            Assert.assertEquals("ack", tunnel.getSocket().getReader()
                    .readInstruction().getOpcode());
            Assert.assertEquals(4, audit.events.size());
            Assert.assertEquals(0, protocol.activeTransferCount());
            Assert.assertEquals(1, protocol.transferTerminalCount());
            Assert.assertTrue(raw.isOpen());
            Assert.assertTrue(tunnel.isOpen());
        }
        finally {
            tunnel.close();
        }
    }

    @Test
    public void policyRejectionUsesPerStreamAbortAndKeepsTunnelOpen() throws Exception {
        RecordingAuditStore uploadAudit = new RecordingAuditStore();
        Fe01204TransferProtocol uploadProtocol = new Fe01204TransferProtocol(
                new Fe01204DrivePolicy(false, true, "RemoteOps", DRIVE_PATH, true),
                new Fe01204TransferEventBridge(uploadAudit), "lease-redacted", "operator-redacted");
        MemorySocket uploadRaw = raw();
        GuacamoleTunnel uploadTunnel = connect(uploadProtocol, uploadRaw);
        try {
            uploadTunnel.getSocket().getWriter().writeInstruction(new GuacamoleInstruction(
                    "file", "906", "text/plain", "blocked.txt"));
            Assert.assertTrue(uploadRaw.containsInstruction("end", "906"));
            Assert.assertFalse(uploadRaw.containsInstruction("file", "906"));
            Assert.assertEquals(Arrays.asList("906", "FILE_TRANSFER_DIRECTION_DISABLED", "1"),
                    uploadTunnel.getSocket().getReader().readInstruction().getArgs());
            int uploadWritesBeforeLate = uploadRaw.writes.size();
            uploadTunnel.getSocket().getWriter().writeInstruction(
                    new GuacamoleInstruction("blob", "906", "aGk="));
            uploadTunnel.getSocket().getWriter().writeInstruction(
                    new GuacamoleInstruction("end", "906"));
            uploadTunnel.getSocket().getWriter().writeInstruction(
                    new GuacamoleInstruction("ack", "906", "late", "0"));
            uploadTunnel.getSocket().getWriter().writeInstruction(
                    new GuacamoleInstruction("error", "906", "late", "19"));
            Assert.assertEquals("a rejected upload stream must absorb late data",
                    uploadWritesBeforeLate, uploadRaw.writes.size());
            Assert.assertTrue(uploadRaw.isOpen());
            Assert.assertTrue(uploadTunnel.isOpen());
            Assert.assertTrue(uploadAudit.events.isEmpty());
        }
        finally {
            uploadTunnel.close();
        }

        RecordingAuditStore downloadAudit = new RecordingAuditStore();
        Fe01204TransferProtocol downloadProtocol = new Fe01204TransferProtocol(
                new Fe01204DrivePolicy(true, false, "RemoteOps", DRIVE_PATH, true),
                new Fe01204TransferEventBridge(downloadAudit), "lease-redacted", "operator-redacted");
        MemorySocket downloadRaw = raw(new GuacamoleInstruction(
                "body", "object-blocked", "907", "text/plain", "blocked.txt"));
        GuacamoleTunnel downloadTunnel = connect(downloadProtocol, downloadRaw);
        try {
            GuacamoleInstruction downloadAbort = downloadTunnel.getSocket().getReader()
                    .readInstruction();
            Assert.assertEquals("end", downloadAbort.getOpcode());
            Assert.assertEquals(Collections.singletonList("907"), downloadAbort.getArgs());
            Assert.assertTrue(downloadRaw.containsInstruction("ack", "907"));
            downloadRaw.reads.add(new GuacamoleInstruction("blob", "907", "aGk="));
            downloadRaw.reads.add(new GuacamoleInstruction("end", "907"));
            downloadRaw.reads.add(new GuacamoleInstruction("ack", "907", "late", "0"));
            downloadRaw.reads.add(new GuacamoleInstruction("error", "907", "late", "19"));
            downloadRaw.reads.add(new GuacamoleInstruction("sync", "after-rejection"));
            Assert.assertEquals("sync", downloadTunnel.getSocket().getReader()
                    .readInstruction().getOpcode());
            Assert.assertTrue(downloadRaw.isOpen());
            Assert.assertTrue(downloadTunnel.isOpen());
            Assert.assertTrue(downloadAudit.events.isEmpty());
        }
        finally {
            downloadTunnel.close();
        }
    }

    @Test
    public void fourDrivePoliciesPreserveOwnTransferAndAbortMatrix() throws Exception {
        assertDrivePolicy(new Fe01204DrivePolicy(false, false, "RemoteOps", DRIVE_PATH, true),
                false, false, "908");
        assertDrivePolicy(new Fe01204DrivePolicy(true, false, "RemoteOps", DRIVE_PATH, true),
                true, false, "909");
        assertDrivePolicy(new Fe01204DrivePolicy(false, true, "RemoteOps", DRIVE_PATH, true),
                false, true, "910");
        assertDrivePolicy(new Fe01204DrivePolicy(true, true, "RemoteOps", DRIVE_PATH, true),
                true, true, "911");
    }

    private static void assertDrivePolicy(Fe01204DrivePolicy policy,
            boolean uploadEnabled, boolean downloadEnabled, String stream) throws Exception {
        RecordingAuditStore uploadAudit = new RecordingAuditStore();
        Fe01204TransferProtocol uploadProtocol = new Fe01204TransferProtocol(
                policy, new Fe01204TransferEventBridge(uploadAudit),
                "lease-redacted", "operator-redacted");
        MemorySocket uploadRaw = raw();
        if (uploadEnabled)
            uploadRaw.reads.add(new GuacamoleInstruction("ack", stream, "ok", "0"));
        GuacamoleTunnel uploadTunnel = connect(uploadProtocol, uploadRaw);
        try {
            GuacamoleWriter writer = uploadTunnel.getSocket().getWriter();
            writer.writeInstruction(new GuacamoleInstruction(
                    "file", stream, "text/plain", "matrix.txt"));
            if (uploadEnabled) {
                writer.writeInstruction(new GuacamoleInstruction("blob", stream, "aGk="));
                writer.writeInstruction(new GuacamoleInstruction("end", stream));
                Assert.assertEquals("ack", uploadTunnel.getSocket().getReader()
                        .readInstruction().getOpcode());
                Assert.assertEquals(2, uploadAudit.events.size());
                Assert.assertEquals(Fe01204TransferEventBridge.EventKind.COMPLETE,
                        uploadAudit.events.get(1).getKind());
            }
            else {
                Assert.assertFalse(uploadRaw.containsInstruction("file", stream));
                Assert.assertTrue(uploadRaw.containsInstruction("end", stream));
                Assert.assertEquals(Arrays.asList(stream, "FILE_TRANSFER_DIRECTION_DISABLED", "1"),
                        uploadTunnel.getSocket().getReader().readInstruction().getArgs());
                Assert.assertTrue(uploadAudit.events.isEmpty());
            }
            Assert.assertTrue(uploadRaw.isOpen());
            Assert.assertTrue(uploadTunnel.isOpen());
        }
        finally {
            uploadTunnel.close();
        }

        RecordingAuditStore downloadAudit = new RecordingAuditStore();
        Fe01204TransferProtocol downloadProtocol = new Fe01204TransferProtocol(
                policy, new Fe01204TransferEventBridge(downloadAudit),
                "lease-redacted", "operator-redacted");
        MemorySocket downloadRaw = raw(
                new GuacamoleInstruction("body", "object-matrix", stream,
                        "text/plain", "matrix.txt"),
                new GuacamoleInstruction("blob", stream, "aGk="),
                new GuacamoleInstruction("end", stream));
        GuacamoleTunnel downloadTunnel = connect(downloadProtocol, downloadRaw);
        try {
            GuacamoleReader reader = downloadTunnel.getSocket().getReader();
            if (downloadEnabled) {
                Assert.assertEquals("body", reader.readInstruction().getOpcode());
                Assert.assertEquals("blob", reader.readInstruction().getOpcode());
                Assert.assertEquals("end", reader.readInstruction().getOpcode());
                Assert.assertEquals(2, downloadAudit.events.size());
                Assert.assertEquals(Fe01204TransferEventBridge.EventKind.COMPLETE,
                        downloadAudit.events.get(1).getKind());
            }
            else {
                GuacamoleInstruction abort = reader.readInstruction();
                Assert.assertEquals("end", abort.getOpcode());
                Assert.assertEquals(Collections.singletonList(stream), abort.getArgs());
                Assert.assertTrue(downloadRaw.containsInstruction("ack", stream));
                Assert.assertTrue(downloadAudit.events.isEmpty());
            }
            Assert.assertTrue(downloadRaw.isOpen());
            Assert.assertTrue(downloadTunnel.isOpen());
        }
        finally {
            downloadTunnel.close();
        }
    }

    @Test
    public void oppositeDirectionMetadataBlobAndEndRemainTransparent() throws Exception {
        RecordingAuditStore audit = new RecordingAuditStore();
        Fe01204TransferProtocol protocol = protocol(audit);
        MemorySocket raw = raw(
                new GuacamoleInstruction("body", "object-root", "51", FILESYSTEM_INDEX_MIME, "/"),
                new GuacamoleInstruction("blob", "51", "e30="),
                new GuacamoleInstruction("end", "51"));
        GuacamoleTunnel tunnel = connect(protocol, raw);
        try {
            GuacamoleReader reader = tunnel.getSocket().getReader();
            Assert.assertEquals("body", reader.readInstruction().getOpcode());
            tunnel.getSocket().getWriter().writeInstruction(
                    new GuacamoleInstruction("ack", "51", "ok", "0"));

            // Metadata data travels server -> client. A same-stream client
            // blob/end is outside the client-side registration and must be
            // forwarded rather than interpreted as an upload.
            tunnel.getSocket().getWriter().writeInstruction(
                    new GuacamoleInstruction("blob", "51", "e30="));
            tunnel.getSocket().getWriter().writeInstruction(
                    new GuacamoleInstruction("end", "51"));
            Assert.assertTrue(raw.containsInstruction("blob", "51"));
            Assert.assertTrue(raw.containsInstruction("end", "51"));

            Assert.assertEquals(0, protocol.activeTransferCount());
            Assert.assertEquals(1, protocol.metadataStreamCount());
            Assert.assertEquals("blob", reader.readInstruction().getOpcode());
            Assert.assertEquals("end", reader.readInstruction().getOpcode());
            Assert.assertEquals(0, protocol.metadataStreamCount());

            // Once the server data side is terminal, a structurally valid ACK
            // is a harmless late duplicate and must not kill the tunnel.
            raw.reads.add(new GuacamoleInstruction("ack", "51", "wrong side", "0"));
            Assert.assertEquals("ack", reader.readInstruction().getOpcode());

            // Terminal data duplicates are diagnosed and dropped. They must
            // not be mistaken for a new upload or reach the raw socket.
            int writesBeforeLate = raw.writes.size();
            tunnel.getSocket().getWriter().writeInstruction(
                    new GuacamoleInstruction("blob", "51", "e30="));
            tunnel.getSocket().getWriter().writeInstruction(
                    new GuacamoleInstruction("end", "51"));
            Assert.assertEquals(writesBeforeLate, raw.writes.size());

            // Terminal ACKs are consumed as harmless duplicates and remain
            // transparent in either direction.
            tunnel.getSocket().getWriter().writeInstruction(
                    new GuacamoleInstruction("ack", "51", "late", "0"));
            Assert.assertTrue(raw.containsInstruction("ack", "51"));
            Assert.assertTrue(raw.isOpen());
            Assert.assertTrue(tunnel.isOpen());
            Assert.assertTrue("filesystem metadata must not create audit events",
                    audit.events.isEmpty());
        }
        finally {
            tunnel.close();
        }
    }

    @Test
    public void companySixStepMetadataSequenceKeepsLateAckTransparent() throws Exception {
        RecordingAuditStore audit = new RecordingAuditStore();
        Fe01204TransferProtocol protocol = protocol(audit);
        MemorySocket raw = raw(
                // Server body(index, "/") -> client ack(0) -> server blob ->
                // server end -> client ack(0) -> server error.  The final
                // error is queued as control evidence from the field trace;
                // importantly, the late ACK itself must not create it or kill
                // the decorated socket.
                new GuacamoleInstruction("body", "object-root", "54",
                        FILESYSTEM_INDEX_MIME, "/"),
                new GuacamoleInstruction("blob", "54", "e30="),
                new GuacamoleInstruction("end", "54"),
                new GuacamoleInstruction("error", "metadata control evidence", "769"));
        GuacamoleTunnel tunnel = connect(protocol, raw);
        try {
            GuacamoleReader reader = tunnel.getSocket().getReader();
            Assert.assertEquals("body", reader.readInstruction().getOpcode());
            tunnel.getSocket().getWriter().writeInstruction(
                    new GuacamoleInstruction("ack", "54", "metadata ready", "0"));
            Assert.assertEquals("blob", reader.readInstruction().getOpcode());
            Assert.assertEquals("end", reader.readInstruction().getOpcode());
            tunnel.getSocket().getWriter().writeInstruction(
                    new GuacamoleInstruction("ack", "54", "metadata closed", "0"));
            Assert.assertEquals("error", reader.readInstruction().getOpcode());
            Assert.assertEquals(0, protocol.activeTransferCount());
            Assert.assertEquals(0, protocol.metadataStreamCount());
            Assert.assertEquals(0, audit.events.size());
            Assert.assertTrue(raw.isOpen());
            Assert.assertTrue(tunnel.isOpen());
        }
        finally {
            tunnel.close();
        }
    }

    @Test
    public void duplicateMetadataBlobAndEndAfterTerminalAreDroppedWithDiagnostic() throws Exception {
        RecordingAuditStore audit = new RecordingAuditStore();
        final List<Fe01204TransferDiagnostics.Event> diagnostics =
                new ArrayList<Fe01204TransferDiagnostics.Event>();
        Fe01204TransferProtocol protocol = protocol(audit, diagnostics::add);
        MemorySocket raw = raw(
                new GuacamoleInstruction("body", "object-root", "57", FILESYSTEM_INDEX_MIME, "/"),
                new GuacamoleInstruction("blob", "57", "e30="),
                new GuacamoleInstruction("end", "57"),
                // A browser/guacd implementation may repeat terminal metadata
                // instructions after the stream has already been closed.
                new GuacamoleInstruction("blob", "57", "not-base64"),
                new GuacamoleInstruction("end", "57"),
                new GuacamoleInstruction("sync", "after-late-metadata"));
        GuacamoleTunnel tunnel = connect(protocol, raw);
        try {
            GuacamoleReader reader = tunnel.getSocket().getReader();
            Assert.assertEquals("body", reader.readInstruction().getOpcode());
            Assert.assertEquals("blob", reader.readInstruction().getOpcode());
            Assert.assertEquals("end", reader.readInstruction().getOpcode());
            Assert.assertEquals("sync", reader.readInstruction().getOpcode());
            Assert.assertEquals(2, diagnostics.size());
            for (Fe01204TransferDiagnostics.Event event : diagnostics) {
                Assert.assertEquals("FOREIGN_OR_LATE_STREAM_DROPPED", event.getErrorCode());
                Assert.assertTrue(event.isRecentTerminal());
            }
            Assert.assertEquals(0, protocol.activeTransferCount());
            Assert.assertTrue(raw.isOpen());
            Assert.assertTrue(tunnel.isOpen());
            Assert.assertTrue("metadata terminal instructions must not emit audit events",
                    audit.events.isEmpty());
        }
        finally {
            tunnel.close();
        }
    }

    @Test
    public void failedAckAfterMetadataTerminalIsHarmlessDuplicate() throws Exception {
        RecordingAuditStore audit = new RecordingAuditStore();
        Fe01204TransferProtocol protocol = protocol(audit);
        MemorySocket raw = raw(
                new GuacamoleInstruction("body", "object-root", "63",
                        FILESYSTEM_INDEX_MIME, "/"),
                new GuacamoleInstruction("blob", "63", "e30="),
                new GuacamoleInstruction("end", "63"),
                new GuacamoleInstruction("blob", "63", "e30="),
                new GuacamoleInstruction("sync", "after-ack"));
        GuacamoleTunnel tunnel = connect(protocol, raw);
        try {
            GuacamoleReader reader = tunnel.getSocket().getReader();
            readMetadata(reader);
            Assert.assertEquals(1, protocol.metadataTerminalCount());

            // A failed ACK after terminal metadata is a structurally valid
            // late duplicate. It must not fall through to transfer failure or
            // kill the tunnel.
            tunnel.getSocket().getWriter().writeInstruction(
                    new GuacamoleInstruction("ack", "63", "metadata failed", "19"));
            Assert.assertEquals(1, protocol.metadataTerminalCount());
            Assert.assertEquals("sync", reader.readInstruction().getOpcode());
            Assert.assertTrue(raw.isOpen());
            Assert.assertEquals(0, protocol.activeTransferCount());
            Assert.assertTrue(audit.events.isEmpty());
        }
        finally {
            tunnel.close();
        }
    }

    @Test
    public void lateMetadataBlobAndEndAreDroppedAcrossDirections() throws Exception {
        RecordingAuditStore audit = new RecordingAuditStore();
        Fe01204TransferProtocol protocol = protocol(audit);
        MemorySocket raw = raw(
                new GuacamoleInstruction("body", "object-root", "65",
                        FILESYSTEM_INDEX_MIME, "/"),
                new GuacamoleInstruction("blob", "65", "e30="),
                new GuacamoleInstruction("end", "65"),
                // Same-direction terminal duplicates are consumed and dropped.
                new GuacamoleInstruction("blob", "65", "e30="),
                new GuacamoleInstruction("end", "65"),
                new GuacamoleInstruction("sync", "after-terminal"));
        GuacamoleTunnel tunnel = connect(protocol, raw);
        try {
            GuacamoleReader reader = tunnel.getSocket().getReader();
            readMetadata(reader);

            // A terminal stream remains scoped to this socket. Late data is
            // diagnosed and dropped rather than entering a new transfer.
            int writesBeforeLate = raw.writes.size();
            Assert.assertEquals("sync", reader.readInstruction().getOpcode());
            // The duplicate frames above are consumed by the reader.  The
            // sync sentinel proves the reader continued past both drops
            // without turning an empty queue into a tunnel failure.
            tunnel.getSocket().getWriter().writeInstruction(
                    new GuacamoleInstruction("blob", "65", "e30="));
            tunnel.getSocket().getWriter().writeInstruction(
                    new GuacamoleInstruction("end", "65"));
            Assert.assertEquals(writesBeforeLate, raw.writes.size());
            Assert.assertEquals(0, protocol.activeTransferCount());
            Assert.assertEquals(0, protocol.metadataStreamCount());
            Assert.assertEquals(1, protocol.metadataTerminalCount());
            Assert.assertTrue(raw.isOpen());
            Assert.assertTrue(tunnel.isOpen());
            Assert.assertTrue(audit.events.isEmpty());
        }
        finally {
            tunnel.close();
        }
    }

    @Test
    public void unknownFailedAckIsTransparentButActiveTransferFailureStillRevokes()
            throws Exception {
        RecordingAuditStore audit = new RecordingAuditStore();
        Fe01204TransferProtocol protocol = protocol(audit);
        MemorySocket raw = raw();
        GuacamoleTunnel tunnel = connect(protocol, raw);
        try {
            GuacamoleReader reader = tunnel.getSocket().getReader();
            tunnel.getSocket().getWriter().writeInstruction(
                    new GuacamoleInstruction("ack", "64", "unknown failed", "19"));
            Assert.assertTrue(raw.containsInstruction("ack", "64"));

            tunnel.getSocket().getWriter().writeInstruction(new GuacamoleInstruction(
                    "file", "64", "text/plain", "after-unknown.txt"));
            raw.reads.add(new GuacamoleInstruction("ack", "64", "active failed", "19"));
            Assert.assertEquals("ack", reader.readInstruction().getOpcode());
            Assert.assertEquals(0, protocol.activeTransferCount());
            Assert.assertEquals(2, audit.events.size());
            Assert.assertEquals(Fe01204TransferEventBridge.EventKind.FAIL,
                    audit.events.get(1).getKind());
            Assert.assertEquals("GUAC_ACK_19", audit.events.get(1).getReasonCode());
            Assert.assertTrue(raw.isOpen());
        }
        finally {
            tunnel.close();
        }
    }

    @Test
    public void metadataTerminalStateIsBoundedAndExpiresWithoutSleep() throws Exception {
        AtomicLong clock = new AtomicLong(1_000L);
        RecordingAuditStore audit = new RecordingAuditStore();
        Fe01204TransferProtocol protocol = protocol(audit, clock::get, 2, 10L);
        MemorySocket firstRaw = raw(
                new GuacamoleInstruction("body", "object-first", "58", FILESYSTEM_INDEX_MIME, "/"),
                new GuacamoleInstruction("blob", "58", "e30="),
                new GuacamoleInstruction("end", "58"));
        MemorySocket secondRaw = raw(
                new GuacamoleInstruction("body", "object-second", "59", FILESYSTEM_INDEX_MIME, "/"),
                new GuacamoleInstruction("blob", "59", "e30="),
                new GuacamoleInstruction("end", "59"));
        MemorySocket thirdRaw = raw(
                new GuacamoleInstruction("body", "object-third", "60", FILESYSTEM_INDEX_MIME, "/"),
                new GuacamoleInstruction("blob", "60", "e30="),
                new GuacamoleInstruction("end", "60"));
        GuacamoleTunnel first = connect(protocol, firstRaw);
        GuacamoleTunnel second = connect(protocol, secondRaw);
        GuacamoleTunnel third = connect(protocol, thirdRaw);
        try {
            GuacamoleReader firstReader = first.getSocket().getReader();
            GuacamoleReader secondReader = second.getSocket().getReader();
            GuacamoleReader thirdReader = third.getSocket().getReader();
            readMetadata(firstReader);
            readMetadata(secondReader);
            Assert.assertEquals(2, protocol.metadataTerminalCount());
            readMetadata(thirdReader);
            Assert.assertEquals(2, protocol.metadataTerminalCount());

            // Capacity eviction makes the first socket's old stream foreign;
            // a structurally valid late blob is transparent.
            firstRaw.reads.add(new GuacamoleInstruction("blob", "58", "e30="));
            Assert.assertEquals("blob", firstReader.readInstruction().getOpcode());

            clock.addAndGet(11L);
            Assert.assertEquals(0, protocol.metadataTerminalCount());
            secondRaw.reads.add(new GuacamoleInstruction("end", "59"));
            Assert.assertEquals("end", secondReader.readInstruction().getOpcode());
        }
        finally {
            first.close();
            second.close();
            third.close();
        }
    }

    @Test
    public void metadataTerminalIsImmediatelyReplacedByLegitimateStreamReuse() throws Exception {
        AtomicLong clock = new AtomicLong(2_000L);
        RecordingAuditStore audit = new RecordingAuditStore();
        Fe01204TransferProtocol protocol = protocol(audit, clock::get, 8, 100L);
        MemorySocket raw = raw(
                new GuacamoleInstruction("body", "object-index", "61", FILESYSTEM_INDEX_MIME, "/"),
                new GuacamoleInstruction("blob", "61", "e30="),
                new GuacamoleInstruction("end", "61"),
                new GuacamoleInstruction("body", "object-file", "61", "text/plain", "report.txt"),
                new GuacamoleInstruction("blob", "61", "aGk="),
                new GuacamoleInstruction("end", "61"));
        GuacamoleTunnel tunnel = connect(protocol, raw);
        try {
            GuacamoleReader reader = tunnel.getSocket().getReader();
            readMetadata(reader);
            Assert.assertEquals(1, protocol.metadataTerminalCount());
            Assert.assertEquals("body", reader.readInstruction().getOpcode());
            Assert.assertEquals(0, protocol.metadataTerminalCount());
            Assert.assertEquals("blob", reader.readInstruction().getOpcode());
            Assert.assertEquals("end", reader.readInstruction().getOpcode());
            Assert.assertEquals(0, protocol.activeTransferCount());
            Assert.assertEquals(2, audit.events.size());
        }
        finally {
            tunnel.close();
        }
    }

    @Test
    public void metadataTerminalIsSocketScopedAndClearedOnSocketClose() throws Exception {
        RecordingAuditStore audit = new RecordingAuditStore();
        Fe01204TransferProtocol protocol = protocol(audit);
        MemorySocket firstRaw = raw(
                new GuacamoleInstruction("body", "object-first", "62", FILESYSTEM_INDEX_MIME, "/"),
                new GuacamoleInstruction("blob", "62", "e30="),
                new GuacamoleInstruction("end", "62"));
        MemorySocket secondRaw = raw();
        GuacamoleTunnel first = connect(protocol, firstRaw);
        GuacamoleTunnel second = connect(protocol, secondRaw);
        try {
            GuacamoleReader firstReader = first.getSocket().getReader();
            readMetadata(firstReader);
            Assert.assertEquals(1, protocol.metadataTerminalCount());
            second.getSocket().getWriter().writeInstruction(
                    new GuacamoleInstruction("blob", "62", "e30="));
            Assert.assertTrue("a terminal from another socket must not be consumed",
                    secondRaw.containsInstruction("blob", "62"));
            first.close();
            Assert.assertEquals(0, protocol.metadataTerminalCount());
        }
        finally {
            if (first.isOpen())
                first.close();
            second.close();
        }
    }

    @Test
    public void protocolRejectsMalformedUnknownStreamAndEmitsOnlyBoundedDiagnosticFields()
            throws Exception {
        RecordingAuditStore audit = new RecordingAuditStore();
        final List<Fe01204TransferDiagnostics.Event> diagnostics =
                new ArrayList<Fe01204TransferDiagnostics.Event>();
        Fe01204TransferProtocol protocol = protocol(audit, diagnostics::add);
        MemorySocket raw = raw();
        GuacamoleTunnel tunnel = connect(protocol, raw);
        try {
            try {
                tunnel.getSocket().getWriter().writeInstruction(new GuacamoleInstruction(
                        "blob", "63",
                        "payload=/secret/report.txt ip=198.51.100.24 account=alice@example.invalid"));
                Assert.fail("malformed unknown stream blob must remain fail closed");
            }
            catch (GuacamoleException expected) {
                Assert.assertEquals("INVALID_BLOB_BASE64", expected.getMessage());
            }
            Assert.assertEquals(1, diagnostics.size());
            Fe01204TransferDiagnostics.Event event = diagnostics.get(0);
            Assert.assertEquals("CLIENT", event.getDirection());
            Assert.assertEquals("blob", event.getOpcode());
            Assert.assertEquals("63", event.getStream());
            Assert.assertEquals("PROTOCOL_REJECTED", event.getErrorCode());
            Assert.assertFalse(event.isActive());
            Assert.assertFalse(event.isRecentTerminal());
            Assert.assertEquals(16, event.getSocketDigest().length());
            Assert.assertFalse(event.toString().contains("payload"));
            Assert.assertFalse(event.toString().contains("secret"));
            Assert.assertFalse(event.toString().contains("report.txt"));
            Assert.assertFalse(event.toString().contains("198.51.100.24"));
            Assert.assertFalse(event.toString().contains("alice@example.invalid"));
            Assert.assertFalse(event.toString().contains(raw.toString()));
            Assert.assertTrue(raw.isOpen());
            Assert.assertTrue(tunnel.isOpen());
        }
        finally {
            tunnel.close();
        }
    }

    @Test
    public void clientMetadataErrorReleasesStreamForRealUpload() throws Exception {
        RecordingAuditStore audit = new RecordingAuditStore();
        Fe01204TransferProtocol protocol = protocol(audit);
        MemorySocket raw = raw(new GuacamoleInstruction(
                "body", "object-error", "52", FILESYSTEM_INDEX_MIME, "/"));
        GuacamoleTunnel tunnel = connect(protocol, raw);
        try {
            GuacamoleReader reader = tunnel.getSocket().getReader();
            Assert.assertEquals("body", reader.readInstruction().getOpcode());

            tunnel.getSocket().getWriter().writeInstruction(new GuacamoleInstruction(
                    "error", "52", "metadata failed", "19"));
            Assert.assertEquals(0, protocol.metadataStreamCount());
            Assert.assertEquals(0, protocol.activeTransferCount());
            Assert.assertTrue(raw.containsInstruction("error", "52"));
            Assert.assertTrue(raw.isOpen());

            tunnel.getSocket().getWriter().writeInstruction(new GuacamoleInstruction(
                    "file", "52", "text/plain", "after-error.txt"));
            tunnel.getSocket().getWriter().writeInstruction(new GuacamoleInstruction(
                    "blob", "52", "aGk="));
            tunnel.getSocket().getWriter().writeInstruction(new GuacamoleInstruction(
                    "end", "52"));
            Assert.assertEquals(1, protocol.activeTransferCount());
            raw.reads.add(new GuacamoleInstruction("ack", "52", "ok", "0"));
            Assert.assertEquals("ack", reader.readInstruction().getOpcode());
            Assert.assertEquals(0, protocol.activeTransferCount());
            Assert.assertEquals(2, audit.events.size());
            Assert.assertEquals(Fe01204TransferEventBridge.EventKind.START,
                    audit.events.get(0).getKind());
            Assert.assertEquals(Fe01204TransferEventBridge.EventKind.COMPLETE,
                    audit.events.get(1).getKind());
        }
        finally {
            tunnel.close();
        }
    }

    @Test
    public void clientSocketErrorClearsOnlyItsMetadataAndPreservesSibling() throws Exception {
        RecordingAuditStore audit = new RecordingAuditStore();
        Fe01204TransferProtocol protocol = protocol(audit);
        MemorySocket firstRaw = raw(new GuacamoleInstruction(
                "body", "object-first", "53", FILESYSTEM_INDEX_MIME, "/first"));
        MemorySocket secondRaw = raw(new GuacamoleInstruction(
                "body", "object-second", "53", FILESYSTEM_INDEX_MIME, "/second"),
                new GuacamoleInstruction("blob", "53", "e30="),
                new GuacamoleInstruction("end", "53"));
        GuacamoleTunnel first = connect(protocol, firstRaw);
        GuacamoleTunnel second = connect(protocol, secondRaw);
        try {
            Assert.assertEquals("body", first.getSocket().getReader()
                    .readInstruction().getOpcode());
            Assert.assertEquals("body", second.getSocket().getReader()
                    .readInstruction().getOpcode());
            Assert.assertEquals(2, protocol.metadataStreamCount());

            first.getSocket().getWriter().writeInstruction(new GuacamoleInstruction(
                    "error", "socket failed", "19"));
            Assert.assertEquals(1, protocol.metadataStreamCount());
            Assert.assertTrue(firstRaw.containsInstruction("error", "socket failed"));
            Assert.assertTrue(firstRaw.isOpen());

            GuacamoleReader secondReader = second.getSocket().getReader();
            Assert.assertEquals("blob", secondReader.readInstruction().getOpcode());
            Assert.assertEquals("end", secondReader.readInstruction().getOpcode());
            Assert.assertEquals(0, protocol.metadataStreamCount());
            Assert.assertEquals(0, protocol.activeTransferCount());
            Assert.assertTrue(secondRaw.isOpen());
            Assert.assertTrue(audit.events.isEmpty());
        }
        finally {
            first.close();
            second.close();
        }
    }

    @Test
    public void activeMetadataSameDirectionSuccessAckFailsClosedAndReverseCompletes()
            throws Exception {
        RecordingAuditStore audit = new RecordingAuditStore();
        Fe01204TransferProtocol protocol = protocol(audit);
        MemorySocket raw = raw(
                new GuacamoleInstruction("body", "object-success", "55",
                        FILESYSTEM_INDEX_MIME, "/nested"),
                new GuacamoleInstruction("ack", "55", "same direction", "0"),
                new GuacamoleInstruction("blob", "55", "e30="),
                new GuacamoleInstruction("end", "55"));
        GuacamoleTunnel tunnel = connect(protocol, raw);
        try {
            GuacamoleReader reader = tunnel.getSocket().getReader();
            Assert.assertEquals("body", reader.readInstruction().getOpcode());
            try {
                reader.readInstruction();
                Assert.fail("same-direction successful metadata ACK must be rejected");
            }
            catch (GuacamoleException expected) {
                Assert.assertEquals("FILE_TRANSFER_STREAM_NOT_STARTED",
                        expected.getMessage());
            }

            // The invalid ACK must not release active metadata.  A legal
            // client-side ACK then allows the server metadata stream to finish.
            Assert.assertEquals(1, protocol.metadataStreamCount());

            tunnel.getSocket().getWriter().writeInstruction(new GuacamoleInstruction(
                    "ack", "55", "reverse direction", "0"));
            Assert.assertEquals("blob", reader.readInstruction().getOpcode());
            Assert.assertEquals("end", reader.readInstruction().getOpcode());
            Assert.assertEquals(0, protocol.metadataStreamCount());
            Assert.assertEquals(0, protocol.activeTransferCount());
            Assert.assertEquals(1, protocol.metadataTerminalCount());
            Assert.assertTrue(raw.isOpen());
            Assert.assertTrue(audit.events.isEmpty());
        }
        finally {
            tunnel.close();
        }
    }

    @Test
    public void activeMetadataSameDirectionFailureAckFailsClosedAndReverseCompletes()
            throws Exception {
        RecordingAuditStore audit = new RecordingAuditStore();
        Fe01204TransferProtocol protocol = protocol(audit);
        MemorySocket raw = raw(
                new GuacamoleInstruction("body", "object-failure", "56",
                        FILESYSTEM_INDEX_MIME, "/nested"),
                new GuacamoleInstruction("ack", "56", "same direction failed", "19"),
                new GuacamoleInstruction("blob", "56", "e30="),
                new GuacamoleInstruction("end", "56"));
        GuacamoleTunnel tunnel = connect(protocol, raw);
        try {
            GuacamoleReader reader = tunnel.getSocket().getReader();
            Assert.assertEquals("body", reader.readInstruction().getOpcode());
            try {
                reader.readInstruction();
                Assert.fail("same-direction failed metadata ACK must be rejected");
            }
            catch (GuacamoleException expected) {
                Assert.assertEquals("FILE_TRANSFER_STREAM_NOT_STARTED",
                        expected.getMessage());
            }

            // Even a failed same-direction ACK cannot delete the active
            // metadata reservation or turn the following bytes into a user
            // transfer.  The legal reverse ACK completes the same stream.
            Assert.assertEquals(1, protocol.metadataStreamCount());
            tunnel.getSocket().getWriter().writeInstruction(new GuacamoleInstruction(
                    "ack", "56", "reverse direction", "0"));
            Assert.assertEquals("blob", reader.readInstruction().getOpcode());
            Assert.assertEquals("end", reader.readInstruction().getOpcode());
            Assert.assertEquals(0, protocol.metadataStreamCount());
            Assert.assertEquals(1, protocol.metadataTerminalCount());
            Assert.assertTrue(audit.events.isEmpty());
            Assert.assertTrue(raw.isOpen());
        }
        finally {
            tunnel.close();
        }
    }

    @Test
    public void unregisteredClientMetadataBlobAndEndRemainTransparent() throws Exception {
        RecordingAuditStore audit = new RecordingAuditStore();
        Fe01204TransferProtocol protocol = protocol(audit);
        MemorySocket raw = raw();
        GuacamoleTunnel tunnel = connect(protocol, raw);
        try {
            tunnel.getSocket().getWriter().writeInstruction(new GuacamoleInstruction(
                    "blob", "54", "e30="));
            tunnel.getSocket().getWriter().writeInstruction(new GuacamoleInstruction(
                    "end", "54"));
            Assert.assertEquals(0, protocol.metadataStreamCount());
            Assert.assertEquals(0, protocol.activeTransferCount());
            Assert.assertTrue(raw.containsInstruction("blob", "54"));
            Assert.assertTrue(raw.containsInstruction("end", "54"));
            Assert.assertTrue(raw.isOpen());
            Assert.assertTrue(audit.events.isEmpty());
        }
        finally {
            tunnel.close();
        }
    }

    @Test
    public void nestedIndexStreamIsTransparentAndStreamCanBeReusedForDownload()
            throws Exception {
        RecordingAuditStore audit = new RecordingAuditStore();
        Fe01204TransferProtocol protocol = protocol(audit);
        MemorySocket raw = raw(
                new GuacamoleInstruction("body", "object-dir", "22", FILESYSTEM_INDEX_MIME,
                        "/nested/dir"),
                new GuacamoleInstruction("blob", "22", "not-base64"),
                new GuacamoleInstruction("end", "22"),
                new GuacamoleInstruction("body", "object-file", "22", "text/plain",
                        "/nested/dir/report.txt"),
                new GuacamoleInstruction("blob", "22", "aGk="),
                new GuacamoleInstruction("end", "22"));
        GuacamoleTunnel tunnel = connect(protocol, raw);
        try {
            GuacamoleReader reader = tunnel.getSocket().getReader();
            reader.readInstruction();
            reader.readInstruction();
            reader.readInstruction();
            Assert.assertEquals(0, protocol.activeTransferCount());
            Assert.assertTrue("metadata must not emit audit events", audit.events.isEmpty());

            reader.readInstruction();
            Assert.assertEquals(1, protocol.activeTransferCount());
            reader.readInstruction();
            reader.readInstruction();
            Assert.assertEquals(0, protocol.activeTransferCount());
            Assert.assertEquals(2, audit.events.size());
            Assert.assertEquals(Fe01204TransferEventBridge.EventKind.COMPLETE,
                    audit.events.get(1).getKind());
            Assert.assertEquals(2L, audit.events.get(1).getByteCount());
        }
        finally {
            tunnel.close();
        }
    }

    @Test
    public void metadataErrorAndCancelCleanStateWithoutTransferSideEffects() throws Exception {
        RecordingAuditStore errorAudit = new RecordingAuditStore();
        Fe01204TransferProtocol errorProtocol = protocol(errorAudit);
        MemorySocket errorRaw = raw(
                new GuacamoleInstruction("body", "object-error", "23", FILESYSTEM_INDEX_MIME,
                        "/nested"),
                new GuacamoleInstruction("error", "23", "metadata-failed", "19"),
                new GuacamoleInstruction("body", "object-file", "23", "text/plain",
                        "after-error.txt"),
                new GuacamoleInstruction("end", "23"));
        GuacamoleTunnel errorTunnel = connect(errorProtocol, errorRaw);
        try {
            GuacamoleReader reader = errorTunnel.getSocket().getReader();
            reader.readInstruction();
            reader.readInstruction();
            reader.readInstruction();
            Assert.assertEquals(1, errorProtocol.activeTransferCount());
            reader.readInstruction();
            Assert.assertEquals(0, errorProtocol.activeTransferCount());
            Assert.assertEquals(2, errorAudit.events.size());
        }
        finally {
            errorTunnel.close();
        }

        RecordingAuditStore cancelAudit = new RecordingAuditStore();
        Fe01204TransferProtocol cancelProtocol = protocol(cancelAudit);
        MemorySocket cancelRaw = raw(
                new GuacamoleInstruction("body", "object-cancel", "24", FILESYSTEM_INDEX_MIME,
                        "/nested"),
                new GuacamoleInstruction("blob", "24", "e30="),
                new GuacamoleInstruction("end", "24"));
        GuacamoleTunnel cancelTunnel = connect(cancelProtocol, cancelRaw);
        try {
            GuacamoleReader reader = cancelTunnel.getSocket().getReader();
            reader.readInstruction();
            int writesBeforeCancel = cancelRaw.writes.size();
            cancelProtocol.cancelAll("operator-kill");
            Assert.assertEquals(0, cancelProtocol.activeTransferCount());
            Assert.assertEquals(writesBeforeCancel, cancelRaw.writes.size());
            Assert.assertEquals("blob", reader.readInstruction().getOpcode());
            Assert.assertEquals("end", reader.readInstruction().getOpcode());
            Assert.assertTrue(cancelRaw.isOpen());
            Assert.assertTrue(cancelAudit.events.isEmpty());
        }
        finally {
            cancelTunnel.close();
        }
    }

    @Test
    public void failedMetadataStreamAbsorbsLateDataWithoutKillingTunnel() throws Exception {
        RecordingAuditStore audit = new RecordingAuditStore();
        final List<Fe01204TransferDiagnostics.Event> diagnostics =
                new ArrayList<Fe01204TransferDiagnostics.Event>();
        Fe01204TransferProtocol protocol = protocol(audit, diagnostics::add);
        MemorySocket raw = raw(
                new GuacamoleInstruction("body", "object-error", "25", FILESYSTEM_INDEX_MIME,
                        "/"),
                new GuacamoleInstruction("error", "25", "metadata-failed", "19"),
                // The browser/guacd pair observed in the field can arrive
                // after the metadata error has already released the stream.
                new GuacamoleInstruction("blob", "25", "not-base64"),
                new GuacamoleInstruction("end", "25"),
                new GuacamoleInstruction("sync", "after-metadata-error"));
        GuacamoleTunnel tunnel = connect(protocol, raw);
        try {
            GuacamoleReader reader = tunnel.getSocket().getReader();
            Assert.assertEquals("body", reader.readInstruction().getOpcode());
            Assert.assertEquals("error", reader.readInstruction().getOpcode());
            Assert.assertEquals("sync", reader.readInstruction().getOpcode());
            Assert.assertEquals(0, protocol.activeTransferCount());
            Assert.assertEquals(0, protocol.metadataStreamCount());
            Assert.assertEquals(1, protocol.metadataTerminalCount());
            Assert.assertEquals(2, diagnostics.size());
            for (Fe01204TransferDiagnostics.Event event : diagnostics) {
                Assert.assertEquals("FOREIGN_OR_LATE_STREAM_DROPPED", event.getErrorCode());
                Assert.assertTrue(event.isRecentTerminal());
            }
            Assert.assertTrue(audit.events.isEmpty());
            Assert.assertTrue(raw.isOpen());
            Assert.assertTrue(tunnel.isOpen());
        }
        finally {
            tunnel.close();
        }
    }

    @Test
    public void metadataAckPassesThroughAndFailureReleasesStreamForReuse() throws Exception {
        RecordingAuditStore audit = new RecordingAuditStore();
        Fe01204TransferProtocol protocol = protocol(audit);
        MemorySocket raw = raw(
                new GuacamoleInstruction("body", "object-root", "24",
                        FILESYSTEM_INDEX_MIME, "/nested"));
        GuacamoleTunnel tunnel = connect(protocol, raw);
        try {
            Assert.assertEquals("body", tunnel.getSocket().getReader()
                    .readInstruction().getOpcode());
            tunnel.getSocket().getWriter().writeInstruction(
                    new GuacamoleInstruction("ack", "24", "metadata rejected", "19"));

            raw.reads.add(new GuacamoleInstruction("blob", "24", "not-base64"));
            raw.reads.add(new GuacamoleInstruction("end", "24"));
            raw.reads.add(new GuacamoleInstruction("sync", "after-metadata-ack-error"));
            Assert.assertEquals("sync", tunnel.getSocket().getReader()
                    .readInstruction().getOpcode());
            Assert.assertEquals(1, protocol.metadataTerminalCount());

            raw.reads.add(new GuacamoleInstruction("body", "object-root", "24",
                    "application/octet-stream", "/nested/report.txt"));
            raw.reads.add(new GuacamoleInstruction("blob", "24", "YQ=="));
            raw.reads.add(new GuacamoleInstruction("end", "24"));
            Assert.assertEquals("body", tunnel.getSocket().getReader()
                    .readInstruction().getOpcode());
            Assert.assertEquals("blob", tunnel.getSocket().getReader()
                    .readInstruction().getOpcode());
            Assert.assertEquals("end", tunnel.getSocket().getReader()
                    .readInstruction().getOpcode());
            tunnel.getSocket().getWriter().writeInstruction(
                    new GuacamoleInstruction("ack", "24", "ok", "0"));

            Assert.assertEquals(0, protocol.activeTransferCount());
            Assert.assertTrue(raw.isOpen());
            Assert.assertEquals(2, audit.events.size());
            Assert.assertEquals(Fe01204TransferEventBridge.EventKind.START,
                    audit.events.get(0).getKind());
            Assert.assertEquals(Fe01204TransferEventBridge.EventKind.COMPLETE,
                    audit.events.get(1).getKind());
        }
        finally {
            tunnel.close();
        }
    }

    @Test
    public void serverFileAndBodyDownloadsUseOnlySafeLeafForAudit() throws Exception {
        RecordingAuditStore audit = new RecordingAuditStore();
        Fe01204TransferProtocol protocol = protocol(audit);
        MemorySocket raw = raw(
                new GuacamoleInstruction("file", "31", "application/pdf",
                        "/nested/dir..name/report.pdf"),
                new GuacamoleInstruction("blob", "31", "aGk="),
                new GuacamoleInstruction("end", "31"),
                new GuacamoleInstruction("body", "object-32", "32", "text/plain",
                        "nested/reports/readme.txt"),
                new GuacamoleInstruction("blob", "32", "aGk="),
                new GuacamoleInstruction("end", "32"));
        GuacamoleTunnel tunnel = connect(protocol, raw);
        try {
            GuacamoleReader reader = tunnel.getSocket().getReader();
            reader.readInstruction();
            Assert.assertEquals(1, audit.events.size());
            Fe01204TransferEventBridge.EventContext first =
                    audit.events.get(0).getContext();
            Assert.assertEquals("pdf", first.getExtension());
            Assert.assertEquals(digestOf("report.pdf"), first.getFileNameDigest());
            Assert.assertNotEquals(digestOf("/nested/reports/report.pdf"),
                    first.getFileNameDigest());
            reader.readInstruction();
            reader.readInstruction();
            Assert.assertEquals(2, audit.events.size());
            Assert.assertEquals(Fe01204TransferEventBridge.EventKind.COMPLETE,
                    audit.events.get(1).getKind());

            reader.readInstruction();
            Assert.assertEquals(3, audit.events.size());
            Fe01204TransferEventBridge.EventContext second =
                    audit.events.get(2).getContext();
            Assert.assertEquals("txt", second.getExtension());
            Assert.assertEquals(digestOf("readme.txt"), second.getFileNameDigest());
            reader.readInstruction();
            reader.readInstruction();
            Assert.assertEquals(4, audit.events.size());
            Assert.assertEquals(0, protocol.activeTransferCount());
        }
        finally {
            tunnel.close();
        }
    }

    @Test
    public void serverDownloadRejectsUnsafeObjectPathsBeforeAuditOrForwarding()
            throws Exception {
        for (String objectPath : new String[] {
                "/", "folder/", "folder//report.txt", "folder/./report.txt",
                "folder/../report.txt", "folder\\..\\report.txt",
                "folder/\0report.txt",
                "folder/.", "folder/.."
        }) {
            RecordingAuditStore audit = new RecordingAuditStore();
            MemorySocket raw = raw(new GuacamoleInstruction(
                    "body", "object-invalid", "33", "text/plain", objectPath));
            GuacamoleTunnel tunnel = connect(protocol(audit), raw);
            try {
                try {
                    tunnel.getSocket().getReader().readInstruction();
                    Assert.fail("unsafe server path should be rejected: " + objectPath);
                }
                catch (GuacamoleException expected) {
                    Assert.assertEquals("FILE_TRANSFER_FILENAME_INVALID",
                            expected.getMessage());
                }
                Assert.assertTrue(raw.isOpen());
                Assert.assertTrue(audit.events.isEmpty());
            }
            finally {
                tunnel.close();
            }
        }
    }

    @Test
    public void metadataBrowsingBypassesFilePolicyButRealDownloadUsesPerStreamAbort()
            throws Exception {
        Fe01204TransferProtocol.setGlobalTransfersEnabled(false);
        RecordingAuditStore audit = new RecordingAuditStore();
        Fe01204TransferProtocol protocol = new Fe01204TransferProtocol(
                new Fe01204DrivePolicy(false, false, "RemoteOps", DRIVE_PATH, true),
                new Fe01204TransferEventBridge(audit), "lease-redacted", "operator-redacted");
        MemorySocket raw = raw(
                new GuacamoleInstruction("body", "object-root", "34", FILESYSTEM_INDEX_MIME,
                        "/"),
                new GuacamoleInstruction("blob", "34", "not-base64"),
                new GuacamoleInstruction("end", "34"),
                new GuacamoleInstruction("body", "object-file", "35", "text/plain",
                        "report.txt"));
        GuacamoleTunnel tunnel = connect(protocol, raw);
        try {
            GuacamoleReader reader = tunnel.getSocket().getReader();
            reader.readInstruction();
            reader.readInstruction();
            reader.readInstruction();
            Assert.assertEquals(0, protocol.activeTransferCount());
            Assert.assertTrue(audit.events.isEmpty());
            GuacamoleInstruction abort = reader.readInstruction();
            Assert.assertEquals("end", abort.getOpcode());
            Assert.assertEquals(Collections.singletonList("35"), abort.getArgs());
            Assert.assertTrue(raw.containsInstruction("ack", "35"));
            Assert.assertEquals(0, protocol.activeTransferCount());
            Assert.assertTrue(audit.events.isEmpty());
            Assert.assertTrue(raw.isOpen());
        }
        finally {
            tunnel.close();
            Fe01204TransferProtocol.setGlobalTransfersEnabled(true);
        }
    }

    @Test
    public void metadataStreamDoesNotConsumeDownloadDirectionSlot() throws Exception {
        RecordingAuditStore audit = new RecordingAuditStore();
        Fe01204TransferProtocol protocol = protocol(audit);
        MemorySocket raw = raw(
                new GuacamoleInstruction("body", "object-root", "36", FILESYSTEM_INDEX_MIME,
                        "/"),
                new GuacamoleInstruction("body", "object-file", "37", "text/plain",
                        "report.txt"),
                new GuacamoleInstruction("blob", "36", "not-base64"),
                new GuacamoleInstruction("end", "36"),
                new GuacamoleInstruction("blob", "37", "aGk="),
                new GuacamoleInstruction("end", "37"));
        GuacamoleTunnel tunnel = connect(protocol, raw);
        try {
            GuacamoleReader reader = tunnel.getSocket().getReader();
            reader.readInstruction();
            Assert.assertEquals(0, protocol.activeTransferCount());
            reader.readInstruction();
            Assert.assertEquals(1, protocol.activeTransferCount());
            reader.readInstruction();
            reader.readInstruction();
            Assert.assertEquals(1, protocol.activeTransferCount());
            reader.readInstruction();
            reader.readInstruction();
            Assert.assertEquals(0, protocol.activeTransferCount());
            Assert.assertEquals(2, audit.events.size());
        }
        finally {
            tunnel.close();
        }
    }

    @Test
    public void metadataStateIsScopedToSocketAndDuplicateStreamFailsClosed() throws Exception {
        RecordingAuditStore audit = new RecordingAuditStore();
        Fe01204TransferProtocol protocol = protocol(audit);
        MemorySocket firstRaw = raw(
                new GuacamoleInstruction("body", "object-first", "38", FILESYSTEM_INDEX_MIME,
                        "/first"),
                new GuacamoleInstruction("body", "object-duplicate", "38",
                        FILESYSTEM_INDEX_MIME, "/duplicate"),
                new GuacamoleInstruction("blob", "38", "not-base64"),
                new GuacamoleInstruction("end", "38"));
        MemorySocket secondRaw = raw(
                new GuacamoleInstruction("body", "object-second", "38", FILESYSTEM_INDEX_MIME,
                        "/second"),
                new GuacamoleInstruction("blob", "38", "also-not-base64"),
                new GuacamoleInstruction("end", "38"));
        GuacamoleTunnel first = connect(protocol, firstRaw);
        GuacamoleTunnel second = connect(protocol, secondRaw);
        try {
            GuacamoleReader firstReader = first.getSocket().getReader();
            GuacamoleReader secondReader = second.getSocket().getReader();
            firstReader.readInstruction();
            secondReader.readInstruction();
            try {
                firstReader.readInstruction();
                Assert.fail("duplicate metadata stream must be rejected");
            }
            catch (GuacamoleException expected) {
                Assert.assertEquals("FILE_TRANSFER_STREAM_BUSY", expected.getMessage());
            }
            firstReader.readInstruction();
            firstReader.readInstruction();
            secondReader.readInstruction();
            secondReader.readInstruction();
            Assert.assertEquals(0, protocol.activeTransferCount());
            Assert.assertTrue(audit.events.isEmpty());
        }
        finally {
            first.close();
            second.close();
        }
    }

    @Test
    public void metadataAndRealTransfersOnlyConflictOnTheSameSocketStream()
            throws Exception {
        RecordingAuditStore audit = new RecordingAuditStore();
        Fe01204TransferProtocol protocol = protocol(audit);
        MemorySocket metadataRaw = raw(
                new GuacamoleInstruction("body", "object-meta", "41",
                        FILESYSTEM_INDEX_MIME, "/nested"),
                new GuacamoleInstruction("blob", "41", "e30="),
                new GuacamoleInstruction("end", "41"));
        MemorySocket siblingRaw = raw();
        GuacamoleTunnel metadataTunnel = connect(protocol, metadataRaw);
        GuacamoleTunnel siblingTunnel = connect(protocol, siblingRaw);
        try {
            GuacamoleReader metadataReader = metadataTunnel.getSocket().getReader();
            metadataReader.readInstruction();
            siblingTunnel.getSocket().getWriter().writeInstruction(new GuacamoleInstruction(
                    "file", "41", "text/plain", "sibling.txt"));
            Assert.assertEquals(1, protocol.activeTransferCount());

            metadataTunnel.getSocket().getWriter().writeInstruction(new GuacamoleInstruction(
                    "file", "41", "text/plain", "same-socket.txt"));
            GuacamoleInstruction abort = metadataReader.readInstruction();
            Assert.assertEquals("ack", abort.getOpcode());
            Assert.assertEquals(Arrays.asList("41", "FILE_TRANSFER_STREAM_BUSY", "1"),
                    abort.getArgs());
            Assert.assertEquals(1, protocol.activeTransferCount());
            Assert.assertEquals("blob", metadataReader.readInstruction().getOpcode());
            Assert.assertEquals("end", metadataReader.readInstruction().getOpcode());
            Assert.assertEquals(1, audit.events.size());
        }
        finally {
            protocol.cancelAll("operator-kill");
            metadataTunnel.close();
            siblingTunnel.close();
        }
    }

    @Test
    public void twoArgumentServerErrorOnlyFailsItsSocketAndPreservesSiblingTransfer()
            throws Exception {
        RecordingAuditStore audit = new RecordingAuditStore();
        Fe01204TransferProtocol protocol = protocol(audit);
        MemorySocket metadataRaw = raw(
                new GuacamoleInstruction("body", "object-meta", "42",
                        FILESYSTEM_INDEX_MIME, "/nested"),
                new GuacamoleInstruction("error", "socket failed", "19"));
        MemorySocket siblingRaw = raw(
                new GuacamoleInstruction("body", "object-file", "43", "text/plain",
                        "sibling.txt"),
                new GuacamoleInstruction("blob", "43", "aGk="),
                new GuacamoleInstruction("end", "43"));
        GuacamoleTunnel metadataTunnel = connect(protocol, metadataRaw);
        GuacamoleTunnel siblingTunnel = connect(protocol, siblingRaw);
        try {
            GuacamoleReader metadataReader = metadataTunnel.getSocket().getReader();
            GuacamoleReader siblingReader = siblingTunnel.getSocket().getReader();
            metadataReader.readInstruction();
            siblingReader.readInstruction();
            Assert.assertEquals(1, protocol.activeTransferCount());
            metadataReader.readInstruction();
            Assert.assertEquals(1, protocol.activeTransferCount());
            siblingReader.readInstruction();
            siblingReader.readInstruction();
            Assert.assertEquals(0, protocol.activeTransferCount());
            Assert.assertEquals(2, audit.events.size());
            Assert.assertEquals(Fe01204TransferEventBridge.EventKind.COMPLETE,
                    audit.events.get(1).getKind());
        }
        finally {
            metadataTunnel.close();
            siblingTunnel.close();
        }
    }

    @Test
    public void realTransferCannotReuseActiveMetadataStreamOnSameSocket() throws Exception {
        RecordingAuditStore audit = new RecordingAuditStore();
        Fe01204TransferProtocol protocol = protocol(audit);
        MemorySocket raw = raw(
                new GuacamoleInstruction("body", "object-index", "39",
                        FILESYSTEM_INDEX_MIME, "/nested"),
                new GuacamoleInstruction("body", "object-file", "39", "text/plain",
                        "/nested/report.txt"),
                new GuacamoleInstruction("blob", "39", "e30="),
                new GuacamoleInstruction("end", "39"));
        GuacamoleTunnel tunnel = connect(protocol, raw);
        try {
            GuacamoleReader reader = tunnel.getSocket().getReader();
            Assert.assertEquals("body", reader.readInstruction().getOpcode());
            Assert.assertEquals("end", reader.readInstruction().getOpcode());
            Assert.assertTrue(raw.containsInstruction("ack", "39"));
            Assert.assertEquals("blob", reader.readInstruction().getOpcode());
            Assert.assertEquals("end", reader.readInstruction().getOpcode());
            Assert.assertEquals(0, protocol.activeTransferCount());
            Assert.assertTrue(audit.events.isEmpty());
            Assert.assertTrue(raw.isOpen());
        }
        finally {
            tunnel.close();
        }
    }

    @Test
    public void socketErrorDoesNotClearAnotherSocketsMetadata() throws Exception {
        RecordingAuditStore audit = new RecordingAuditStore();
        Fe01204TransferProtocol protocol = protocol(audit);
        MemorySocket firstRaw = raw(
                new GuacamoleInstruction("body", "object-first", "40",
                        FILESYSTEM_INDEX_MIME, "/first"),
                new GuacamoleInstruction("error", "socket failed", "19"));
        MemorySocket secondRaw = raw(
                new GuacamoleInstruction("body", "object-second", "40",
                        FILESYSTEM_INDEX_MIME, "/second"),
                new GuacamoleInstruction("blob", "40", "e30="),
                new GuacamoleInstruction("end", "40"));
        GuacamoleTunnel first = connect(protocol, firstRaw);
        GuacamoleTunnel second = connect(protocol, secondRaw);
        try {
            Assert.assertEquals("body", first.getSocket().getReader()
                    .readInstruction().getOpcode());
            Assert.assertEquals("body", second.getSocket().getReader()
                    .readInstruction().getOpcode());
            Assert.assertEquals("error", first.getSocket().getReader()
                    .readInstruction().getOpcode());
            Assert.assertEquals("blob", second.getSocket().getReader()
                    .readInstruction().getOpcode());
            Assert.assertEquals("end", second.getSocket().getReader()
                    .readInstruction().getOpcode());
            Assert.assertTrue(audit.events.isEmpty());
        }
        finally {
            first.close();
            second.close();
        }
    }

    @Test
    public void closingSocketMidMetadataReleasesInternalState() throws Exception {
        RecordingAuditStore audit = new RecordingAuditStore();
        Fe01204TransferProtocol protocol = protocol(audit);
        MemorySocket raw = raw(new GuacamoleInstruction("body", "object-close", "41",
                FILESYSTEM_INDEX_MIME, "/nested"));
        GuacamoleTunnel tunnel = connect(protocol, raw);
        Assert.assertEquals("body", tunnel.getSocket().getReader()
                .readInstruction().getOpcode());
        Assert.assertEquals(1, protocol.metadataStreamCount());

        tunnel.close();

        Assert.assertEquals(0, protocol.metadataStreamCount());
        Assert.assertEquals(0, protocol.activeTransferCount());
        Assert.assertTrue(audit.events.isEmpty());
    }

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
                new GuacamoleInstruction("end", "8"),
                new GuacamoleInstruction("sync", "after-failure"));
        GuacamoleTunnel tunnel = connect(protocol, raw);
        GuacamoleReader reader = tunnel.getSocket().getReader();
        reader.readInstruction();
        reader.readInstruction();
        reader.readInstruction();
        // The terminal end is a late registered frame and must be dropped;
        // the sentinel proves the tunnel remains usable afterwards.
        Assert.assertEquals("sync", reader.readInstruction().getOpcode());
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
                new GuacamoleInstruction("end", "18"),
                new GuacamoleInstruction("sync", "after-failure"));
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
        // The server's terminal end is a late frame after the browser's
        // failure ACK and is dropped without closing the RDP tunnel.
        Assert.assertEquals("sync", reader.readInstruction().getOpcode());
        Assert.assertTrue(tunnel.isOpen());
        tunnel.close();
    }

    @Test
    public void companionStatusRequiresExplicitInverseKillSwitchContract() throws Exception {
        Map<String, String> enabled = new HashMap<String, String>();
        enabled.put("killSwitchEnabled", "false");
        enabled.put("transferEnabled", "true");
        Assert.assertTrue(Fe01204CompanionMonitor.transferEnabledFromStatus(enabled));

        Map<String, String> disabled = new HashMap<String, String>();
        disabled.put("killSwitchEnabled", "true");
        disabled.put("transferEnabled", "false");
        Assert.assertFalse(Fe01204CompanionMonitor.transferEnabledFromStatus(disabled));

        Map<String, String> old = new HashMap<String, String>();
        old.put("enabled", "true");
        try {
            Fe01204CompanionMonitor.transferEnabledFromStatus(old);
            Assert.fail("ambiguous status field must be rejected");
        }
        catch (IOException expected) {
            Assert.assertEquals("POC status response is invalid", expected.getMessage());
        }

        Map<String, String> inconsistent = new HashMap<String, String>();
        inconsistent.put("killSwitchEnabled", "true");
        inconsistent.put("transferEnabled", "true");
        try {
            Fe01204CompanionMonitor.transferEnabledFromStatus(inconsistent);
            Assert.fail("inconsistent status must be rejected");
        }
        catch (IOException expected) {
            Assert.assertEquals("POC status response is inconsistent", expected.getMessage());
        }
    }

    @Test
    public void auditStartFaultIsOneShotByAsciiGenerationAndKeepsRdpAlive() throws Exception {
        Fe01204TransferProtocol.setGlobalTransfersEnabled(true);
        Path directory = Files.createTempDirectory("fe01204-audit-fault");
        Path marker = directory.resolve("generation");
        Files.write(marker, "generation-a".getBytes(StandardCharsets.US_ASCII));
        Fe01204AuditStartFaultInjector injector =
                new Fe01204AuditStartFaultInjector(marker);
        Path auditPath = directory.resolve("audit.jsonl");
        Fe01204AuditStore audit = new Fe01204AuditStore(auditPath, injector);
        Fe01204TransferProtocol protocol = new Fe01204TransferProtocol(
                new Fe01204DrivePolicy(true, true, "RemoteOps", DRIVE_PATH, true),
                new Fe01204TransferEventBridge(audit), "lease-redacted", "operator-redacted",
                System::nanoTime,
                Fe01204TransferInterpreter.DEFAULT_METADATA_TERMINAL_CAPACITY,
                Fe01204TransferInterpreter.DEFAULT_METADATA_TERMINAL_TTL_NANOS,
                Fe01204TransferDiagnostics.loggingSink());
        MemorySocket raw = raw();
        GuacamoleTunnel tunnel = connect(protocol, raw);
        try {
            tunnel.getSocket().getWriter().writeInstruction(new GuacamoleInstruction(
                    "file", "81", "text/plain", "injected.txt"));
            Assert.assertFalse(raw.containsInstruction("file", "81"));
            Assert.assertTrue(raw.containsInstruction("end", "81"));
            GuacamoleInstruction abort = tunnel.getSocket().getReader().readInstruction();
            Assert.assertEquals("ack", abort.getOpcode());
            Assert.assertEquals(Arrays.asList("81", "AUDIT_START_FAILURE_INJECTED", "1"),
                    abort.getArgs());
            Assert.assertEquals(0, protocol.activeTransferCount());
            Assert.assertEquals(0L, Files.size(auditPath));
            Assert.assertTrue(raw.isOpen());
            Assert.assertTrue(tunnel.isOpen());

            // The same marker is not an arm a second time.  The next start
            // reaches guacd and proves normal admission recovered.
            tunnel.getSocket().getWriter().writeInstruction(new GuacamoleInstruction(
                    "file", "82", "text/plain", "recovered.txt"));
            Assert.assertTrue(raw.containsInstruction("file", "82"));
            Assert.assertTrue(new String(Files.readAllBytes(auditPath), StandardCharsets.UTF_8)
                    .contains("\"event\":\"START\""));
            Assert.assertTrue(raw.isOpen());
            Assert.assertTrue(tunnel.isOpen());
        }
        finally {
            tunnel.close();
            audit.close();
            deleteTree(directory);
        }
    }

    @Test
    public void auditStartFaultIsRaisedAtPersistBoundaryAndThenConsumed() throws Exception {
        Path directory = Files.createTempDirectory("fe01204-audit-fault-boundary");
        Path marker = directory.resolve("generation");
        Path auditPath = directory.resolve("audit.jsonl");
        Files.write(marker, "generation-boundary".getBytes(StandardCharsets.US_ASCII));
        Fe01204AuditStore audit = new Fe01204AuditStore(auditPath,
                new Fe01204AuditStartFaultInjector(marker));
        Fe01204TransferEventBridge bridge = new Fe01204TransferEventBridge(audit);
        try {
            try {
                bridge.start(context());
                Assert.fail("armed generation must fail at START persistence");
            }
            catch (Fe01204AuditStartFailure expected) {
                Assert.assertEquals("AUDIT_START_FAILURE_INJECTED", expected.getMessage());
                Assert.assertTrue(expected.getGenerationDigest().matches("[0-9a-f]{16}"));
            }
            Assert.assertEquals(0L, Files.size(auditPath));
            bridge.start(context());
            Assert.assertTrue(new String(Files.readAllBytes(auditPath), StandardCharsets.UTF_8)
                    .contains("\"event\":\"START\""));
        }
        finally {
            audit.close();
            deleteTree(directory);
        }
    }

    @Test
    public void auditStartFaultGenerationDoesNotRearmAfterLongProcessOrLeaseActivity()
            throws Exception {
        Fe01204TransferProtocol.setGlobalTransfersEnabled(true);
        Path directory = Files.createTempDirectory("fe01204-audit-fault-long-lived");
        Path marker = directory.resolve("generation");
        Files.write(marker, "generation-a".getBytes(StandardCharsets.US_ASCII));
        Fe01204AuditStartFaultInjector injector =
                new Fe01204AuditStartFaultInjector(marker);
        Path firstAuditPath = directory.resolve("first-audit.jsonl");
        Fe01204AuditStore firstAudit = new Fe01204AuditStore(firstAuditPath, injector);
        Fe01204TransferProtocol firstProtocol = new Fe01204TransferProtocol(
                new Fe01204DrivePolicy(true, true, "RemoteOps", DRIVE_PATH, true),
                new Fe01204TransferEventBridge(firstAudit), "lease-first", "operator-redacted",
                System::nanoTime,
                Fe01204TransferInterpreter.DEFAULT_METADATA_TERMINAL_CAPACITY,
                Fe01204TransferInterpreter.DEFAULT_METADATA_TERMINAL_TTL_NANOS,
                Fe01204TransferDiagnostics.loggingSink());
        MemorySocket firstRaw = raw();
        GuacamoleTunnel firstTunnel = connect(firstProtocol, firstRaw);
        GuacamoleTunnel secondTunnel = null;
        Fe01204AuditStore secondAudit = null;
        try {
            firstTunnel.getSocket().getWriter().writeInstruction(new GuacamoleInstruction(
                    "file", "100", "text/plain", "initial.txt"));
            Assert.assertFalse(firstRaw.containsInstruction("file", "100"));

            // More than the old bounded remember-set capacity must not make the
            // original generation arm again in this JVM.
            for (int index = 0; index < 64; index++) {
                String generation = "generation-" + index;
                Files.write(marker, generation.getBytes(StandardCharsets.US_ASCII));
                String stream = Integer.toString(101 + index);
                firstTunnel.getSocket().getWriter().writeInstruction(new GuacamoleInstruction(
                        "file", stream, "text/plain", "intermediate-" + stream + ".txt"));
                Assert.assertFalse(firstRaw.containsInstruction("file", stream));
            }

            Files.write(marker, "generation-a".getBytes(StandardCharsets.US_ASCII));
            firstTunnel.getSocket().getWriter().writeInstruction(new GuacamoleInstruction(
                    "file", "200", "text/plain", "same-generation.txt"));
            Assert.assertTrue(firstRaw.containsInstruction("file", "200"));
            Assert.assertTrue(new String(Files.readAllBytes(firstAuditPath),
                    StandardCharsets.UTF_8).contains("\"event\":\"START\""));

            // Reusing the same injector across a distinct lease/activity must
            // retain the process-lifetime one-shot decision.
            Path secondAuditPath = directory.resolve("second-audit.jsonl");
            secondAudit = new Fe01204AuditStore(secondAuditPath, injector);
            Fe01204TransferProtocol secondProtocol = new Fe01204TransferProtocol(
                    new Fe01204DrivePolicy(true, true, "RemoteOps", DRIVE_PATH, true),
                    new Fe01204TransferEventBridge(secondAudit), "lease-second",
                    "operator-redacted", System::nanoTime,
                    Fe01204TransferInterpreter.DEFAULT_METADATA_TERMINAL_CAPACITY,
                    Fe01204TransferInterpreter.DEFAULT_METADATA_TERMINAL_TTL_NANOS,
                    Fe01204TransferDiagnostics.loggingSink());
            MemorySocket secondRaw = raw();
            secondTunnel = connect(secondProtocol, secondRaw);
            secondTunnel.getSocket().getWriter().writeInstruction(new GuacamoleInstruction(
                    "file", "300", "text/plain", "cross-lease.txt"));
            Assert.assertTrue(secondRaw.containsInstruction("file", "300"));
            Assert.assertTrue(new String(Files.readAllBytes(secondAuditPath),
                    StandardCharsets.UTF_8).contains("\"event\":\"START\""));
        }
        finally {
            if (secondTunnel != null)
                secondTunnel.close();
            if (secondAudit != null)
                secondAudit.close();
            firstTunnel.close();
            firstAudit.close();
            deleteTree(directory);
        }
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

        assertLateUploadAfterCancel(uploadTunnel, uploadRaw, "3");
        assertLateDownloadAfterCancel(downloadTunnel, downloadRaw, "9");
        uploadTunnel.close();
        Assert.assertEquals(1, Fe01204TransferProtocol.liveSocketCount());
        downloadTunnel.close();
        Assert.assertEquals(0, Fe01204TransferProtocol.liveSocketCount());
    }

    @Test
    public void globalCancelAndAdmissionAreSerialized() throws Exception {
        Fe01204TransferProtocol.setGlobalTransfersEnabled(true);
        RecordingAuditStore audit = new RecordingAuditStore();
        Fe01204TransferProtocol protocol = protocol(audit);
        MemorySocket raw = raw();
        GuacamoleTunnel tunnel = connect(protocol, raw);
        CountDownLatch writerStarted = new CountDownLatch(1);
        CountDownLatch cancelStarted = new CountDownLatch(1);
        CountDownLatch writerDone = new CountDownLatch(1);
        CountDownLatch cancelDone = new CountDownLatch(1);
        AtomicReference<Throwable> failure = new AtomicReference<Throwable>();
        Thread writer = new Thread(() -> {
            writerStarted.countDown();
            try {
                tunnel.getSocket().getWriter().writeInstruction(new GuacamoleInstruction(
                        "file", "84", "text/plain", "race.txt"));
            }
            catch (Throwable exception) {
                failure.compareAndSet(null, exception);
            }
            finally {
                writerDone.countDown();
            }
        });
        Thread canceller = new Thread(() -> {
            cancelStarted.countDown();
            try {
                Fe01204TransferProtocol.cancelAllActive("race-cancel");
            }
            catch (Throwable exception) {
                failure.compareAndSet(null, exception);
            }
            finally {
                cancelDone.countDown();
            }
        });
        try {
            // Hold the shared admission lock while both operations are
            // launched. Whichever thread acquires it first is the linearized
            // winner; the other must observe the resulting terminal state and
            // no transfer may remain after both complete.
            synchronized (Fe01204TransferRegistry.admissionLock()) {
                writer.start();
                canceller.start();
                Assert.assertTrue(writerStarted.await(2L, TimeUnit.SECONDS));
                Assert.assertTrue(cancelStarted.await(2L, TimeUnit.SECONDS));
            }
            Assert.assertTrue(writerDone.await(2L, TimeUnit.SECONDS));
            Assert.assertTrue(cancelDone.await(2L, TimeUnit.SECONDS));
            Assert.assertNull(failure.get());
            Assert.assertEquals(0, protocol.activeTransferCount());
            Assert.assertFalse(Fe01204TransferRegistry.transfersEnabled());
            Assert.assertTrue(raw.isOpen());
            Assert.assertTrue(tunnel.isOpen());
        }
        finally {
            if (writer.isAlive())
                writer.interrupt();
            if (canceller.isAlive())
                canceller.interrupt();
            tunnel.close();
        }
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
    public void httpsCompanionStatusCancelsAndReopensOnlyNewStreams() throws Exception {
        Fe01204TransferProtocol.setGlobalTransfersEnabled(true);
        Path root = Files.createTempDirectory("fe01204-https-monitor");
        Path transferRoot = Files.createDirectories(root.resolve("transfer"));
        Path catalog = root.resolve("catalog.properties");
        Files.write(catalog, "connection.c.protocol=rdp\nconnection.c.parameter.hostname=x\n"
                .getBytes(StandardCharsets.UTF_8));
        Path auditPath = root.resolve("audit.jsonl");
        KeyPairGenerator keyPairGenerator = KeyPairGenerator.getInstance("RSA");
        keyPairGenerator.initialize(2048, new SecureRandom());
        KeyPair keyPair = keyPairGenerator.generateKeyPair();
        X509Certificate certificate = selfSigned(keyPair);
        Path ca = root.resolve("poc-ca.der");
        Files.write(ca, certificate.getEncoded());
        KeyStore keyStore = createKeyStore(keyPair, certificate);
        KeyManagerFactory keyManagers = KeyManagerFactory.getInstance(
                KeyManagerFactory.getDefaultAlgorithm());
        keyManagers.init(keyStore, "changeit".toCharArray());
        SSLContext serverContext = SSLContext.getInstance("TLS");
        serverContext.init(keyManagers.getKeyManagers(), null, null);
        final AtomicBoolean killSwitch = new AtomicBoolean(false);
        final AtomicReference<String> statusAuthorization = new AtomicReference<String>();
        final AtomicReference<String> activityAuthorization = new AtomicReference<String>();
        HttpsServer server = HttpsServer.create(new InetSocketAddress("127.0.0.1", 0), 0);
        server.setHttpsConfigurator(new HttpsConfigurator(serverContext) {
            @Override
            public void configure(HttpsParameters parameters) {
                parameters.setSSLParameters(getSSLContext().getDefaultSSLParameters());
            }
        });
        server.createContext("/v1/status", exchange -> {
            statusAuthorization.set(exchange.getRequestHeaders().getFirst("Authorization"));
            String response = killSwitch.get()
                    ? "{\"killSwitchEnabled\":true,\"transferEnabled\":false}"
                    : "{\"killSwitchEnabled\":false,\"transferEnabled\":true}";
            sendJson(exchange, response);
        });
        server.createContext("/v1/activity", exchange -> {
            activityAuthorization.set(exchange.getRequestHeaders().getFirst("Authorization"));
            drain(exchange.getRequestBody());
            sendJson(exchange, "{\"accepted\":true}");
        });
        server.start();

        Fe01204CompanionMonitor monitor = null;
        Fe01204AuditStore audit = null;
        GuacamoleTunnel tunnel = null;
        try {
            setProperty("remoteops.fe01204.poc.runtime.root", root.toString());
            setProperty("remoteops.fe01204.poc.catalog.path", catalog.toString());
            setProperty("remoteops.fe01204.poc.audit.path", auditPath.toString());
            setProperty("remoteops.fe01204.poc.transfer.root", transferRoot.toString());
            setProperty("remoteops.fe01204.poc.redeem.endpoint",
                    "https://localhost:" + server.getAddress().getPort()
                            + "/v1/extension/redeem");
            setProperty("remoteops.fe01204.poc.status.endpoint",
                    "https://localhost:" + server.getAddress().getPort() + "/v1/status");
            setProperty("remoteops.fe01204.poc.redeem.secret", "poc-secret");
            setProperty("remoteops.fe01204.poc.activity.secret", "poc-activity-secret");
            setProperty("remoteops.fe01204.poc.redeem.ca", ca.toString());
            setProperty("remoteops.fe01204.poc.status.poll.millis", "30000");
            Fe01204RuntimeSettings settings = Fe01204RuntimeSettings.fromEnvironment();
            monitor = Fe01204CompanionMonitor.start(settings);
            // The first healthy HTTPS status proof opens admission for new
            // streams; the delayed scheduled poll cannot race this test.
            monitor.pollOnce();

            audit = new Fe01204AuditStore(root.resolve("transfer-events.jsonl"));
            Fe01204TransferProtocol protocol = new Fe01204TransferProtocol(
                    new Fe01204DrivePolicy(true, true, "RemoteOps", DRIVE_PATH, true),
                    new Fe01204TransferEventBridge(audit), "lease-redacted", "operator-redacted");
            MemorySocket raw = raw();
            tunnel = connect(protocol, raw);
            GuacamoleWriter writer = tunnel.getSocket().getWriter();
            writer.writeInstruction(new GuacamoleInstruction(
                    "file", "301", "text/plain", "before-kill.txt"));
            Assert.assertTrue(raw.containsInstruction("file", "301"));

            killSwitch.set(true);
            monitor.pollOnce();
            GuacamoleInstruction cancel = tunnel.getSocket().getReader().readInstruction();
            Assert.assertEquals("ack", cancel.getOpcode());
            Assert.assertEquals(Arrays.asList("301", "COMPANION_KILL_SWITCH", "1"),
                    cancel.getArgs());
            Assert.assertEquals(0, protocol.activeTransferCount());

            writer.writeInstruction(new GuacamoleInstruction(
                    "file", "302", "text/plain", "blocked.txt"));
            GuacamoleInstruction blocked = tunnel.getSocket().getReader().readInstruction();
            Assert.assertEquals("ack", blocked.getOpcode());
            Assert.assertEquals(Arrays.asList("302", "FILE_TRANSFER_GLOBAL_DISABLED", "1"),
                    blocked.getArgs());
            Assert.assertFalse(raw.containsInstruction("file", "302"));

            killSwitch.set(false);
            monitor.pollOnce();
            writer.writeInstruction(new GuacamoleInstruction(
                    "file", "303", "text/plain", "after-recovery.txt"));
            Assert.assertTrue(raw.containsInstruction("file", "303"));
            Assert.assertTrue(raw.isOpen());
            Assert.assertTrue(tunnel.isOpen());
            Assert.assertEquals("Bearer poc-secret", statusAuthorization.get());
            Assert.assertEquals("Bearer poc-activity-secret", activityAuthorization.get());
        }
        finally {
            if (tunnel != null && tunnel.isOpen())
                tunnel.close();
            if (audit != null)
                audit.close();
            if (monitor != null)
                monitor.close();
            server.stop(0);
            clearProperty("remoteops.fe01204.poc.runtime.root");
            clearProperty("remoteops.fe01204.poc.catalog.path");
            clearProperty("remoteops.fe01204.poc.audit.path");
            clearProperty("remoteops.fe01204.poc.transfer.root");
            clearProperty("remoteops.fe01204.poc.redeem.endpoint");
            clearProperty("remoteops.fe01204.poc.status.endpoint");
            clearProperty("remoteops.fe01204.poc.redeem.secret");
            clearProperty("remoteops.fe01204.poc.activity.secret");
            clearProperty("remoteops.fe01204.poc.redeem.ca");
            clearProperty("remoteops.fe01204.poc.status.poll.millis");
            deleteTree(root);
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
    public void putAcceptsRootAndNestedObjectPathsButAuditsOnlyLeaf() throws Exception {
        for (String objectPath : new String[] {
                "//up.txt", "/big.bin", "/nested/path/report.txt", "nested/report.txt"
        }) {
            RecordingAuditStore audit = new RecordingAuditStore();
            MemorySocket raw = raw();
            GuacamoleTunnel tunnel = connect(protocol(audit), raw);
            try {
                tunnel.getSocket().getWriter().writeInstruction(new GuacamoleInstruction(
                        "put", "object-61", "61", "text/plain", objectPath));
                Assert.assertTrue("valid put path must reach guacd: " + objectPath,
                        raw.containsInstruction("put", "61"));
                Assert.assertEquals(1, audit.events.size());
                Assert.assertEquals(digestOf(objectPath.substring(objectPath.lastIndexOf('/') + 1)),
                        audit.events.get(0).getContext().getFileNameDigest());
                Assert.assertFalse("raw path must not enter audit event",
                        audit.events.get(0).getContext().getFileNameDigest()
                                .contains(objectPath));
                Assert.assertTrue(raw.isOpen());
                Assert.assertTrue(tunnel.isOpen());
            }
            finally {
                tunnel.close();
            }
        }
    }

    @Test
    public void putRejectsUnsafeSegmentsBeforeForwardingOrAuditing() throws Exception {
        String longSegment = new String(new char[256]).replace('\0', 'x');
        String longPath = "/" + new String(new char[4090]).replace('\0', 'x') + ".txt";
        for (String objectPath : new String[] {
                "/nested//report.txt", "/nested/./report.txt", "/nested/../report.txt",
                "/nested\\report.txt", "/nested/\0report.txt", "/nested:dir/report.txt",
                "/nested/*/report.txt", "/nested/report.txt ", "/nested/report.txt.",
                "/CON/report.txt", "/nested/CON.txt", "/nested/" + longSegment + ".txt",
                longPath
        }) {
            RecordingAuditStore audit = new RecordingAuditStore();
            MemorySocket raw = raw();
            GuacamoleTunnel tunnel = connect(protocol(audit), raw);
            try {
                tunnel.getSocket().getWriter().writeInstruction(new GuacamoleInstruction(
                        "put", "object-62", "62", "text/plain", objectPath));
                Assert.fail("unsafe put path should be rejected: " + objectPath);
            }
            catch (GuacamoleException expected) {
                Assert.assertEquals("FILE_TRANSFER_FILENAME_INVALID", expected.getMessage());
            }
            Assert.assertFalse(raw.containsInstruction("put", "62"));
            Assert.assertTrue(audit.events.isEmpty());
            Assert.assertTrue(raw.isOpen());
            Assert.assertTrue(tunnel.isOpen());
            tunnel.close();
        }
    }

    @Test
    public void busyTransferIsRejectedPerStreamWithoutKillingTunnel() throws Exception {
        RecordingAuditStore audit = new RecordingAuditStore();
        Fe01204TransferProtocol protocol = protocol(audit);
        MemorySocket raw = raw();
        GuacamoleTunnel tunnel = connect(protocol, raw);
        try {
            GuacamoleWriter writer = tunnel.getSocket().getWriter();
            writer.writeInstruction(new GuacamoleInstruction(
                    "file", "71", "text/plain", "first.txt"));
            writer.writeInstruction(new GuacamoleInstruction(
                    "file", "72", "text/plain", "second.txt"));

            Assert.assertTrue(raw.containsInstruction("file", "71"));
            Assert.assertFalse(raw.containsInstruction("file", "72"));
            Assert.assertTrue("busy upload must end only its guacd stream",
                    raw.containsInstruction("end", "72"));
            GuacamoleInstruction abort = tunnel.getSocket().getReader().readInstruction();
            Assert.assertEquals("ack", abort.getOpcode());
            Assert.assertEquals(Arrays.asList("72", "FILE_TRANSFER_DIRECTION_BUSY", "1"),
                    abort.getArgs());
            Assert.assertEquals(1, protocol.activeTransferCount());
            Assert.assertTrue(raw.isOpen());
            Assert.assertTrue(tunnel.isOpen());
        }
        finally {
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

    private static void assertLateUploadAfterCancel(GuacamoleTunnel tunnel, MemorySocket raw,
            String stream)
            throws Exception {
        int writesBeforeLate = raw.writes.size();
        tunnel.getSocket().getWriter().writeInstruction(new GuacamoleInstruction(
                "blob", stream, "aGk="));
        tunnel.getSocket().getWriter().writeInstruction(new GuacamoleInstruction(
                "end", stream));
        Assert.assertEquals("cancelled transfer late frames must be dropped",
                writesBeforeLate, raw.writes.size());
        Assert.assertTrue(tunnel.isOpen());
    }

    @Test
    public void transferTerminalIsClearedWhenTheSameStreamStartsMetadata() throws Exception {
        RecordingAuditStore audit = new RecordingAuditStore();
        Fe01204TransferProtocol protocol = protocol(audit);
        MemorySocket raw = raw(
                new GuacamoleInstruction("body", "object-file", "66", "text/plain",
                        "report.txt"),
                new GuacamoleInstruction("blob", "66", "aGk="),
                new GuacamoleInstruction("end", "66"),
                new GuacamoleInstruction("body", "object-index", "66",
                        FILESYSTEM_INDEX_MIME, "/"),
                new GuacamoleInstruction("blob", "66", "e30="),
                new GuacamoleInstruction("end", "66"),
                new GuacamoleInstruction("sync", "after-transfer-metadata-reuse"));
        GuacamoleTunnel tunnel = connect(protocol, raw);
        try {
            GuacamoleReader reader = tunnel.getSocket().getReader();
            Assert.assertEquals("body", reader.readInstruction().getOpcode());
            Assert.assertEquals("blob", reader.readInstruction().getOpcode());
            Assert.assertEquals("end", reader.readInstruction().getOpcode());
            Assert.assertEquals(1, protocol.transferTerminalCount());
            Assert.assertEquals("body", reader.readInstruction().getOpcode());
            Assert.assertEquals("blob", reader.readInstruction().getOpcode());
            Assert.assertEquals("end", reader.readInstruction().getOpcode());
            Assert.assertEquals("sync", reader.readInstruction().getOpcode());
            Assert.assertEquals(0, protocol.activeTransferCount());
            Assert.assertEquals(0, protocol.metadataStreamCount());
            Assert.assertEquals(0, protocol.transferTerminalCount());
            Assert.assertEquals(1, protocol.metadataTerminalCount());
            Assert.assertEquals(2, audit.events.size());
            Assert.assertTrue(raw.isOpen());
            Assert.assertTrue(tunnel.isOpen());
        }
        finally {
            tunnel.close();
        }
    }

    @Test
    public void completedTransferTerminalDoesNotBlockOppositeDirectionReuse() throws Exception {
        RecordingAuditStore audit = new RecordingAuditStore();
        Fe01204TransferProtocol protocol = protocol(audit);
        MemorySocket raw = raw(
                new GuacamoleInstruction("body", "object-download", "67", "text/plain",
                        "download.txt"),
                new GuacamoleInstruction("blob", "67", "aGk="),
                new GuacamoleInstruction("end", "67"));
        GuacamoleTunnel tunnel = connect(protocol, raw);
        try {
            GuacamoleReader reader = tunnel.getSocket().getReader();
            Assert.assertEquals("body", reader.readInstruction().getOpcode());
            Assert.assertEquals("blob", reader.readInstruction().getOpcode());
            Assert.assertEquals("end", reader.readInstruction().getOpcode());
            Assert.assertEquals(1, protocol.transferTerminalCount());

            raw.reads.add(new GuacamoleInstruction("ack", "67", "upload-ready", "0"));
            GuacamoleWriter writer = tunnel.getSocket().getWriter();
            writer.writeInstruction(new GuacamoleInstruction(
                    "file", "67", "text/plain", "upload.txt"));
            writer.writeInstruction(new GuacamoleInstruction("blob", "67", "aGk="));
            writer.writeInstruction(new GuacamoleInstruction("end", "67"));
            Assert.assertEquals("ack", reader.readInstruction().getOpcode());
            Assert.assertEquals(0, protocol.activeTransferCount());
            Assert.assertEquals(1, protocol.transferTerminalCount());
            Assert.assertEquals(4, audit.events.size());
            Assert.assertTrue(raw.isOpen());
            Assert.assertTrue(tunnel.isOpen());
        }
        finally {
            tunnel.close();
        }
    }

    private static void assertLateDownloadAfterCancel(GuacamoleTunnel tunnel, MemorySocket raw,
            String stream) throws Exception {
        raw.reads.add(new GuacamoleInstruction("blob", stream, "aGk="));
        raw.reads.add(new GuacamoleInstruction("end", stream));
        raw.reads.add(new GuacamoleInstruction("sync", "after-cancel"));
        GuacamoleReader reader = tunnel.getSocket().getReader();
        Assert.assertEquals("sync", reader.readInstruction().getOpcode());
        Assert.assertTrue(tunnel.isOpen());
    }

    private static Fe01204TransferEventBridge.EventContext context() {
        return new Fe01204TransferEventBridge.EventContext(
                "lease-redacted", "operator-redacted", "transfer-redacted",
                Fe01204TransferEventBridge.Direction.UPLOAD, "txt", DIGEST);
    }

    private static String digestOf(String value) throws Exception {
        byte[] digest = java.security.MessageDigest.getInstance("SHA-256")
                .digest(value.getBytes(StandardCharsets.UTF_8));
        StringBuilder result = new StringBuilder(64);
        for (byte item : digest)
            result.append(String.format("%02x", item & 0xff));
        return result.toString();
    }

    private static void setProperty(String key, String value) {
        System.setProperty(key, value);
    }

    private static void clearProperty(String key) {
        System.clearProperty(key);
    }

    private static void sendJson(com.sun.net.httpserver.HttpExchange exchange, String value)
            throws IOException {
        byte[] response = value.getBytes(StandardCharsets.UTF_8);
        exchange.getResponseHeaders().set("Content-Type", "application/json");
        exchange.sendResponseHeaders(200, response.length);
        OutputStream output = exchange.getResponseBody();
        try {
            output.write(response);
        }
        finally {
            output.close();
        }
    }

    private static void drain(InputStream input) throws IOException {
        byte[] buffer = new byte[256];
        while (input.read(buffer) != -1) {
            // Drain the bounded activity request before sending its response.
        }
        input.close();
    }

    private static X509Certificate selfSigned(KeyPair keyPair) throws Exception {
        long now = System.currentTimeMillis();
        X500Name owner = new X500Name("CN=localhost");
        X509CertInfo info = new X509CertInfo();
        info.set(X509CertInfo.VERSION, new CertificateVersion(CertificateVersion.V3));
        info.set(X509CertInfo.SERIAL_NUMBER,
                new CertificateSerialNumber(new SecureRandom().nextInt() & 0x7fffffff));
        info.set(X509CertInfo.SUBJECT, owner);
        info.set(X509CertInfo.ISSUER, owner);
        info.set(X509CertInfo.VALIDITY,
                new CertificateValidity(new java.util.Date(now - 60000L),
                        new java.util.Date(now + 300000L)));
        info.set(X509CertInfo.KEY, new CertificateX509Key(keyPair.getPublic()));
        info.set(X509CertInfo.ALGORITHM_ID,
                new CertificateAlgorithmId(AlgorithmId.get("SHA256withRSA")));
        X509CertImpl certificate = new X509CertImpl(info);
        certificate.sign(keyPair.getPrivate(), "SHA256withRSA");
        return certificate;
    }

    private static KeyStore createKeyStore(KeyPair keyPair, X509Certificate certificate)
            throws Exception {
        KeyStore keyStore = KeyStore.getInstance("JKS");
        keyStore.load(null, null);
        keyStore.setKeyEntry("poc", keyPair.getPrivate(), "changeit".toCharArray(),
                new java.security.cert.Certificate[] {certificate});
        return keyStore;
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

    private static Fe01204TransferProtocol protocol(RecordingAuditStore audit,
            LongSupplier clock, int terminalCapacity, long terminalTtlNanos) {
        return new Fe01204TransferProtocol(
                new Fe01204DrivePolicy(true, true, "RemoteOps", DRIVE_PATH, true),
                new Fe01204TransferEventBridge(audit), "lease-redacted", "operator-redacted",
                clock, terminalCapacity, terminalTtlNanos);
    }

    private static Fe01204TransferProtocol protocol(RecordingAuditStore audit,
            Fe01204TransferDiagnostics.Sink diagnostics) {
        return new Fe01204TransferProtocol(
                new Fe01204DrivePolicy(true, true, "RemoteOps", DRIVE_PATH, true),
                new Fe01204TransferEventBridge(audit), "lease-redacted", "operator-redacted",
                System::nanoTime,
                Fe01204TransferInterpreter.DEFAULT_METADATA_TERMINAL_CAPACITY,
                Fe01204TransferInterpreter.DEFAULT_METADATA_TERMINAL_TTL_NANOS,
                diagnostics);
    }

    private static void readMetadata(GuacamoleReader reader) throws Exception {
        Assert.assertEquals("body", reader.readInstruction().getOpcode());
        Assert.assertEquals("blob", reader.readInstruction().getOpcode());
        Assert.assertEquals("end", reader.readInstruction().getOpcode());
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
        private final Queue<char[]> charReads = new LinkedList<char[]>();
        private final List<GuacamoleInstruction> writes =
                new ArrayList<GuacamoleInstruction>();
        private final StringBuilder rawWrites = new StringBuilder();
        private final MemoryWriter writer = new MemoryWriter(writes, rawWrites);
        private boolean open = true;

        private MemorySocket(GuacamoleInstruction... instructions) {
            reads.addAll(Arrays.asList(instructions));
        }

        @Override
        public String toString() {
            return "raw-socket-secret=socket-raw-value account=alice@example.invalid"
                    + " ip=198.51.100.24";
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
                    if (!charReads.isEmpty())
                        return charReads.remove();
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
        private final StringBuilder rawWrites;

        private MemoryWriter(List<GuacamoleInstruction> writes, StringBuilder rawWrites) {
            this.writes = writes;
            this.rawWrites = rawWrites;
        }

        @Override
        public void write(char[] chars, int offset, int length) {
            rawWrites.append(chars, offset, length);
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
