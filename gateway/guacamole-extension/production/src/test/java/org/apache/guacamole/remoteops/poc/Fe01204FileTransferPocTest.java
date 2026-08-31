/* FE012-04 POC ONLY. */
package org.apache.guacamole.remoteops.poc;

import java.io.ByteArrayInputStream;
import java.nio.charset.StandardCharsets;
import java.util.ArrayList;
import java.util.List;
import java.util.Map;
import java.time.Instant;
import java.io.IOException;
import java.io.InputStream;
import java.io.ByteArrayOutputStream;
import java.util.Arrays;
import java.util.Collections;
import java.util.LinkedList;
import java.util.Queue;
import java.util.concurrent.atomic.AtomicReference;
import org.apache.guacamole.net.RequestDetails;
import org.apache.guacamole.GuacamoleException;
import org.apache.guacamole.io.GuacamoleReader;
import org.apache.guacamole.io.GuacamoleWriter;
import org.apache.guacamole.net.GuacamoleSocket;
import org.apache.guacamole.net.GuacamoleTunnel;
import org.apache.guacamole.net.auth.AuthenticatedUser;
import org.apache.guacamole.net.auth.Connection;
import org.apache.guacamole.net.auth.Credentials;
import org.apache.guacamole.net.auth.UserContext;
import org.apache.guacamole.net.auth.permission.ObjectPermission;
import org.apache.guacamole.net.auth.permission.ObjectPermissionSet;
import org.apache.guacamole.remoteops.ConnectionCatalog;
import org.apache.guacamole.protocol.GuacamoleConfiguration;
import org.apache.guacamole.protocol.GuacamoleClientInformation;
import org.apache.guacamole.protocol.GuacamoleInstruction;
import org.apache.guacamole.protocol.GuacamoleProtocolVersion;
import org.apache.guacamole.net.DelegatingGuacamoleSocket;
import org.junit.Assert;
import org.junit.Test;

public final class Fe01204FileTransferPocTest {

    private static final String DRIVE_PATH =
            "/transfer/0123456789abcdef0123456789abcdef";
    private static final String DIGEST =
            "0123456789abcdef0123456789abcdef0123456789abcdef0123456789abcdef";

    @Test
    public void appliesAllLeaseDriveParametersOnServerSideConfiguration() {
        Fe01204DrivePolicy policy = new Fe01204DrivePolicy(
                true, false, "RemoteOps 文件中转", DRIVE_PATH, true);
        GuacamoleConfiguration configuration = new GuacamoleConfiguration();
        configuration.setParameter("hostname", "target.invalid");
        configuration.setParameter("username", "server-only");

        policy.apply(configuration);

        Assert.assertEquals("true", configuration.getParameter("enable-drive"));
        Assert.assertEquals("false", configuration.getParameter("disable-upload"));
        Assert.assertEquals("true", configuration.getParameter("disable-download"));
        Assert.assertEquals("RemoteOps 文件中转", configuration.getParameter("drive-name"));
        Assert.assertEquals(DRIVE_PATH, configuration.getParameter("drive-path"));
        Assert.assertEquals("true", configuration.getParameter("create-drive-path"));
        Assert.assertEquals("target.invalid", configuration.getParameter("hostname"));

        Map<String, String> values = policy.toParameters();
        Assert.assertEquals(6, values.size());
        Assert.assertFalse(values.containsKey("hostname"));
        Assert.assertFalse(values.containsKey("password"));
    }

    @Test
    public void providerOverlaysLeasePolicyAfterRedeemWithoutReturningTargetToBrowser()
            throws Exception {
        ConnectionCatalog catalog;
        try {
            catalog = ConnectionCatalog.from(new ByteArrayInputStream((
                    "connection.conn-01.protocol=rdp\n"
                    + "connection.conn-01.parameter.hostname=target.invalid\n"
                    + "connection.conn-01.parameter.username=server-only\n")
                    .getBytes(StandardCharsets.UTF_8)));
        }
        catch (Exception exception) {
            throw new AssertionError(exception);
        }
        Fe01204LeaseRedeemer redeemer = new Fe01204LeaseRedeemer() {
            @Override
            public Fe01204RedeemResult redeem(String ticket, String browserSession) {
                Assert.assertEquals("ticket-redacted", ticket);
                Assert.assertEquals("session-redacted", browserSession);
                return new Fe01204RedeemResult(
                        "conn-01", "lease-redacted", "launch-redacted", "INITIAL_REDEEM",
                        Instant.now().plusSeconds(60),
                        new Fe01204DrivePolicy(true, false, "RemoteOps 文件中转", DRIVE_PATH, true));
            }
        };
        Fe01204AuthenticationProvider provider = new Fe01204AuthenticationProvider(
                redeemer,
                catalog,
                "remote_ops_guacamole_ticket",
                "remote_ops_browser_session");

        Map<String, org.apache.guacamole.protocol.GuacamoleConfiguration> configurations =
                provider.getAuthorizedConfigurations(credentials());

        Assert.assertNotNull(configurations);
        org.apache.guacamole.protocol.GuacamoleConfiguration configuration =
                configurations.get("conn-01");
        Assert.assertNotNull(configuration);
        Assert.assertEquals("true", configuration.getParameter("enable-drive"));
        Assert.assertEquals("false", configuration.getParameter("disable-upload"));
        Assert.assertEquals("true", configuration.getParameter("disable-download"));
        Assert.assertEquals(DRIVE_PATH, configuration.getParameter("drive-path"));
        Assert.assertEquals("target.invalid", configuration.getParameter("hostname"));
    }

