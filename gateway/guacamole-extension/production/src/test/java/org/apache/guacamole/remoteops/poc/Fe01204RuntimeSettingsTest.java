/* FE012-04 POC ONLY. */
package org.apache.guacamole.remoteops.poc;

import com.sun.net.httpserver.HttpsConfigurator;
import com.sun.net.httpserver.HttpsParameters;
import com.sun.net.httpserver.HttpsServer;
import java.io.ByteArrayOutputStream;
import java.io.IOException;
import java.net.InetSocketAddress;
import java.nio.charset.StandardCharsets;
import java.nio.file.Files;
import java.nio.file.Path;
import java.security.KeyPair;
import java.security.KeyPairGenerator;
import java.security.KeyStore;
import java.security.SecureRandom;
import java.security.cert.X509Certificate;
import java.time.Instant;
import java.util.Map;
import java.util.concurrent.atomic.AtomicInteger;
import java.util.concurrent.atomic.AtomicReference;
import javax.net.ssl.KeyManagerFactory;
import javax.net.ssl.SSLContext;
import javax.servlet.http.Cookie;
import sun.security.x509.AlgorithmId;
import sun.security.x509.CertificateAlgorithmId;
import sun.security.x509.CertificateSerialNumber;
import sun.security.x509.CertificateValidity;
import sun.security.x509.CertificateVersion;
import sun.security.x509.CertificateX509Key;
import sun.security.x509.X500Name;
import sun.security.x509.X509CertImpl;
import sun.security.x509.X509CertInfo;
import org.apache.guacamole.net.RequestDetails;
import org.apache.guacamole.net.auth.AuthenticatedUser;
import org.apache.guacamole.net.auth.Connection;
import org.apache.guacamole.net.auth.Credentials;
import org.apache.guacamole.net.auth.UserContext;
import org.apache.guacamole.protocol.GuacamoleConfiguration;
import org.junit.Assert;
import org.junit.After;
import org.junit.Test;

/** Tests the explicit no-argument provider runtime path and fail-closed setup. */
public final class Fe01204RuntimeSettingsTest {

    private static final String ROOT_PROPERTY = "remoteops.fe01204.poc.runtime.root";
    private static final String CATALOG_PROPERTY = "remoteops.fe01204.poc.catalog.path";
    private static final String AUDIT_PROPERTY = "remoteops.fe01204.poc.audit.path";
    private static final String TRANSFER_ROOT_PROPERTY =
            "remoteops.fe01204.poc.transfer.root";
    private static final String ENDPOINT_PROPERTY = "remoteops.fe01204.poc.redeem.endpoint";
    private static final String SECRET_PROPERTY = "remoteops.fe01204.poc.redeem.secret";
    private static final String ACTIVITY_SECRET_PROPERTY =
            "remoteops.fe01204.poc.activity.secret";
    private static final String CA_PROPERTY = "remoteops.fe01204.poc.redeem.ca";
    private static final String AUDIT_FAULT_GENERATION_PROPERTY =
            "remoteops.fe01204.poc.audit.fault.generation";

    @After
    public void resetGlobalAdmissionGate() {
        Fe01204TransferProtocol.setGlobalTransfersEnabled(true);
    }

    @Test
    public void providerExposesLifecycleForOwnedRuntimeResources() {
        Assert.assertTrue(AutoCloseable.class.isAssignableFrom(
                Fe01204AuthenticationProvider.class));
    }

