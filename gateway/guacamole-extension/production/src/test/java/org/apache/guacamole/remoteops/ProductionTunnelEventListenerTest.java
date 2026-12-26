package org.apache.guacamole.remoteops;

import com.sun.net.httpserver.HttpsConfigurator;
import com.sun.net.httpserver.HttpsParameters;
import com.sun.net.httpserver.HttpsServer;
import java.io.ByteArrayOutputStream;
import java.io.IOException;
import java.io.InputStream;
import java.lang.reflect.Proxy;
import java.net.InetAddress;
import java.net.InetSocketAddress;
import java.net.ServerSocket;
import java.net.Socket;
import java.nio.charset.StandardCharsets;
import java.security.KeyPair;
import java.security.KeyPairGenerator;
import java.security.KeyStore;
import java.security.SecureRandom;
import java.security.cert.X509Certificate;
import java.time.Instant;
import java.util.ArrayList;
import java.util.List;
import java.util.UUID;
import java.util.concurrent.CountDownLatch;
import java.util.concurrent.Executors;
import java.util.concurrent.ScheduledExecutorService;
import java.util.concurrent.TimeUnit;
import javax.net.ssl.KeyManagerFactory;
import javax.net.ssl.SSLContext;
import javax.net.ssl.TrustManager;
import javax.net.ssl.TrustManagerFactory;
import javax.net.ssl.X509TrustManager;
import org.apache.guacamole.GuacamoleException;
import org.apache.guacamole.io.GuacamoleReader;
import org.apache.guacamole.io.GuacamoleWriter;
import org.apache.guacamole.net.GuacamoleSocket;
import org.apache.guacamole.net.GuacamoleTunnel;
import org.apache.guacamole.net.InetGuacamoleSocket;
import org.apache.guacamole.net.RequestDetails;
import org.apache.guacamole.net.SimpleGuacamoleTunnel;
import org.apache.guacamole.net.DelegatingGuacamoleTunnel;
import org.apache.guacamole.net.auth.AuthenticatedUser;
import org.apache.guacamole.net.auth.Credentials;
import org.apache.guacamole.net.event.TunnelCloseEvent;
import org.apache.guacamole.net.event.TunnelConnectEvent;
import org.junit.Assert;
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

/** Exercises the production listener boundary, including its real scheduler. */
public final class ProductionTunnelEventListenerTest {

    @Test
    public void failedConnectDeliveryClosesPhysicalPeerWithoutInventingDisconnect() throws Exception {
        RecordingGateway gateway = new RecordingGateway() {
            @Override
            public void sendEvent(String ticket, String session, String type, UUID id, String reason)
                    throws Exception {
                events.add(type);
                throw new IOException("synthetic delivery failure");
            }
        };
        ProductionTunnelEventListener listener = new ProductionTunnelEventListener(
                gateway, "remote_ops_guacamole_ticket", "remote_ops_browser_session");
        InetAddress local = InetAddress.getLoopbackAddress();
        try (ServerSocket server = new ServerSocket(0, 1, local)) {
            GuacamoleTunnel tunnel = new SimpleGuacamoleTunnel(
                    new InetGuacamoleSocket(local.getHostAddress(), server.getLocalPort()));
            try (Socket peer = server.accept()) {
                peer.setSoTimeout(1500);
                Assert.assertThrows(GuacamoleException.class, () -> listener.handleEvent(
                        new TunnelConnectEvent(null, credentials(), tunnel)));
                Assert.assertEquals(-1, peer.getInputStream().read());
                Assert.assertEquals(java.util.Collections.singletonList("connect"), gateway.events);
                Assert.assertEquals(0, gateway.statusChecks);
            }
            finally {
                tunnel.close();
            }
        }
    }