    @Test
    public void providerReturnsPocUserContextAndCustomConnection() throws Exception {
        ConnectionCatalog catalog;
        try {
            catalog = ConnectionCatalog.from(new ByteArrayInputStream((
                    "connection.conn-01.protocol=rdp\n"
                    + "connection.conn-01.parameter.hostname=target.invalid\n")
                    .getBytes(StandardCharsets.UTF_8)));
        }
        catch (Exception exception) {
            throw new AssertionError(exception);
        }
        Fe01204LeaseRedeemer redeemer = new Fe01204LeaseRedeemer() {
            @Override
            public Fe01204RedeemResult redeem(String ticket, String browserSession) {
                return new Fe01204RedeemResult(
                        "conn-01", "lease-redacted", "launch-redacted", "INITIAL_REDEEM",
                        Instant.now().plusSeconds(60),
                        new Fe01204DrivePolicy(true, true, "RemoteOps", DRIVE_PATH, true));
            }
        };
        Fe01204AuthenticationProvider provider = new Fe01204AuthenticationProvider(
                redeemer, catalog, "remote_ops_guacamole_ticket", "remote_ops_browser_session");

        AuthenticatedUser user = provider.authenticateUser(credentials());
        UserContext context = provider.getUserContext(user);
        Connection connection = context.getConnectionDirectory().get("conn-01");

        Assert.assertTrue(context instanceof Fe01204UserContext);
        Assert.assertTrue(connection instanceof Fe01204Connection);
        Assert.assertEquals("ROOT", connection.getParentIdentifier());
    }

    @Test
    public void opaqueUserCanReadOnlyTheCurrentConnectionAndRootContainsIt()
            throws Exception {
        ConnectionCatalog catalog;
        try {
            catalog = ConnectionCatalog.from(new ByteArrayInputStream((
                    "connection.conn-01.protocol=rdp\n"
                    + "connection.conn-01.parameter.hostname=target.invalid\n"
                    + "connection.other.protocol=rdp\n")
                    .getBytes(StandardCharsets.UTF_8)));
        }
        catch (Exception exception) {
            throw new AssertionError(exception);
        }
        Fe01204LeaseRedeemer redeemer = new Fe01204LeaseRedeemer() {
            @Override
            public Fe01204RedeemResult redeem(String ticket, String browserSession) {
                return new Fe01204RedeemResult(
                        "conn-01", "lease-redacted", "launch-redacted", "INITIAL_REDEEM",
                        Instant.now().plusSeconds(60),
                        new Fe01204DrivePolicy(false, false, "RemoteOps", DRIVE_PATH, true));
            }
        };
        Fe01204AuthenticationProvider provider = new Fe01204AuthenticationProvider(
                redeemer, catalog, "remote_ops_guacamole_ticket", "remote_ops_browser_session");

        UserContext context = provider.getUserContext(provider.authenticateUser(credentials()));
        ObjectPermissionSet permissions = context.self().getConnectionPermissions();
        Assert.assertTrue(permissions.hasPermission(ObjectPermission.Type.READ, "conn-01"));
        Assert.assertFalse(permissions.hasPermission(ObjectPermission.Type.READ, "other"));
        Assert.assertFalse(permissions.hasPermission(ObjectPermission.Type.UPDATE, "conn-01"));
        Assert.assertFalse(permissions.hasPermission(ObjectPermission.Type.DELETE, "conn-01"));
        Assert.assertFalse(permissions.hasPermission(ObjectPermission.Type.ADMINISTER, "conn-01"));
        Assert.assertEquals(Collections.singleton("conn-01"),
                context.getRootConnectionGroup().getConnectionIdentifiers());
    }

