/* FE012-04 POC ONLY. */
package org.apache.guacamole.remoteops.poc;

import java.io.ByteArrayInputStream;
import java.nio.charset.StandardCharsets;
import java.util.ArrayList;
import java.util.List;
import java.util.Map;
import java.time.Instant;
import org.apache.guacamole.net.RequestDetails;
import org.apache.guacamole.net.auth.Credentials;
import org.apache.guacamole.remoteops.ConnectionCatalog;
import org.apache.guacamole.protocol.GuacamoleConfiguration;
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
    public void missingOrWatcherSourceFailsClosed() throws Exception {
        Fe01204TransferEventBridge.EventContext context = context();
        try {
            new Fe01204TransferEventBridge(null).start(context);
            Assert.fail("missing exact event source must fail closed");
        }
        catch (IllegalStateException expected) {
            Assert.assertEquals("EXACT_EVENT_SOURCE_UNAVAILABLE", expected.getMessage());
        }

        Fe01204TransferEventBridge.ExactEventSource watcher =
                new Fe01204TransferEventBridge.ExactEventSource() {
                    @Override
                    public boolean isExact() {
                        return false;
                    }

                    @Override
                    public void emit(Fe01204TransferEventBridge.TransferEvent event) {
                        Assert.fail("watcher approximation must not be called");
                    }
                };
        try {
            new Fe01204TransferEventBridge(watcher).complete(context, 1L);
            Assert.fail("watcher approximation must fail closed");
        }
        catch (IllegalStateException expected) {
            Assert.assertEquals("EXACT_EVENT_SOURCE_UNAVAILABLE", expected.getMessage());
        }
    }

    @Test
    public void exactSourceReceivesAllFourEventKindsWithoutRawFilename() throws Exception {
        final List<Fe01204TransferEventBridge.TransferEvent> events =
                new ArrayList<Fe01204TransferEventBridge.TransferEvent>();
        Fe01204TransferEventBridge.ExactEventSource source =
                new Fe01204TransferEventBridge.ExactEventSource() {
                    @Override
                    public boolean isExact() {
                        return true;
                    }

                    @Override
                    public void emit(Fe01204TransferEventBridge.TransferEvent event) {
                        events.add(event);
                    }
                };
        Fe01204TransferEventBridge bridge = new Fe01204TransferEventBridge(source);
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
}