    @Test
    public void missingContextClosesOnlyRejectedConnectAndPreservesRejection() throws Exception {
        RecordingGateway gateway = new RecordingGateway();
        ProductionTunnelEventListener listener = new ProductionTunnelEventListener(
                gateway, "remote_ops_guacamole_ticket", "remote_ops_browser_session");
        RecordingTunnel rejected = new RecordingTunnel();
        Assert.assertThrows(GuacamoleException.class, () -> listener.handleEvent(
                new TunnelConnectEvent(null, null, rejected)));
        Assert.assertFalse(rejected.isOpen());
        RecordingTunnel closing = new RecordingTunnel();
        Assert.assertThrows(GuacamoleException.class, () -> listener.handleEvent(
                new TunnelCloseEvent(null, null, closing)));
        Assert.assertTrue(closing.isOpen());
        Assert.assertTrue(gateway.events.isEmpty());
    }

    @Test
    public void cleanupErrorDoesNotReplaceRejectionOrCloseAnAcceptedTunnel() throws Exception {
        RecordingGateway gateway = new RecordingGateway("ACTIVE");
        ScheduledExecutorService executor = Executors.newSingleThreadScheduledExecutor();
        try {
            ProductionTunnelEventListener listener = new ProductionTunnelEventListener(
                    gateway, "remote_ops_guacamole_ticket", "remote_ops_browser_session", executor, 60000L);
            RecordingTunnel accepted = new RecordingTunnel();
            listener.handleEvent(new TunnelConnectEvent(null, credentials(), accepted));
            GuacamoleTunnel failing = new DelegatingGuacamoleTunnel(new RecordingTunnel()) {
                @Override
                public void close() throws GuacamoleException {
                    throw new GuacamoleException("synthetic cleanup failure");
                }
            };
            GuacamoleException rejected = Assert.assertThrows(GuacamoleException.class,
                    () -> listener.handleEvent(new TunnelConnectEvent(null, null, failing)));
            Assert.assertEquals("Tunnel event browser cookies are missing", rejected.getMessage());
            Assert.assertTrue(accepted.isOpen());
            Assert.assertEquals(java.util.Collections.singletonList("connect"), gateway.events);
            listener.handleEvent(new TunnelCloseEvent(null, credentials(), accepted));
        }
        finally {
            executor.shutdownNow();
        }
    }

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
    public void endpointDecisionIsFreshBoundAndNeverRetriedOrCoercedToManual() throws Exception {
        KeyPairGenerator generator = KeyPairGenerator.getInstance("RSA");
        generator.initialize(2048);
        KeyPair key = generator.generateKeyPair();
        X509Certificate certificate = selfSigned(key);
        KeyStore store = KeyStore.getInstance("JKS");
        store.load(null, null);
        store.setKeyEntry("server", key.getPrivate(), "testpass".toCharArray(),
                new java.security.cert.Certificate[] {certificate});
        KeyManagerFactory managers = KeyManagerFactory.getInstance(
                KeyManagerFactory.getDefaultAlgorithm());
        managers.init(store, "testpass".toCharArray());
        SSLContext context = SSLContext.getInstance("TLS");
        context.init(managers.getKeyManagers(), null, null);
        TrustManagerFactory trust = TrustManagerFactory.getInstance(
                TrustManagerFactory.getDefaultAlgorithm());
        trust.init(store);
        SSLContext clientContext = SSLContext.getInstance("TLS");
        clientContext.init(null, trust.getTrustManagers(), null);
        HttpsServer server = HttpsServer.create(new InetSocketAddress("127.0.0.1", 0), 0);
        server.setHttpsConfigurator(new HttpsConfigurator(context));
        java.util.concurrent.atomic.AtomicInteger calls = new java.util.concurrent.atomic.AtomicInteger();
        UUID lease = UUID.randomUUID();
        String digest = "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa";
        java.util.concurrent.atomic.AtomicInteger redeems = new java.util.concurrent.atomic.AtomicInteger();
        server.createContext("/v1/extension/redeem", exchange -> {
            int attempt = redeems.incrementAndGet();
            // Same strict transfer envelope as before dynamic addressing. Neither an
            // old Gateway nor an unknown endpoint contract may allow a catalog open.
            String contract = attempt == 1 ? "" : attempt == 2
                    ? "\"endpoint_contract\":\"static\"," : "\"endpoint_contract\":\"live-v1\",";
            String payload = "{" + contract
                    + "\"connection_id\":\"test\",\"lease_id\":\"" + lease + "\","
                    + "\"launch_reference\":\"synthetic-launch\",\"operation\":\"INITIAL_REDEEM\","
                    + "\"expires_at\":\"" + Instant.now().plusSeconds(60) + "\","
                    + "\"file_upload_enabled\":false,\"file_download_enabled\":false,"
                    + "\"file_transfer_label\":\"NO_FILE\",\"file_transfer_drive_name\":\"RemoteOps-Files\","
                    + "\"file_transfer_drive_path\":null,\"file_transfer_create_drive_path\":true,"
                    + "\"file_transfer_kill_switch_enabled\":false}";
            byte[] reply = payload.getBytes(StandardCharsets.UTF_8);
            exchange.sendResponseHeaders(200, reply.length);
            exchange.getResponseBody().write(reply);
            exchange.close();
        });
        server.createContext("/v1/extension/guest-endpoint", exchange -> {
            ByteArrayOutputStream bytes = new ByteArrayOutputStream();
            int next;
            while ((next = exchange.getRequestBody().read()) != -1)
                bytes.write(next);
            java.util.Map<String, String> request = JsonCodec.parseObject(
                    new String(bytes.toByteArray(), StandardCharsets.UTF_8));
            if (!"synthetic-key".equals(exchange.getRequestHeaders().getFirst("X-Guacamole-Extension-Key"))
                    || !"synthetic-launch".equals(request.get("launch_reference"))
                    || !lease.toString().equals(request.get("lease_id"))
                    || !digest.equals(request.get("catalog_digest")) || request.containsKey("hostname")) {
                exchange.sendResponseHeaders(401, -1);
                exchange.close();
                return;
            }
            int n = calls.incrementAndGet();
            String host = n == 2 || n == 4 ? "" : n == 5 ? "169.254.1.2" : "172.22.41.11";
            byte[] answer = JsonCodec.object(
                    "request_id", n == 3 ? UUID.randomUUID().toString() : request.get("request_id"),
                    "lease_id", lease.toString(), "connection_id", request.get("connection_id"),
                    "mode", n == 2 || n == 6 ? "MANUAL" : "AUTO", "hostname", host,
                    "expires_at", Instant.now().plusSeconds(n == 7 ? -60 : 60).toString()
            ).getBytes(StandardCharsets.UTF_8);
            exchange.sendResponseHeaders(n == 8 ? 503 : 200, answer.length);
            exchange.getResponseBody().write(answer);
            exchange.close();
        });
        server.start();
        try {
            HttpGatewayClient gateway = new HttpGatewayClient(
                    "https://localhost:" + server.getAddress().getPort(),
                    "synthetic-key", clientContext, 1000);
            for (int i = 0; i < 2; i++)
                Assert.assertThrows(IllegalArgumentException.class,
                        () -> gateway.redeem("opaque-ticket", "opaque-session", digest));
            Assert.assertEquals("test", gateway.redeem(
                    "opaque-ticket", "opaque-session", digest).getConnectionId());
            Assert.assertEquals(3, redeems.get());
            CookieClaims cookies = CookieClaims.fromCredentials(credentials(),
                    RuntimeSettings.DEFAULT_TICKET_COOKIE, RuntimeSettings.DEFAULT_SESSION_COOKIE);
            Assert.assertEquals("172.22.41.11", gateway.guestEndpoint(
                    cookies, lease, "test", digest, "synthetic-launch"));
            Assert.assertEquals("", gateway.guestEndpoint(
                    cookies, lease, "test", digest, "synthetic-launch"));
            for (int i = 3; i <= 8; ++i)
                Assert.assertThrows(IOException.class,
                        () -> gateway.guestEndpoint(cookies, lease, "test", digest, "synthetic-launch"));
            Assert.assertEquals(8, calls.get());
        }
        finally {
            server.stop(0);
        }
    }