    @Test
    public void pocProviderIsPubliclyInstantiableAndProfileManifestIsSeparate() throws Exception {
        Assert.assertNotNull(new Fe01204AuthenticationProvider());
        InputStream pocManifest = getClass().getClassLoader().getResourceAsStream(
                "guac-manifest-fe012-04-poc.json");
        Assert.assertNotNull("isolated POC manifest must be packaged", pocManifest);
        ByteArrayOutputStream bytes = new ByteArrayOutputStream();
        byte[] buffer = new byte[256];
        int read;
        while ((read = pocManifest.read(buffer)) != -1)
            bytes.write(buffer, 0, read);
        String poc = new String(bytes.toByteArray(), StandardCharsets.UTF_8);
        Assert.assertTrue(poc.contains("Fe01204AuthenticationProvider"));

        InputStream productionManifest = getClass().getClassLoader().getResourceAsStream(
                "guac-manifest.json");
        Assert.assertNotNull(productionManifest);
        bytes.reset();
        while ((read = productionManifest.read(buffer)) != -1)
            bytes.write(buffer, 0, read);
        String rootManifest = new String(bytes.toByteArray(), StandardCharsets.UTF_8);
        if (Boolean.getBoolean("remoteops.poc.profile"))
            Assert.assertTrue(rootManifest.contains("Fe01204AuthenticationProvider"));
        else
            Assert.assertFalse(rootManifest.contains("Fe01204AuthenticationProvider"));
    }

    @Test
    public void realConnectionConnectReturnsConfiguredSocketWithTransferDecorator()
            throws Exception {
        RecordingAuditStore audit = new RecordingAuditStore();
        Fe01204TransferProtocol protocol = new Fe01204TransferProtocol(
                new Fe01204DrivePolicy(true, true, "RemoteOps", DRIVE_PATH, true),
                new Fe01204TransferEventBridge(audit), "lease-redacted", "operator-redacted");
        final MemorySocket raw = new MemorySocket(
                new GuacamoleInstruction("args", GuacamoleProtocolVersion.LATEST.toString()),
                new GuacamoleInstruction("ready", "guac-connection"),
                new GuacamoleInstruction("ack", "1", "ok", "0"));
        GuacamoleConfiguration configuration = new GuacamoleConfiguration();
        configuration.setProtocol("rdp");
        configuration.setParameter("hostname", "target.invalid");
        Fe01204Connection connection = new Fe01204Connection(
                "conn-01", "conn-01", configuration, protocol,
                ignored -> raw);

        GuacamoleTunnel tunnel = connection.connect(new GuacamoleClientInformation(),
                Collections.<String, String>emptyMap());
        Assert.assertTrue(tunnel.getSocket() instanceof DelegatingGuacamoleSocket);
        Assert.assertTrue(tunnel.getSocket().getClass().getName().contains("Fe01204TransferSocket"));

        int writesBeforeTransfer = raw.writes.size();
        tunnel.getSocket().getWriter().writeInstruction(
                new GuacamoleInstruction("file", "1", "text/plain", "report.txt"));
        tunnel.getSocket().getWriter().writeInstruction(
                new GuacamoleInstruction("blob", "1", "aGVsbG8="));
        tunnel.getSocket().getWriter().writeInstruction(new GuacamoleInstruction("end", "1"));
        Assert.assertEquals("ack", tunnel.getSocket().getReader().readInstruction().getOpcode());

        Assert.assertEquals(3, raw.writes.size() - writesBeforeTransfer);
        Assert.assertEquals("file", raw.writes.get(writesBeforeTransfer).getOpcode());
        Assert.assertEquals(2, audit.events.size());
        Assert.assertEquals(Fe01204TransferEventBridge.EventKind.START,
                audit.events.get(0).getKind());
        Assert.assertEquals(Fe01204TransferEventBridge.EventKind.COMPLETE,
                audit.events.get(1).getKind());
        Assert.assertEquals(5L, audit.events.get(1).getByteCount());
        tunnel.close();
    }

