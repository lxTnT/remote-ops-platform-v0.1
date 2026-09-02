package org.apache.guacamole.remoteops;

import java.io.ByteArrayOutputStream;
import java.io.IOException;
import java.io.InputStream;
import java.lang.reflect.Proxy;
import java.nio.charset.StandardCharsets;
import java.util.ArrayList;
import java.util.List;
import java.util.UUID;
import java.util.concurrent.CountDownLatch;
import java.util.concurrent.Executors;
import java.util.concurrent.ScheduledExecutorService;
import java.util.concurrent.TimeUnit;
import org.apache.guacamole.GuacamoleException;
import org.apache.guacamole.io.GuacamoleReader;
import org.apache.guacamole.io.GuacamoleWriter;
import org.apache.guacamole.net.GuacamoleSocket;
import org.apache.guacamole.net.GuacamoleTunnel;
import org.apache.guacamole.net.RequestDetails;
import org.apache.guacamole.net.auth.AuthenticatedUser;
import org.apache.guacamole.net.auth.Credentials;
import org.apache.guacamole.net.event.TunnelCloseEvent;
import org.apache.guacamole.net.event.TunnelConnectEvent;
import org.junit.Assert;
import org.junit.Test;

/** Exercises the production listener boundary, including its real scheduler. */
public final class ProductionTunnelEventListenerTest {

    @Test
    public void connectStartsRevocationPollingAndCloseSendsDisconnect() throws Exception {
        ScheduledExecutorService executor = Executors.newScheduledThreadPool(1);
        try {
            RecordingGateway gateway = new RecordingGateway();
            RecordingTunnel tunnel = new RecordingTunnel();
            ProductionTunnelEventListener listener = new ProductionTunnelEventListener(
                    gateway,
                    "remote_ops_guacamole_ticket",
                    "remote_ops_browser_session",
                    executor,
                    1L);
            Credentials credentials = credentials();

            listener.handleEvent(new TunnelConnectEvent(null, credentials, tunnel));

            Assert.assertTrue("revocation poll did not call the tunnel boundary",
                    tunnel.closed.await(2, TimeUnit.SECONDS));
            Assert.assertTrue(gateway.statusChecks > 0);
            Assert.assertEquals(1, gateway.events.size());
            Assert.assertEquals("connect", gateway.events.get(0));

            listener.handleEvent(new TunnelCloseEvent(null, credentials, tunnel));

            Assert.assertEquals(2, gateway.events.size());
            Assert.assertEquals("disconnect", gateway.events.get(1));
        }
        finally {
            executor.shutdownNow();
        }
    }

    @Test
    public void immediateCloseAfterConnectStillPerformsOneStatusCheck() throws Exception {
        ScheduledExecutorService executor = Executors.newScheduledThreadPool(1);
        try {
            RecordingGateway gateway = new RecordingGateway("ACTIVE");
            RecordingTunnel tunnel = new RecordingTunnel();
            ProductionTunnelEventListener listener = new ProductionTunnelEventListener(
                    gateway,
                    "remote_ops_guacamole_ticket",
                    "remote_ops_browser_session",
                    executor,
                    60000L);
            Credentials credentials = credentials();

            listener.handleEvent(new TunnelConnectEvent(null, credentials, tunnel));
            listener.handleEvent(new TunnelCloseEvent(null, credentials, tunnel));

            Assert.assertEquals(
                    "a short-lived tunnel must still prove one status check",
                    1,
                    gateway.statusChecks);
        }
        finally {
            executor.shutdownNow();
        }
    }

    @Test
    public void closeRetriesRetryableDeliveryFailureBeforeAcceptingDisconnect() throws Exception {
        ScheduledExecutorService executor = Executors.newSingleThreadScheduledExecutor();
        try {
            RetryableFailureGateway gateway = new RetryableFailureGateway(2);
            ProductionTunnelEventListener listener = new ProductionTunnelEventListener(
                    gateway,
                    "remote_ops_guacamole_ticket",
                    "remote_ops_browser_session",
                    executor,
                    60000L);

            listener.handleEvent(new TunnelCloseEvent(null, credentials(), new RecordingTunnel()));

            Assert.assertEquals("a retryable close must be delivered after a bounded retry",
                    3,
                    gateway.sendEventAttempts);
            Assert.assertEquals(1, gateway.events.size());
            Assert.assertEquals("disconnect", gateway.events.get(0));
        }
        finally {
            executor.shutdownNow();
        }
    }