    @Test
    public void sendTransferEventUsesBoundedRetryAndStableBusinessId() throws Exception {
        final java.util.concurrent.atomic.AtomicInteger attempts =
                new java.util.concurrent.atomic.AtomicInteger();
        final java.util.concurrent.atomic.AtomicInteger terminalStatus =
                new java.util.concurrent.atomic.AtomicInteger(-1);
        final java.util.concurrent.atomic.AtomicInteger transferAttempts =
                new java.util.concurrent.atomic.AtomicInteger();
        final java.util.concurrent.atomic.AtomicBoolean transferAlwaysFail =
                new java.util.concurrent.atomic.AtomicBoolean();
        final List<String> transferBodies = new ArrayList<String>();
        final List<String> collaborationBodies = new ArrayList<>();
        final java.util.concurrent.atomic.AtomicLong collaborationStarted =
                new java.util.concurrent.atomic.AtomicLong();
        final java.util.concurrent.atomic.AtomicBoolean holdStart =
                new java.util.concurrent.atomic.AtomicBoolean();
        KeyPairGenerator keyPairGenerator = KeyPairGenerator.getInstance("RSA");
        keyPairGenerator.initialize(2048, new SecureRandom());
        KeyPair keyPair = keyPairGenerator.generateKeyPair();
        X509Certificate certificate = selfSigned(keyPair);
        KeyStore keyStore = KeyStore.getInstance("JKS");
        keyStore.load(null, null);
        keyStore.setKeyEntry(
                "test",
                keyPair.getPrivate(),
                "changeit".toCharArray(),
                new java.security.cert.Certificate[] {certificate});
        KeyManagerFactory keyManagers = KeyManagerFactory.getInstance(
                KeyManagerFactory.getDefaultAlgorithm());
        keyManagers.init(keyStore, "changeit".toCharArray());
        SSLContext serverContext = SSLContext.getInstance("TLS");
        serverContext.init(keyManagers.getKeyManagers(), null, new SecureRandom());

        TrustManager[] trustAll = new TrustManager[] {new X509TrustManager() {
            @Override
            public X509Certificate[] getAcceptedIssuers() {
                return new X509Certificate[0];
            }

            @Override
            public void checkClientTrusted(X509Certificate[] chain, String authType) {
                // Test-only loopback server.
            }

            @Override
            public void checkServerTrusted(X509Certificate[] chain, String authType) {
                // Test-only loopback server.
            }
        }};
        SSLContext clientContext = SSLContext.getInstance("TLS");
        clientContext.init(null, trustAll, new SecureRandom());
        HttpsServer server = HttpsServer.create(new InetSocketAddress("127.0.0.1", 0), 0);
        server.setHttpsConfigurator(new HttpsConfigurator(serverContext) {
            @Override
            public void configure(HttpsParameters parameters) {
                parameters.setSSLParameters(getSSLContext().getDefaultSSLParameters());
            }
        });
        server.createContext("/v1/extension/events", exchange -> {
            int attempt = attempts.incrementAndGet();
            int forcedStatus = terminalStatus.get();
            int status = forcedStatus >= 0 ? forcedStatus : (attempt < 3 ? 503 : 200);
            byte[] response = (status >= 300
                    ? "{}"
                    : "{\"event_id\":\"00000000-0000-0000-0000-000000000001\","
                            + "\"status\":\"ACCEPTED\"}")
                    .getBytes(StandardCharsets.UTF_8);
            exchange.sendResponseHeaders(status, response.length);
            exchange.getResponseBody().write(response);
            exchange.close();
        });
        server.createContext("/v1/extension/transfer-events", exchange -> {
            ByteArrayOutputStream requestBody = new ByteArrayOutputStream();
            byte[] buffer = new byte[1024];
            int read;
            while ((read = exchange.getRequestBody().read(buffer)) != -1)
                requestBody.write(buffer, 0, read);
            String request = new String(requestBody.toByteArray(), StandardCharsets.UTF_8);
            if (request.contains("collaboration_runtime_id")) {
                collaborationBodies.add(request);
                long now = System.nanoTime();
                long first = collaborationStarted.getAndUpdate(value -> value == 0 ? now : value);
                if (first == 0) {
                    exchange.sendResponseHeaders(503, -1);
                }
                else {
                    boolean delivered = request.contains("\"FAILED\"")
                            || (!holdStart.get() && now - first >= TimeUnit.SECONDS.toNanos(1));
                    byte[] response = ("{\"event_id\":\"00000000-0000-0000-0000-000000000003\","
                            + "\"status\":\"" + (delivered ? "DELIVERED" : "READY") + "\"}")
                            .getBytes(StandardCharsets.UTF_8);
                    exchange.sendResponseHeaders(200, response.length);
                    exchange.getResponseBody().write(response);
                }
                exchange.close();
                return;
            }
            int attempt = transferAttempts.incrementAndGet();
            transferBodies.add(request);
            int status = transferAlwaysFail.get() || attempt < 3 ? 503 : 200;
            byte[] response = (status >= 300
                    ? "{}"
                    : "{\"event_id\":\"00000000-0000-0000-0000-000000000003\","
                            + "\"status\":\"ACCEPTED\"}")
                    .getBytes(StandardCharsets.UTF_8);
            exchange.sendResponseHeaders(status, response.length);
            exchange.getResponseBody().write(response);
            exchange.close();
        });
        server.start();
        try {
            HttpGatewayClient client = new HttpGatewayClient(
                    "https://localhost:" + server.getAddress().getPort(),
                    "extension-key",
                    clientContext,
                    1000);
            client.sendEvent(
                    "ticket",
                    "session",
                    "connect",
                    UUID.fromString("00000000-0000-0000-0000-000000000002"),
                    null);
            Assert.assertEquals(
                    "connect must retain the HTTP client's bounded retry", 3, attempts.get());
            String transferId = "00000000-0000-4000-8000-000000000004";
            client.sendTransferEvent(
                    "ticket",
                    "session",
                    "guacamole-session",
                    transferId,
                    "UPLOAD",
                    "STARTED",
                    0L,
                    "txt",
                    "TRANSFER_STARTED",
                    "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa");
            Assert.assertEquals("transfer events must retain one business ID across retries",
                    3, transferAttempts.get());
            Assert.assertEquals(3, transferBodies.size());
            Assert.assertEquals(transferBodies.get(0), transferBodies.get(1));
            Assert.assertEquals(transferBodies.get(1), transferBodies.get(2));
            Assert.assertTrue(transferBodies.get(0).contains(transferId));
            transferAlwaysFail.set(true);
            String exhaustedTransferId = "00000000-0000-4000-8000-000000000005";
            try {
                client.sendTransferEvent(
                        "ticket",
                        "session",
                        "guacamole-session",
                        exhaustedTransferId,
                        "UPLOAD",
                        "COMPLETED",
                        2L,
                        "txt",
                        "TRANSFER_COMPLETED",
                        "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa");
                Assert.fail("retryable transfer failure must remain fail-closed");
            }
            catch (HttpGatewayClient.HttpStatusException expected) {
                // The bounded retry is exhausted for this transfer only.
            }
            Assert.assertEquals("transfer retry must stop at the fixed budget", 6,
                    transferAttempts.get());
            Assert.assertEquals(6, transferBodies.size());
            Assert.assertEquals(transferBodies.get(3), transferBodies.get(4));
            Assert.assertEquals(transferBodies.get(4), transferBodies.get(5));
            Assert.assertTrue(transferBodies.get(3).contains(exhaustedTransferId));
            Assert.assertFalse(transferBodies.get(3).contains(transferId));

            CookieClaims cookies = CookieClaims.fromCredentials(
                    credentials(), RuntimeSettings.DEFAULT_TICKET_COOKIE,
                    RuntimeSettings.DEFAULT_SESSION_COOKIE);
            UUID runtime = UUID.randomUUID();
            UUID transport = UUID.randomUUID();
            LeaseTransferEventBridge.EventContext scoped = new LeaseTransferEventBridge.EventContext(
                    "synthetic-lease", "synthetic-actor", UUID.randomUUID().toString(),
                    LeaseTransferEventBridge.Direction.DOWNLOAD, "txt",
                    "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa");
            client.sendCollaborationTransferEvent(cookies, runtime, transport, scoped,
                    LeaseTransferEventBridge.EventKind.START, 0L, "TRANSFER_STARTED");
            Assert.assertTrue(collaborationBodies.size() > 3);
            String firstStart = collaborationBodies.get(0);
            Assert.assertTrue(collaborationBodies.stream().allMatch(firstStart::equals));
            Assert.assertTrue(firstStart.contains(runtime.toString()));
            Assert.assertTrue(firstStart.contains(transport.toString()));
            Assert.assertFalse(firstStart.contains(scoped.getOperatorId()));

            holdStart.set(true);
            collaborationBodies.clear();
            Assert.assertThrows(java.io.IOException.class, () ->
                    client.sendCollaborationTransferEvent(cookies, runtime, transport, scoped,
                            LeaseTransferEventBridge.EventKind.START, 0L, "TRANSFER_STARTED"));
            Assert.assertTrue(collaborationBodies.size() > 3);
            String failed = collaborationBodies.get(collaborationBodies.size() - 1);
            Assert.assertEquals(firstStart.replace("\"STARTED\"", "\"FAILED\"")
                    .replace("TRANSFER_STARTED", "TRANSFER_START_AUDIT_FAILED"), failed);

            terminalStatus.set(503);
            try {
                client.sendTerminalDisconnect(
                        "ticket",
                        "session",
                        UUID.fromString("00000000-0000-0000-0000-000000000002"),
                        "unknown");
                Assert.fail("retryable terminal failure must be typed");
            }
            catch (ExtensionGateway.TerminalEventDeliveryException expected) {
                Assert.assertTrue(expected.isRetryable());
            }
            Assert.assertEquals("terminal disconnect must be one HTTP attempt", 4, attempts.get());

            terminalStatus.set(409);
            try {
                client.sendTerminalDisconnect(
                        "ticket",
                        "session",
                        UUID.fromString("00000000-0000-0000-0000-000000000002"),
                        "unknown");
                Assert.fail("permanent terminal failure must be typed");
            }
            catch (ExtensionGateway.TerminalEventDeliveryException expected) {
                Assert.assertFalse(expected.isRetryable());
            }
            Assert.assertEquals("permanent terminal failure must not retry", 5, attempts.get());
        }
        finally {
            server.stop(0);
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
                new CertificateValidity(
                        new java.util.Date(now - 60000L),
                        new java.util.Date(now + 300000L)));
        info.set(X509CertInfo.KEY, new CertificateX509Key(keyPair.getPublic()));
        info.set(X509CertInfo.ALGORITHM_ID,
                new CertificateAlgorithmId(AlgorithmId.get("SHA256withRSA")));
        X509CertImpl certificate = new X509CertImpl(info);
        certificate.sign(keyPair.getPrivate(), "SHA256withRSA");
        return certificate;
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
        public synchronized void sendTerminalDisconnect(
                String ticket,
                String browserSession,
                UUID guacamoleSessionId,
                String disconnectReason)
                throws ExtensionGateway.TerminalEventDeliveryException {
            sendEventAttempts++;
            throw ExtensionGateway.TerminalEventDeliveryException.permanent(
                    new IOException("synthetic permanent rejection"));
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
