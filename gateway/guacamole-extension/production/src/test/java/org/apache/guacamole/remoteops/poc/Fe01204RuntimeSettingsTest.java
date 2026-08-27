/* FE012-04 POC ONLY. */
package org.apache.guacamole.remoteops.poc;

import com.sun.net.httpserver.HttpExchange;
import com.sun.net.httpserver.HttpServer;
import java.io.ByteArrayOutputStream;
import java.io.IOException;
import java.net.InetSocketAddress;
import java.nio.charset.StandardCharsets;
import java.nio.file.Files;
import java.nio.file.Path;
import java.time.Instant;
import java.util.Map;
import java.util.concurrent.atomic.AtomicReference;
import javax.servlet.http.Cookie;
import org.apache.guacamole.net.RequestDetails;
import org.apache.guacamole.net.auth.AuthenticatedUser;
import org.apache.guacamole.net.auth.Connection;
import org.apache.guacamole.net.auth.Credentials;
import org.apache.guacamole.net.auth.UserContext;
import org.apache.guacamole.protocol.GuacamoleConfiguration;
import org.junit.Assert;
import org.junit.Test;

/** Tests the explicit no-argument provider runtime path and fail-closed setup. */
public final class Fe01204RuntimeSettingsTest {

    private static final String ROOT_PROPERTY = "remoteops.fe01204.poc.runtime.root";
    private static final String CATALOG_PROPERTY = "remoteops.fe01204.poc.catalog.path";
    private static final String AUDIT_PROPERTY = "remoteops.fe01204.poc.audit.path";
    private static final String ENDPOINT_PROPERTY = "remoteops.fe01204.poc.redeem.endpoint";
    private static final String SECRET_PROPERTY = "remoteops.fe01204.poc.redeem.secret";
    private static final String CA_PROPERTY = "remoteops.fe01204.poc.redeem.ca";

    @Test
    public void noArgumentProviderLoadsCatalogAndResolvesThroughCompanionEndpoint()
            throws Exception {
        Path root = Files.createTempDirectory("fe01204-runtime");
        Path catalog = root.resolve("connection-catalog.properties");
        Files.write(catalog, ("connection.conn-01.protocol=rdp\n"
                + "connection.conn-01.parameter.hostname=target.invalid\n")
                .getBytes(StandardCharsets.UTF_8));
        final AtomicReference<String> authorization = new AtomicReference<String>();
        final AtomicReference<String> request = new AtomicReference<String>();
        HttpServer server = HttpServer.create(new InetSocketAddress("127.0.0.1", 0), 0);
        server.createContext("/redeem", exchange -> {
            authorization.set(exchange.getRequestHeaders().getFirst("Authorization"));
            request.set(read(exchange.getRequestBody()));
            byte[] response = ("{\"connectionId\":\"conn-01\","
                    + "\"leaseId\":\"lease-redacted\","
                    + "\"launchReference\":\"launch-redacted\","
                    + "\"operation\":\"INITIAL_REDEEM\","
                    + "\"expiresAt\":\"" + Instant.now().plusSeconds(60) + "\","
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
        try {
            set(ROOT_PROPERTY, root.toString());
            set(CATALOG_PROPERTY, catalog.toString());
            set(AUDIT_PROPERTY, root.resolve("audit.jsonl").toString());
            set(ENDPOINT_PROPERTY, "http://127.0.0.1:" + server.getAddress().getPort()
                    + "/redeem");
            set(SECRET_PROPERTY, "poc-secret");
            clear(CA_PROPERTY);

            Fe01204AuthenticationProvider provider = new Fe01204AuthenticationProvider();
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
            Assert.assertEquals("Bearer poc-secret", authorization.get());
            Assert.assertTrue(request.get().contains("ticket-redacted"));
            Assert.assertTrue(request.get().contains("session-redacted"));
        }
        finally {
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
            set(ENDPOINT_PROPERTY, "http://127.0.0.1/redeem");
            set(SECRET_PROPERTY, "poc-secret");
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

    private static void set(String key, String value) {
        System.setProperty(key, value);
    }

    private static void clear(String key) {
        System.clearProperty(key);
    }

    private static void clearAll() {
        clear(ROOT_PROPERTY);
        clear(CATALOG_PROPERTY);
        clear(AUDIT_PROPERTY);
        clear(ENDPOINT_PROPERTY);
        clear(SECRET_PROPERTY);
        clear(CA_PROPERTY);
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
}