    @Test
    public void closeExhaustionFailsClosedAfterBoundedRetryAttempts() throws Exception {
        ScheduledExecutorService executor = Executors.newSingleThreadScheduledExecutor();
        try {
            RetryableFailureGateway gateway = new RetryableFailureGateway(Integer.MAX_VALUE);
            ProductionTunnelEventListener listener = new ProductionTunnelEventListener(
                    gateway,
                    "remote_ops_guacamole_ticket",
                    "remote_ops_browser_session",
                    executor,
                    60000L);

            try {
                listener.handleEvent(new TunnelCloseEvent(null, credentials(), new RecordingTunnel()));
                Assert.fail("an exhausted terminal event must fail closed");
            }
            catch (GuacamoleException expected) {
                // The listener must not invent local success after the retry budget is exhausted.
            }

            Assert.assertEquals(3, gateway.sendEventAttempts);
            Assert.assertTrue(gateway.events.isEmpty());
        }
        finally {
            executor.shutdownNow();
        }
    }

    @Test
    public void closeDoesNotRetryPermanentGatewayRejection() throws Exception {
        ScheduledExecutorService executor = Executors.newSingleThreadScheduledExecutor();
        try {
            PermanentFailureGateway gateway = new PermanentFailureGateway();
            ProductionTunnelEventListener listener = new ProductionTunnelEventListener(
                    gateway,
                    "remote_ops_guacamole_ticket",
                    "remote_ops_browser_session",
                    executor,
                    60000L);

            try {
                listener.handleEvent(new TunnelCloseEvent(null, credentials(), new RecordingTunnel()));
                Assert.fail("a permanent gateway rejection must fail closed");
            }
            catch (GuacamoleException expected) {
                // A security/domain rejection must not be hidden by a retry.
            }

            Assert.assertEquals(1, gateway.sendEventAttempts);
        }
        finally {
            executor.shutdownNow();
        }
    }

    @Test
    public void connectUsesAuthenticatedUserCredentialsWhenTunnelEventCredentialsAreEmpty()
            throws Exception {
        ScheduledExecutorService executor = Executors.newScheduledThreadPool(1);
        try {
            RecordingGateway gateway = new RecordingGateway("ACTIVE");
            RecordingTunnel tunnel = new RecordingTunnel();
            ProductionTunnelEventListener listener = new ProductionTunnelEventListener(
                    gateway,
                    "remote_ops_guacamole_ticket",
                    "remote_ops_browser_session",
                    executor,
                    60000L);
            Credentials authenticatedCredentials = credentials();
            AuthenticatedUser authenticatedUser = authenticatedUser(authenticatedCredentials);

            listener.handleEvent(new TunnelConnectEvent(
                    authenticatedUser, emptyCredentials(), tunnel));

            Assert.assertEquals(
                    "the listener must use the authenticated user context when the "
                            + "tunnel event has no browser cookies",
                    1,
                    gateway.statusChecks);
        }
        finally {
            executor.shutdownNow();
        }
    }

    @Test
    public void manifestDeclaresLoadableProductionListener() throws Exception {
        InputStream input = getClass().getClassLoader().getResourceAsStream("guac-manifest.json");
        Assert.assertNotNull("production extension manifest must be packaged", input);
        try {
            ByteArrayOutputStream bytes = new ByteArrayOutputStream();
            byte[] buffer = new byte[1024];
            int read;
            while ((read = input.read(buffer)) != -1)
                bytes.write(buffer, 0, read);
            String manifest = new String(bytes.toByteArray(), StandardCharsets.UTF_8);
            if (Boolean.getBoolean("remoteops.poc.profile")) {
                Assert.assertTrue(manifest.contains(
                        "org.apache.guacamole.remoteops.poc.Fe01204AuthenticationProvider"));
            }
            else {
                Assert.assertTrue(manifest.contains(
                        "org.apache.guacamole.remoteops.ProductionTunnelEventListener"));
                Assert.assertTrue(manifest.contains(
                        "org.apache.guacamole.remoteops.ProductionAuthenticationProvider"));
            }
        }
        finally {
            input.close();
        }
        Class<?> listenerClass = Class.forName(
                "org.apache.guacamole.remoteops.ProductionTunnelEventListener");
        Assert.assertTrue(org.apache.guacamole.net.event.listener.Listener.class
                .isAssignableFrom(listenerClass));
        Assert.assertNotNull(listenerClass.getConstructor());
    }