    @Test
    public void noArgumentProviderLoadsCatalogAndResolvesThroughCompanionEndpoint()
            throws Exception {
        Path root = Files.createTempDirectory("fe01204-runtime");
        Path catalog = root.resolve("connection-catalog.properties");
        Files.write(catalog, ("connection.conn-01.protocol=rdp\n"
                + "connection.conn-01.parameter.hostname=target.invalid\n")
                .getBytes(StandardCharsets.UTF_8));
        Path transferRoot = root.resolve("transfer");
        Files.createDirectories(transferRoot.resolve(
                "0123456789abcdef0123456789abcdef"));
        final AtomicReference<String> authorization = new AtomicReference<String>();
        final AtomicReference<String> request = new AtomicReference<String>();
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
        HttpsServer server = HttpsServer.create(new InetSocketAddress("127.0.0.1", 0), 0);
        server.setHttpsConfigurator(new HttpsConfigurator(serverContext) {
            @Override
            public void configure(HttpsParameters parameters) {
                parameters.setSSLParameters(getSSLContext().getDefaultSSLParameters());
            }
        });
        server.createContext("/v1/extension/redeem", exchange -> {
            authorization.set(exchange.getRequestHeaders().getFirst("Authorization"));
            request.set(read(exchange.getRequestBody()));
            byte[] response = ("{\"connectionId\":\"conn-01\","
                    + "\"leaseId\":\"lease-redacted\","
                    + "\"launchReference\":\"launch-redacted\","
                    + "\"operation\":\"INITIAL_REDEEM\","
                    + "\"expiresAt\":\"" + Instant.now().plusSeconds(60) + "\","
                    + "\"policy\":\"UPLOAD_ONLY\","
                    + "\"uploadEnabled\":true,\"downloadEnabled\":false,"
                    + "\"driveName\":\"RemoteOps\","
                    + "\"drivePath\":\"/transfer/0123456789abcdef0123456789abcdef\","
                    + "\"createDrivePath\":true}")
                    .getBytes(StandardCharsets.UTF_8);
            exchange.getResponseHeaders().set("Content-Type", "application/json");
            exchange.sendResponseHeaders(200, response.length);
            exchange.getResponseBody().write(response);
            exchange.close();
        });
        server.start();
        Fe01204AuthenticationProvider provider = null;
        try {
            set(ROOT_PROPERTY, root.toString());
            set(CATALOG_PROPERTY, catalog.toString());
            set(AUDIT_PROPERTY, root.resolve("audit.jsonl").toString());
            set(TRANSFER_ROOT_PROPERTY, transferRoot.toString());
            set(ENDPOINT_PROPERTY, "https://localhost:" + server.getAddress().getPort()
                    + "/v1/extension/redeem");
            set(SECRET_PROPERTY, "poc-secret");
            set(ACTIVITY_SECRET_PROPERTY, "poc-activity-secret");
            set(CA_PROPERTY, ca.toString());

            provider = new Fe01204AuthenticationProvider();
            Map<String, GuacamoleConfiguration> configurations =
                    provider.getAuthorizedConfigurations(credentials());
            Assert.assertNotNull(configurations);
            Assert.assertEquals("target.invalid",
                    configurations.get("conn-01").getParameter("hostname"));
            AuthenticatedUser user = provider.authenticateUser(credentials());
            UserContext context = provider.getUserContext(user);
            Assert.assertTrue(context instanceof Fe01204UserContext);
            Assert.assertTrue(context.getConnectionDirectory().get("conn-01")
                    instanceof Fe01204Connection);
            GuacamoleConfiguration resolved = configurations.get("conn-01");
            Assert.assertEquals("true", resolved.getParameter("enable-drive"));
            Assert.assertEquals("false", resolved.getParameter("disable-upload"));
            Assert.assertEquals("true", resolved.getParameter("disable-download"));
            String audit = new String(Files.readAllBytes(root.resolve("audit.jsonl")),
                    StandardCharsets.UTF_8);
            Assert.assertEquals(1, countOccurrences(audit, "\"event\":\"POLICY_SNAPSHOT\""));
            Assert.assertTrue(audit.contains("\"policy\":\"UPLOAD_ONLY\""));
            Assert.assertFalse(audit.contains("lease-redacted"));
            Assert.assertFalse(audit.contains("/transfer/"));
            Assert.assertFalse(audit.contains("RemoteOps"));
            Assert.assertEquals("Bearer poc-secret", authorization.get());
            Assert.assertTrue(request.get().contains("ticket-redacted"));
            Assert.assertTrue(request.get().contains("session-redacted"));
        }
        finally {
            if (provider != null)
                provider.close();
            server.stop(0);
            clearAll();
            deleteTree(root);
        }
    }