    @Test
    public void connectionPassesComposeGuacdEndpointToSocketFactory() throws Exception {
        RecordingAuditStore audit = new RecordingAuditStore();
        Fe01204TransferProtocol protocol = new Fe01204TransferProtocol(
                new Fe01204DrivePolicy(true, true, "RemoteOps", DRIVE_PATH, true),
                new Fe01204TransferEventBridge(audit), "lease-redacted", "operator-redacted");
        final AtomicReference<GuacamoleConfiguration> observed =
                new AtomicReference<GuacamoleConfiguration>();
        final MemorySocket raw = new MemorySocket(
                new GuacamoleInstruction("args", GuacamoleProtocolVersion.LATEST.toString()),
                new GuacamoleInstruction("ready", "guac-connection"));
        GuacamoleConfiguration configuration = new GuacamoleConfiguration();
        configuration.setProtocol("rdp");
        configuration.setParameter("guacd-host", "guacd");
        configuration.setParameter("guacd-port", "4822");
        configuration.setParameter("hostname", "target.invalid");
        Fe01204Connection connection = new Fe01204Connection(
                "conn-01", "conn-01", configuration, protocol,
                value -> {
                    observed.set(value);
                    return raw;
                });

        GuacamoleTunnel tunnel = connection.connect(new GuacamoleClientInformation(),
                Collections.<String, String>emptyMap());
        Assert.assertNotNull(observed.get());
        Assert.assertEquals("guacd", observed.get().getParameter("guacd-host"));
        Assert.assertEquals("4822", observed.get().getParameter("guacd-port"));
        tunnel.close();
    }

    @Test
    public void auditStartFailureRejectsFirstFileBeforeForwardAndKeepsRdpOpen() throws Exception {
        Fe01204AuditStore failing = new Fe01204AuditStore() {
            @Override
            public void persist(Fe01204TransferEventBridge.TransferEvent event) throws IOException {
                throw new IOException("audit unavailable");
            }
        };
        Fe01204TransferProtocol protocol = new Fe01204TransferProtocol(
                new Fe01204DrivePolicy(true, true, "RemoteOps", DRIVE_PATH, true),
                new Fe01204TransferEventBridge(failing), "lease-redacted", "operator-redacted");
        final MemorySocket raw = new MemorySocket(
                new GuacamoleInstruction("args", GuacamoleProtocolVersion.LATEST.toString()),
                new GuacamoleInstruction("ready", "guac-connection"));
        GuacamoleConfiguration configuration = new GuacamoleConfiguration();
        configuration.setProtocol("rdp");
        configuration.setParameter("hostname", "target.invalid");
        Fe01204Connection connection = new Fe01204Connection(
                "conn-01", "conn-01", configuration, protocol,
                ignored -> raw);
        GuacamoleTunnel tunnel = connection.connect(new GuacamoleClientInformation(),
                Collections.<String, String>emptyMap());

        tunnel.getSocket().getWriter().writeInstruction(
                new GuacamoleInstruction("file", "7", "text/plain", "report.txt"));
        GuacamoleInstruction abort = tunnel.getSocket().getReader().readInstruction();
        Assert.assertEquals("ack", abort.getOpcode());
        Assert.assertEquals(Arrays.asList("7", "TRANSFER_START_AUDIT_FAILED", "1"),
                abort.getArgs());
        int writesBeforeLate = raw.writes.size();
        tunnel.getSocket().getWriter().writeInstruction(
                new GuacamoleInstruction("blob", "7", "aGk="));
        tunnel.getSocket().getWriter().writeInstruction(
                new GuacamoleInstruction("end", "7"));
        Assert.assertEquals("audit-refused streams absorb late data",
                writesBeforeLate, raw.writes.size());
        Assert.assertTrue(raw.isOpen());
        Assert.assertFalse(raw.containsOpcode("file"));
        Assert.assertTrue(tunnel.isOpen());
        tunnel.close();
    }

    @Test
    public void exactProtocolParsesDownloadAndRejectsBusyDirection() throws Exception {
        RecordingAuditStore audit = new RecordingAuditStore();
        Fe01204TransferProtocol protocol = new Fe01204TransferProtocol(
                new Fe01204DrivePolicy(true, true, "RemoteOps", DRIVE_PATH, true),
                new Fe01204TransferEventBridge(audit), "lease-redacted", "operator-redacted");
        final MemorySocket raw = new MemorySocket(
                new GuacamoleInstruction("args", GuacamoleProtocolVersion.LATEST.toString()),
                new GuacamoleInstruction("ready", "guac-connection"),
                new GuacamoleInstruction("body", "object-2", "2", "text/plain", "download.txt"),
                new GuacamoleInstruction("blob", "2", "aGk="),
                new GuacamoleInstruction("ack", "2", "ok", "1"));
        GuacamoleConfiguration configuration = new GuacamoleConfiguration();
        configuration.setProtocol("rdp");
        configuration.setParameter("hostname", "target.invalid");
        Fe01204Connection connection = new Fe01204Connection(
                "conn-01", "conn-01", configuration, protocol,
                ignored -> raw);
        GuacamoleTunnel tunnel = connection.connect(new GuacamoleClientInformation(),
                Collections.<String, String>emptyMap());
        GuacamoleReader reader = tunnel.getSocket().getReader();
        Assert.assertEquals("body", reader.readInstruction().getOpcode());
        tunnel.getSocket().getReader();
        Assert.assertEquals("blob", reader.readInstruction().getOpcode());
        Assert.assertEquals("ack", reader.readInstruction().getOpcode());
        Assert.assertEquals(Fe01204TransferEventBridge.EventKind.FAIL,
                audit.events.get(audit.events.size() - 1).getKind());
        // The second upload is blocked while an upload is active, proving the
        // one-per-direction gate without affecting the download direction.
        tunnel.getSocket().getWriter().writeInstruction(
                new GuacamoleInstruction("file", "3", "text/plain", "upload.txt"));
        tunnel.getSocket().getWriter().writeInstruction(
                new GuacamoleInstruction("file", "4", "text/plain", "busy.txt"));
        Assert.assertTrue(raw.containsOpcode("end"));
        GuacamoleInstruction busyAbort = tunnel.getSocket().getReader().readInstruction();
        Assert.assertEquals("ack", busyAbort.getOpcode());
        Assert.assertEquals(Arrays.asList("4", "FILE_TRANSFER_DIRECTION_BUSY", "1"),
                busyAbort.getArgs());
        protocol.cancelAll("test-cancel");
        Assert.assertTrue(raw.isOpen());
        tunnel.close();
    }