    private static Credentials credentials() {
        final javax.servlet.http.Cookie[] cookies = new javax.servlet.http.Cookie[] {
            new javax.servlet.http.Cookie("remote_ops_guacamole_ticket", "ticket-redacted"),
            new javax.servlet.http.Cookie("remote_ops_browser_session", "session-redacted")
        };
        javax.servlet.http.HttpServletRequest request =
                (javax.servlet.http.HttpServletRequest) Proxy.newProxyInstance(
                        ProductionTunnelEventListenerTest.class.getClassLoader(),
                        new Class<?>[] {javax.servlet.http.HttpServletRequest.class},
                        (proxy, method, args) -> {
                            if ("getCookies".equals(method.getName()))
                                return cookies;
                            if ("getHeaderNames".equals(method.getName())
                                    || "getParameterNames".equals(method.getName()))
                                return null;
                            if ("getRemoteAddr".equals(method.getName())
                                    || "getRemoteHost".equals(method.getName()))
                                return null;
                            if ("getSession".equals(method.getName()))
                                return null;
                            return null;
                        });
        RequestDetails details = new RequestDetails(request);
        return new Credentials("synthetic-user", null, details);
    }

    private static Credentials emptyCredentials() {
        javax.servlet.http.HttpServletRequest request =
                (javax.servlet.http.HttpServletRequest) Proxy.newProxyInstance(
                        ProductionTunnelEventListenerTest.class.getClassLoader(),
                        new Class<?>[] {javax.servlet.http.HttpServletRequest.class},
                        (proxy, method, args) -> null);
        return new Credentials(
                "synthetic-user",
                null,
                new RequestDetails(request));
    }

    private static AuthenticatedUser authenticatedUser(final Credentials credentials) {
        return (AuthenticatedUser) Proxy.newProxyInstance(
                ProductionTunnelEventListenerTest.class.getClassLoader(),
                new Class<?>[] {AuthenticatedUser.class},
                (proxy, method, args) -> {
                    if ("getCredentials".equals(method.getName()))
                        return credentials;
                    if ("getIdentifier".equals(method.getName()))
                        return "synthetic-user";
                    if ("getEffectiveUserGroups".equals(method.getName()))
                        return java.util.Collections.emptySet();
                    if ("isValid".equals(method.getName()))
                        return true;
                    return null;
                });
    }

    private static class RecordingGateway implements ExtensionGateway {
        protected final List<String> events = new ArrayList<String>();
        private final String status;
        private volatile int statusChecks;

        private RecordingGateway() {
            this("REVOKED");
        }

        private RecordingGateway(String status) {
            this.status = status;
        }

        @Override
        public RedeemResult redeem(String ticket, String browserSession, String catalogDigest) {
            return new RedeemResult(
                    "connection-redacted", UUID.randomUUID(), "launch-redacted",
                    "INITIAL_REDEEM", java.time.Instant.now().plusSeconds(60));
        }

        @Override
        public String sessionStatus(String ticket, String browserSession) {
            statusChecks++;
            return status;
        }

        @Override
        public synchronized void sendEvent(
                String ticket,
                String browserSession,
                String eventType,
                UUID guacamoleSessionId,
                String disconnectReason) throws Exception {
            events.add(eventType);
        }
    }

    private static final class RetryableFailureGateway extends RecordingGateway {
        private int failuresRemaining;
        private int sendEventAttempts;

        private RetryableFailureGateway(int failuresRemaining) {
            super("ACTIVE");
            this.failuresRemaining = failuresRemaining;
        }

        @Override
        public synchronized void sendEvent(
                String ticket,
                String browserSession,
                String eventType,
                UUID guacamoleSessionId,
                String disconnectReason) throws Exception {
            sendEventAttempts++;
            if (failuresRemaining > 0) {
                failuresRemaining--;
                throw new IOException("synthetic retryable delivery failure");
            }
            super.sendEvent(ticket, browserSession, eventType, guacamoleSessionId, disconnectReason);
        }
    }

    private static final class PermanentFailureGateway extends RecordingGateway {
        private int sendEventAttempts;

        private PermanentFailureGateway() {
            super("ACTIVE");
        }

        @Override
        public synchronized void sendEvent(
                String ticket,
                String browserSession,
                String eventType,
                UUID guacamoleSessionId,
                String disconnectReason) throws Exception {
            sendEventAttempts++;
            throw new HttpGatewayClient.HttpStatusException(409);
        }
    }

    private static final class RecordingTunnel implements GuacamoleTunnel {
        private final UUID uuid = UUID.randomUUID();
        private final CountDownLatch closed = new CountDownLatch(1);

        @Override
        public GuacamoleReader acquireReader() { return null; }

        @Override
        public void releaseReader() { }

        @Override
        public boolean hasQueuedReaderThreads() { return false; }

        @Override
        public GuacamoleWriter acquireWriter() { return null; }

        @Override
        public void releaseWriter() { }

        @Override
        public boolean hasQueuedWriterThreads() { return false; }

        @Override
        public UUID getUUID() { return uuid; }

        @Override
        public GuacamoleSocket getSocket() { return null; }

        @Override
        public void close() throws GuacamoleException { closed.countDown(); }

        @Override
        public boolean isOpen() { return closed.getCount() != 0; }
    }
}
