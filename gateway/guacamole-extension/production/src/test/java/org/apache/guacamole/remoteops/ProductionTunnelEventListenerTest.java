package org.apache.guacamole.remoteops;

import java.lang.reflect.Proxy;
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

    private static final class RecordingGateway implements ExtensionGateway {
        private final List<String> events = new ArrayList<String>();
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
                String disconnectReason) {
            events.add(eventType);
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