    @Test
    public void auditCompleteFailureUsesPerStreamAbortAndKeepsRdpOpen() throws Exception {
        Fe01204AuditStore failing = new Fe01204AuditStore() {
            @Override
            public void persist(Fe01204TransferEventBridge.TransferEvent event)
                    throws IOException {
                if (event.getKind() == Fe01204TransferEventBridge.EventKind.COMPLETE)
                    throw new IOException("audit unavailable");
            }
        };
        Fe01204TransferProtocol protocol = new Fe01204TransferProtocol(
                new Fe01204DrivePolicy(true, true, "RemoteOps", DRIVE_PATH, true),
                new Fe01204TransferEventBridge(failing), "lease-redacted", "operator-redacted");
        final MemorySocket raw = new MemorySocket(
                new GuacamoleInstruction("args", GuacamoleProtocolVersion.LATEST.toString()),
                new GuacamoleInstruction("ready", "guac-connection"),
                new GuacamoleInstruction("ack", "8", "ok", "0"));
        GuacamoleConfiguration configuration = new GuacamoleConfiguration();
        configuration.setProtocol("rdp");
        configuration.setParameter("hostname", "target.invalid");
        GuacamoleTunnel tunnel = new Fe01204Connection(
                "conn-01", "conn-01", configuration, protocol, ignored -> raw)
                .connect(new GuacamoleClientInformation(), Collections.<String, String>emptyMap());
        try {
            GuacamoleWriter writer = tunnel.getSocket().getWriter();
            writer.writeInstruction(new GuacamoleInstruction(
                    "file", "8", "text/plain", "complete.txt"));
            writer.writeInstruction(new GuacamoleInstruction("blob", "8", "aGk="));
            writer.writeInstruction(new GuacamoleInstruction("end", "8"));
            Assert.assertEquals("ack", tunnel.getSocket().getReader().readInstruction().getOpcode());
            GuacamoleInstruction abort = tunnel.getSocket().getReader().readInstruction();
            Assert.assertEquals("ack", abort.getOpcode());
            Assert.assertEquals(Arrays.asList("8", "TRANSFER_COMPLETE_AUDIT_FAILED", "1"),
                    abort.getArgs());
            Assert.assertTrue(raw.containsOpcode("file"));
            Assert.assertTrue(raw.containsOpcode("end"));
            Assert.assertTrue(raw.isOpen());
            Assert.assertTrue(tunnel.isOpen());
        }
        finally {
            tunnel.close();
        }
    }