    @Test
    public void companionHttpsRedeemReachesFinalConfigurationForEveryFreshPolicy()
            throws Exception {
        Path root = Files.createTempDirectory("fe01204-cross-layer");
        Path catalog = root.resolve("connection-catalog.properties");
        Files.write(catalog, "connection.conn-01.protocol=rdp\n"
                .concat("connection.conn-01.parameter.hostname=target.invalid\n")
                .getBytes(StandardCharsets.UTF_8));
        Path transferRoot = Files.createDirectory(root.resolve("transfer"));
        String[] policies = {"NO_FILE", "UPLOAD_ONLY", "DOWNLOAD_ONLY", "BOTH"};
        boolean[][] expected = {
                {false, false}, {true, false}, {false, true}, {true, true}
        };
        for (int index = 0; index < policies.length; index++)
            Files.createDirectory(transferRoot.resolve(opaqueLease(index)));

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
        final AtomicInteger requestCount = new AtomicInteger();
        final AtomicReference<String> requestBodies = new AtomicReference<String>();
        HttpsServer server = HttpsServer.create(new InetSocketAddress("127.0.0.1", 0), 0);
        server.setHttpsConfigurator(new HttpsConfigurator(serverContext) {
            @Override
            public void configure(HttpsParameters parameters) {
                parameters.setSSLParameters(getSSLContext().getDefaultSSLParameters());
            }
        });
        server.createContext("/v1/extension/redeem", exchange -> {
            int index = requestCount.getAndIncrement();
            requestBodies.set(read(exchange.getRequestBody()));
            if (index >= policies.length) {
                exchange.sendResponseHeaders(409, 0);
                exchange.close();
                return;
            }
            byte[] response = companionRedeemResponse(policies[index], expected[index][0],
                    expected[index][1], opaqueLease(index)).getBytes(StandardCharsets.UTF_8);
            exchange.getResponseHeaders().set("Content-Type", "application/json");
            exchange.sendResponseHeaders(200, response.length);
            exchange.getResponseBody().write(response);
            exchange.close();
        });
        server.start();
        Fe01204AuditStore store = null;
        try {
            set(ROOT_PROPERTY, root.toString());
            set(CATALOG_PROPERTY, catalog.toString());
            set(AUDIT_PROPERTY, root.resolve("audit.jsonl").toString());
            set(TRANSFER_ROOT_PROPERTY, transferRoot.toString());
            set(ENDPOINT_PROPERTY, "https://localhost:" + server.getAddress().getPort()
                    + "/v1/extension/redeem");
            set(SECRET_PROPERTY, "poc-secret");
            set(ACTIVITY_SECRET_PROPERTY, "poc-activity-secret");
            set(CA_PROPERTY, ca.toString());

            Fe01204RuntimeSettings settings = Fe01204RuntimeSettings.fromEnvironment();
            Fe01204RedeemClient client = new Fe01204RedeemClient(settings);
            store = new Fe01204AuditStore(settings.getAuditPath());
            for (int index = 0; index < policies.length; index++) {
                // This repository-owned HTTPS server is the reusable in-process
                // companion seam. It exercises the JSON/HTTPS boundary, but is
                // explicitly not evidence of the company companion runtime.
                Fe01204RedeemResult result = client.redeem(
                        "ticket-" + index, "session-" + index);
                GuacamoleConfiguration configuration = new GuacamoleConfiguration();
                configuration.setParameter("hostname", "target.invalid");
                result.getDrivePolicy().apply(configuration);
                Assert.assertEquals(policies[index], result.getPolicy());
                Assert.assertEquals(expected[index][0],
                        result.getDrivePolicy().isUploadEnabled());
                Assert.assertEquals(expected[index][1],
                        result.getDrivePolicy().isDownloadEnabled());
                Assert.assertEquals(Boolean.toString(expected[index][0]
                        || expected[index][1]), configuration.getParameter("enable-drive"));
                Assert.assertEquals(Boolean.toString(!expected[index][0]),
                        configuration.getParameter("disable-upload"));
                Assert.assertEquals(Boolean.toString(!expected[index][1]),
                        configuration.getParameter("disable-download"));
                Assert.assertEquals("RemoteOps 文件中转", configuration.getParameter("drive-name"));
                Assert.assertEquals("/transfer/" + opaqueLease(index),
                        configuration.getParameter("drive-path"));
                Assert.assertEquals("true", configuration.getParameter("create-drive-path"));
                store.persistPolicySnapshot(result, configuration);
            }
            Assert.assertEquals(policies.length, requestCount.get());
            Assert.assertTrue(requestBodies.get().contains("ticket-3"));
            Assert.assertTrue(requestBodies.get().contains("session-3"));
            String audit = new String(Files.readAllBytes(settings.getAuditPath()),
                    StandardCharsets.UTF_8);
            Assert.assertEquals(4, countOccurrences(audit, "\"event\":\"POLICY_SNAPSHOT\""));
            Assert.assertFalse(audit.contains("lease-"));
            Assert.assertFalse(audit.contains("/transfer/"));
            Assert.assertFalse(audit.contains("RemoteOps"));
        }
        finally {
            if (store != null)
                store.close();
            server.stop(0);
            clearAll();
            deleteTree(root);
        }
    }