    @Test
    public void exactProtocolParsesPutAndDownloadEndInParallelDirections() throws Exception {
        RecordingAuditStore audit = new RecordingAuditStore();
        Fe01204TransferProtocol protocol = new Fe01204TransferProtocol(
                new Fe01204DrivePolicy(true, true, "RemoteOps", DRIVE_PATH, true),
                new Fe01204TransferEventBridge(audit), "lease-redacted", "operator-redacted");
        final MemorySocket raw = new MemorySocket(
                new GuacamoleInstruction("args", GuacamoleProtocolVersion.LATEST.toString()),
                new GuacamoleInstruction("ready", "guac-connection"),
                new GuacamoleInstruction("body", "object-8", "8", "text/plain", "download.txt"),
                new GuacamoleInstruction("blob", "8", "aGk="),
                new GuacamoleInstruction("end", "8"),
                new GuacamoleInstruction("ack", "7", "ok", "0"));
        GuacamoleConfiguration configuration = new GuacamoleConfiguration();
        configuration.setProtocol("rdp");
        configuration.setParameter("hostname", "target.invalid");
        Fe01204Connection connection = new Fe01204Connection(
                "conn-01", "conn-01", configuration, protocol,
                ignored -> raw);
        GuacamoleTunnel tunnel = connection.connect(new GuacamoleClientInformation(),
                Collections.<String, String>emptyMap());

        tunnel.getSocket().getWriter().writeInstruction(new GuacamoleInstruction(
                "put", "object-7", "7", "application/octet-stream", "upload.bin"));
        tunnel.getSocket().getWriter().writeInstruction(
                new GuacamoleInstruction("blob", "7", "aGk="));
        tunnel.getSocket().getWriter().writeInstruction(new GuacamoleInstruction("end", "7"));
        GuacamoleReader reader = tunnel.getSocket().getReader();
        Assert.assertEquals("body", reader.readInstruction().getOpcode());
        Assert.assertEquals("blob", reader.readInstruction().getOpcode());
        Assert.assertEquals("end", reader.readInstruction().getOpcode());
        Assert.assertEquals("ack", reader.readInstruction().getOpcode());

        Assert.assertEquals(4, audit.events.size());
        Assert.assertEquals(Fe01204TransferEventBridge.EventKind.START,
                audit.events.get(0).getKind());
        Assert.assertEquals(Fe01204TransferEventBridge.EventKind.START,
                audit.events.get(1).getKind());
        Assert.assertEquals(Fe01204TransferEventBridge.EventKind.COMPLETE,
                audit.events.get(2).getKind());
        Assert.assertEquals(Fe01204TransferEventBridge.EventKind.COMPLETE,
                audit.events.get(3).getKind());
        Assert.assertEquals(2L, audit.events.get(2).getByteCount());
        Assert.assertEquals(2L, audit.events.get(3).getByteCount());
        tunnel.close();
    }

    @Test
    public void disabledDirectionRejectsFileInstructionBeforeForward() throws Exception {
        RecordingAuditStore audit = new RecordingAuditStore();
        Fe01204TransferProtocol protocol = new Fe01204TransferProtocol(
                new Fe01204DrivePolicy(false, true, "RemoteOps", DRIVE_PATH, true),
                new Fe01204TransferEventBridge(audit), "lease-redacted", "operator-redacted");
        final MemorySocket raw = new MemorySocket(
                new GuacamoleInstruction("args", GuacamoleProtocolVersion.LATEST.toString()),
                new GuacamoleInstruction("ready", "guac-connection"));
        GuacamoleConfiguration configuration = new GuacamoleConfiguration();
        configuration.setProtocol("rdp");
        configuration.setParameter("hostname", "target.invalid");
        Fe01204Connection connection = new Fe01204Connection(
                "conn-01", "conn-01", configuration, protocol,
                ignored -> raw);
        GuacamoleTunnel tunnel = connection.connect(new GuacamoleClientInformation(),
                Collections.<String, String>emptyMap());
        tunnel.getSocket().getWriter().writeInstruction(
                new GuacamoleInstruction("file", "11", "text/plain", "blocked.txt"));
        Assert.assertTrue(raw.containsOpcode("end"));
        Assert.assertFalse(raw.containsOpcode("file"));
        Assert.assertEquals(Arrays.asList("11", "FILE_TRANSFER_DIRECTION_DISABLED", "1"),
                tunnel.getSocket().getReader().readInstruction().getArgs());
        Assert.assertTrue(tunnel.isOpen());
        tunnel.close();
    }

    @Test
    public void rejectsNonOpaqueOrEscapingLeasePaths() {
        for (String path : new String[] {
                "/transfer/short",
                "/transfer/a/child",
                "/transfer/../outside",
                "/other/0123456789abcdef0123456789abcdef",
                "/transfer/0123456789abcdef0123456789abcdef\0"
        }) {
            try {
                new Fe01204DrivePolicy(true, false, "RemoteOps", path, true);
                Assert.fail("path should be rejected: " + path);
            }
            catch (IllegalArgumentException expected) {
                // expected
            }
        }
    }

    @Test
    public void auditPersistenceFailureFailsClosed() throws Exception {
        Fe01204TransferEventBridge.EventContext context = context();
        Fe01204AuditStore failingStore = new Fe01204AuditStore() {
            @Override
            public void persist(Fe01204TransferEventBridge.TransferEvent event) throws IOException {
                throw new IOException("audit unavailable");
            }
        };
        try {
            new Fe01204TransferEventBridge(failingStore).start(context);
            Assert.fail("audit persistence failure must fail closed");
        }
        catch (IOException expected) {
            Assert.assertEquals("audit unavailable", expected.getMessage());
        }
    }

    @Test
    public void concreteAuditStoreReceivesAllFourEventKindsWithoutRawFilename() throws Exception {
        final List<Fe01204TransferEventBridge.TransferEvent> events =
                new ArrayList<Fe01204TransferEventBridge.TransferEvent>();
        Fe01204AuditStore store = new Fe01204AuditStore() {
            @Override
            public void persist(Fe01204TransferEventBridge.TransferEvent event) {
                events.add(event);
            }
        };
        Fe01204TransferEventBridge bridge = new Fe01204TransferEventBridge(store);
        Fe01204TransferEventBridge.EventContext context = context();

        bridge.start(context);
        bridge.complete(context, 7L);
        bridge.fail(context, "TRANSFER_FAILED");
        bridge.cancel(context);

        Assert.assertEquals(4, events.size());
        Assert.assertEquals(Fe01204TransferEventBridge.EventKind.START,
                events.get(0).getKind());
        Assert.assertEquals(Fe01204TransferEventBridge.EventKind.COMPLETE,
                events.get(1).getKind());
        Assert.assertEquals(Fe01204TransferEventBridge.EventKind.FAIL,
                events.get(2).getKind());
        Assert.assertEquals(Fe01204TransferEventBridge.EventKind.CANCEL,
                events.get(3).getKind());
        Assert.assertEquals(7L, events.get(1).getByteCount());
        Assert.assertEquals(DIGEST, events.get(0).getContext().getFileNameDigest());
    }

    @Test
    public void policySnapshotIsRedactedAndEmittedOncePerLease() throws Exception {
        java.nio.file.Path directory = java.nio.file.Files.createTempDirectory(
                "fe01204-policy-snapshot");
        java.nio.file.Path auditPath = directory.resolve("audit.jsonl");
        Fe01204DrivePolicy policy = new Fe01204DrivePolicy(
                true, false, "RemoteOps 文件中转",
                "/transfer/0123456789abcdef0123456789abcdef", true);
        Fe01204RedeemResult result = new Fe01204RedeemResult(
                "conn-redacted", "lease-redacted", "launch-redacted", "INITIAL_REDEEM",
                Instant.now().plusSeconds(60), "UPLOAD_ONLY", policy);
        GuacamoleConfiguration configuration = new GuacamoleConfiguration();
        policy.apply(configuration);
        Fe01204AuditStore store = new Fe01204AuditStore(auditPath);
        try {
            store.persistPolicySnapshot(result, configuration);
            store.persistPolicySnapshot(result, configuration);
        }
        finally {
            store.close();
        }
        String line = new String(java.nio.file.Files.readAllBytes(auditPath),
                StandardCharsets.UTF_8);
        Assert.assertEquals(1, countOccurrences(line, "\"event\":\"POLICY_SNAPSHOT\""));
        Assert.assertTrue(line.contains("\"policy\":\"UPLOAD_ONLY\""));
        Assert.assertTrue(line.contains("\"upload_enabled\":true"));
        Assert.assertTrue(line.contains("\"download_enabled\":false"));
        Assert.assertFalse(line.contains("lease-redacted"));
        Assert.assertFalse(line.contains("/transfer/"));
        Assert.assertFalse(line.contains("RemoteOps"));
        java.nio.file.Files.deleteIfExists(auditPath);
        java.nio.file.Files.deleteIfExists(directory);
    }