    @Test
    public void missingRuntimeConfigurationInstantiatesButResolvesNothing() throws Exception {
        clearAll();
        Fe01204AuthenticationProvider provider = new Fe01204AuthenticationProvider();
        Assert.assertNotNull(provider);
        Assert.assertNull(provider.getAuthorizedConfigurations(credentials()));
    }

    @Test
    public void runtimeCatalogPathMustRemainInsideConfiguredRoot() throws Exception {
        Path root = Files.createTempDirectory("fe01204-runtime-root");
        try {
            set(ROOT_PROPERTY, root.toString());
            set(CATALOG_PROPERTY, root.resolve("..").resolve("outside.properties").toString());
            set(AUDIT_PROPERTY, root.resolve("audit.jsonl").toString());
            set(TRANSFER_ROOT_PROPERTY, root.toString());
            set(ENDPOINT_PROPERTY, "http://127.0.0.1/redeem");
            set(SECRET_PROPERTY, "poc-secret");
            set(ACTIVITY_SECRET_PROPERTY, "poc-activity-secret");
            set(CA_PROPERTY, root.resolve("ca.der").toString());
            try {
                Fe01204RuntimeSettings.fromEnvironment();
                Assert.fail("catalog path escape must fail closed");
            }
            catch (IOException expected) {
                Assert.assertTrue(expected.getMessage().contains("escapes"));
            }
        }
        finally {
            clearAll();
            deleteTree(root);
        }
    }

    @Test
    public void redeemEndpointRequiresHttpsFixedPathAndExplicitCa() throws Exception {
        Path root = Files.createTempDirectory("fe01204-endpoint");
        try {
            Path transfer = root.resolve("transfer");
            Files.createDirectories(transfer);
            Path catalog = root.resolve("catalog.properties");
            Files.write(catalog, "connection.c.protocol=rdp\nconnection.c.parameter.hostname=x\n"
                    .getBytes(StandardCharsets.UTF_8));
            Path audit = root.resolve("audit.jsonl");
            Path ca = root.resolve("ca.der");
            Files.write(ca, new byte[] {1});
            set(ROOT_PROPERTY, root.toString());
            set(CATALOG_PROPERTY, catalog.toString());
            set(AUDIT_PROPERTY, audit.toString());
            set(TRANSFER_ROOT_PROPERTY, transfer.toString());
            set(SECRET_PROPERTY, "secret");
            set(ACTIVITY_SECRET_PROPERTY, "activity-secret");
            set(CA_PROPERTY, ca.toString());
            set(ENDPOINT_PROPERTY, "http://127.0.0.1/v1/extension/redeem");
            assertSettingsRejected("HTTPS");
            set(ENDPOINT_PROPERTY, "https://127.0.0.1/redeem");
            assertSettingsRejected("fixed HTTPS origin");
            set(ENDPOINT_PROPERTY, "https://127.0.0.1/v1/extension/redeem?redirect=1");
            assertSettingsRejected("fixed HTTPS origin");
            set(ENDPOINT_PROPERTY, "https://user@127.0.0.1/v1/extension/redeem");
            assertSettingsRejected("fixed HTTPS origin");
            clear(CA_PROPERTY);
            set(ENDPOINT_PROPERTY, "https://127.0.0.1/v1/extension/redeem");
            assertSettingsRejected("POC redeem CA");
        }
        finally {
            clearAll();
            deleteTree(root);
        }
    }

    @Test
    public void redeemResponseIsBoundedAt64KiB() throws Exception {
        byte[] exact = new byte[Fe01204RedeemClient.MAX_RESPONSE_BYTES];
        Assert.assertEquals(exact.length,
                Fe01204RedeemClient.readUtf8Limited(new java.io.ByteArrayInputStream(exact))
                        .getBytes(StandardCharsets.UTF_8).length);
        byte[] oversized = new byte[Fe01204RedeemClient.MAX_RESPONSE_BYTES + 1];
        try {
            Fe01204RedeemClient.readUtf8Limited(new java.io.ByteArrayInputStream(oversized));
            Assert.fail("oversized redeem response must fail closed");
        }
        catch (IOException expected) {
            Assert.assertTrue(expected.getMessage().contains("too large"));
        }
    }

    private static Credentials credentials() {
        final Cookie[] cookies = new Cookie[] {
            new Cookie("remote_ops_guacamole_ticket", "ticket-redacted"),
            new Cookie("remote_ops_browser_session", "session-redacted")
        };
        javax.servlet.http.HttpServletRequest request =
                (javax.servlet.http.HttpServletRequest) java.lang.reflect.Proxy.newProxyInstance(
                        Fe01204RuntimeSettingsTest.class.getClassLoader(),
                        new Class<?>[] {javax.servlet.http.HttpServletRequest.class},
                        (proxy, method, args) -> {
                            if ("getCookies".equals(method.getName()))
                                return cookies;
                            return null;
                        });
        return new Credentials("operator-redacted", null, new RequestDetails(request));
    }

    private static String read(java.io.InputStream input) throws IOException {
        ByteArrayOutputStream output = new ByteArrayOutputStream();
        byte[] buffer = new byte[256];
        int count;
        while ((count = input.read(buffer)) != -1)
            output.write(buffer, 0, count);
        return new String(output.toByteArray(), StandardCharsets.UTF_8);
    }

    private static String opaqueLease(int index) {
        return String.format("%032x", index + 1);
    }

    private static String companionRedeemResponse(String policy, boolean upload,
            boolean download, String leaseDirectory) {
        return "{\"connectionId\":\"conn-01\","
                + "\"leaseId\":\"lease-" + leaseDirectory + "\","
                + "\"launchReference\":\"launch-" + leaseDirectory + "\","
                + "\"operation\":\"INITIAL_REDEEM\","
                + "\"expiresAt\":\"2030-01-01T00:00:00Z\","
                + "\"policy\":\"" + policy + "\","
                + "\"uploadEnabled\":" + upload + ","
                + "\"downloadEnabled\":" + download + ","
                + "\"driveName\":\"RemoteOps 文件中转\","
                + "\"drivePath\":\"/transfer/" + leaseDirectory + "\","
                + "\"createDrivePath\":true}";
    }

    private static void set(String key, String value) {
        System.setProperty(key, value);
    }

    private static void clear(String key) {
        System.clearProperty(key);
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

    private static void clearAll() {
        clear(ROOT_PROPERTY);
        clear(CATALOG_PROPERTY);
        clear(AUDIT_PROPERTY);
        clear(TRANSFER_ROOT_PROPERTY);
        clear(ENDPOINT_PROPERTY);
        clear(SECRET_PROPERTY);
        clear(ACTIVITY_SECRET_PROPERTY);
        clear(CA_PROPERTY);
        clear(AUDIT_FAULT_GENERATION_PROPERTY);
    }

    private static void deleteTree(Path root) throws IOException {
        if (!Files.exists(root))
            return;
        java.nio.file.DirectoryStream<Path> children = Files.newDirectoryStream(root);
        try {
            for (Path child : children) {
                if (Files.isDirectory(child))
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

    private static void assertSettingsRejected(String fragment) throws Exception {
        try {
            Fe01204RuntimeSettings.fromEnvironment();
            Assert.fail("invalid redeem settings must fail closed");
        }
        catch (IOException expected) {
            Assert.assertTrue(expected.getMessage().contains(fragment));
        }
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
        keyStore.setKeyEntry("poc", keyPair.getPrivate(),
                "changeit".toCharArray(),
                new java.security.cert.Certificate[] {certificate});
        return keyStore;
    }
}