    @Test
    public void allFreshRedeemPoliciesReachFinalConfigurationWithoutForcingBoth()
            throws Exception {
        java.nio.file.Path directory = java.nio.file.Files.createTempDirectory(
                "fe01204-policy-matrix");
        java.nio.file.Path transferRoot = java.nio.file.Files.createDirectory(
                directory.resolve("transfer"));
        java.nio.file.Path auditPath = directory.resolve("audit.jsonl");
        Fe01204AuditStore store = new Fe01204AuditStore(auditPath);
        String[] policies = {"NO_FILE", "UPLOAD_ONLY", "DOWNLOAD_ONLY", "BOTH"};
        boolean[][] expected = {
                {false, false}, {true, false}, {false, true}, {true, true}
        };
        String audit;
        try {
            for (int index = 0; index < policies.length; index++) {
                String lease = "0000000000000000000000000000000" + index;
                java.nio.file.Files.createDirectory(transferRoot.resolve(lease));
                String response = "{\"connectionId\":\"connection\","
                        + "\"leaseId\":\"lease-" + index + "\","
                        + "\"launchReference\":\"launch-" + index + "\","
                        + "\"operation\":\"INITIAL_REDEEM\","
                        + "\"expiresAt\":\"2030-01-01T00:00:00Z\","
                        + "\"policy\":\"" + policies[index] + "\","
                        + "\"uploadEnabled\":" + expected[index][0] + ","
                        + "\"downloadEnabled\":" + expected[index][1] + ","
                        + "\"driveName\":\"RemoteOps 文件中转\","
                        + "\"drivePath\":\"/transfer/" + lease + "\","
                        + "\"createDrivePath\":true}";
                Fe01204RedeemResult result = Fe01204RedeemClient.parseResult(
                        response, transferRoot);
                GuacamoleConfiguration configuration = new GuacamoleConfiguration();
                configuration.setParameter("hostname", "target.invalid");
                result.getDrivePolicy().apply(configuration);
                Assert.assertEquals(policies[index], result.getPolicy());
                Assert.assertEquals(Boolean.toString(expected[index][0]),
                        Boolean.toString(result.getDrivePolicy().isUploadEnabled()));
                Assert.assertEquals(Boolean.toString(expected[index][1]),
                        Boolean.toString(result.getDrivePolicy().isDownloadEnabled()));
                Assert.assertEquals(Boolean.toString(expected[index][0]
                                || expected[index][1]), configuration.getParameter("enable-drive"));
                Assert.assertEquals(Boolean.toString(!expected[index][0]),
                        configuration.getParameter("disable-upload"));
                Assert.assertEquals(Boolean.toString(!expected[index][1]),
                        configuration.getParameter("disable-download"));
                Assert.assertEquals("true", configuration.getParameter("create-drive-path"));
                store.persistPolicySnapshot(result, configuration);
            }
        }
        finally {
            store.close();
        }
        audit = new String(java.nio.file.Files.readAllBytes(auditPath), StandardCharsets.UTF_8);
        Assert.assertEquals(4, countOccurrences(audit, "\"event\":\"POLICY_SNAPSHOT\""));
        Assert.assertFalse(audit.contains("/transfer/"));
        Assert.assertFalse(audit.contains("RemoteOps"));
        Assert.assertFalse(audit.contains("lease-0"));
        deleteTree(directory);
    }

    private static void deleteTree(java.nio.file.Path root) throws IOException {
        if (!java.nio.file.Files.exists(root))
            return;
        try (java.nio.file.DirectoryStream<java.nio.file.Path> children =
                java.nio.file.Files.newDirectoryStream(root)) {
            for (java.nio.file.Path child : children) {
                if (java.nio.file.Files.isDirectory(child))
                    deleteTree(child);
                else
                    java.nio.file.Files.deleteIfExists(child);
            }
        }
        java.nio.file.Files.deleteIfExists(root);
    }

    private static int countOccurrences(String value, String needle) {
        int count = 0;
        int offset = 0;
        while ((offset = value.indexOf(needle, offset)) >= 0) {
            count++;
            offset += needle.length();
        }
        return count;
    }

    private static Fe01204TransferEventBridge.EventContext context() {
        return new Fe01204TransferEventBridge.EventContext(
                "lease-redacted",
                "operator-redacted",
                "transfer-redacted",
                Fe01204TransferEventBridge.Direction.UPLOAD,
                "txt",
                DIGEST);
    }

    private static Credentials credentials() {
        final javax.servlet.http.Cookie[] cookies = new javax.servlet.http.Cookie[] {
            new javax.servlet.http.Cookie("remote_ops_guacamole_ticket", "ticket-redacted"),
            new javax.servlet.http.Cookie("remote_ops_browser_session", "session-redacted")
        };
        javax.servlet.http.HttpServletRequest request =
                (javax.servlet.http.HttpServletRequest) java.lang.reflect.Proxy.newProxyInstance(
                        Fe01204FileTransferPocTest.class.getClassLoader(),
                        new Class<?>[] {javax.servlet.http.HttpServletRequest.class},
                        (proxy, method, args) -> {
                            if ("getCookies".equals(method.getName()))
                                return cookies;
                            return null;
                        });
        return new Credentials("operator-redacted", null, new RequestDetails(request));
    }

    private static final class RecordingAuditStore extends Fe01204AuditStore {
        private final List<Fe01204TransferEventBridge.TransferEvent> events =
                new ArrayList<Fe01204TransferEventBridge.TransferEvent>();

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
        public void write(char[] chars, int offset, int length) throws GuacamoleException {
            // The handshake and protocol tests use writeInstruction.  Raw
            // writes are still accepted so this remains a real socket seam.
        }

        @Override
        public void write(char[] chars) throws GuacamoleException {
            write(chars, 0, chars.length);
        }

        @Override
        public void writeInstruction(GuacamoleInstruction instruction)
                throws GuacamoleException {
            writes.add(instruction);
        }
    }
}
