package org.apache.guacamole.remoteops;

import java.io.IOException;
import java.io.InputStream;
import java.nio.charset.StandardCharsets;
import java.nio.file.Files;
import java.nio.file.Path;
import java.nio.file.Paths;
import java.security.KeyStore;
import java.security.SecureRandom;
import java.security.cert.Certificate;
import java.security.cert.CertificateFactory;
import java.util.Collection;
import javax.net.ssl.SSLContext;
import javax.net.ssl.TrustManagerFactory;

/** Runtime-only configuration loader; no company values are stored in source. */
final class RuntimeSettings {

    static final String DEFAULT_TICKET_COOKIE = "remote_ops_guacamole_ticket";
    static final String DEFAULT_SESSION_COOKIE = "remote_ops_browser_session";

    private final String ticketCookieName;
    private final String sessionCookieName;
    private final ExtensionGateway gateway;
    private final ConnectionCatalog catalog;
    private final int sessionStatusPollMillis;
    private final int transferStatusPollMillis;
    private final boolean collaborationEnabled;
    private final boolean hospitalAccessEnforced;

    private RuntimeSettings(
            String ticketCookieName,
            String sessionCookieName,
            ExtensionGateway gateway,
            ConnectionCatalog catalog,
            int sessionStatusPollMillis,
            int transferStatusPollMillis,
            boolean collaborationEnabled,
            boolean hospitalAccessEnforced) {
        this.ticketCookieName = ticketCookieName;
        this.sessionCookieName = sessionCookieName;
        this.gateway = gateway;
        this.catalog = catalog;
        this.sessionStatusPollMillis = sessionStatusPollMillis;
        this.transferStatusPollMillis = transferStatusPollMillis;
        this.collaborationEnabled = collaborationEnabled;
        this.hospitalAccessEnforced = hospitalAccessEnforced;
    }

    static RuntimeSettings load() throws Exception {
        String gatewayUrl = requiredEnv("REMOTE_OPS_GATEWAY_URL");
        String extensionKey = readSecret(requiredEnv("REMOTE_OPS_EXTENSION_KEY_FILE"));
        SSLContext sslContext = trustContext(Paths.get(requiredEnv("REMOTE_OPS_GATEWAY_CA_FILE")));
        ExtensionGateway gateway = new HttpGatewayClient(
                gatewayUrl,
                extensionKey,
                sslContext,
                integerEnv("REMOTE_OPS_GATEWAY_TIMEOUT_MILLIS", 5000));
        ConnectionCatalog catalog = ConnectionCatalog.from(
                Paths.get(requiredEnv("REMOTE_OPS_CONNECTION_CATALOG_FILE")))
                .withStore(AssetConnectionStore.fromEnvironment());
        return new RuntimeSettings(
                optionalEnv("REMOTE_OPS_TICKET_COOKIE_NAME", DEFAULT_TICKET_COOKIE),
                optionalEnv("REMOTE_OPS_SESSION_COOKIE_NAME", DEFAULT_SESSION_COOKIE),
                gateway,
                catalog,
                integerEnv("REMOTE_OPS_SESSION_STATUS_POLL_MILLIS", 2000),
                integerEnv("REMOTE_OPS_TRANSFER_STATUS_POLL_MILLIS", 2000),
                "true".equalsIgnoreCase(optionalEnv("REMOTE_OPS_COLLABORATION_ENABLED", "false")),
                hospitalAccessEnforced());
    }

    String getTicketCookieName() {
        return ticketCookieName;
    }

    String getSessionCookieName() {
        return sessionCookieName;
    }

    ExtensionGateway getGateway() {
        return gateway;
    }

    ConnectionCatalog getCatalog() {
        return catalog;
    }

    int getSessionStatusPollMillis() {
        return sessionStatusPollMillis;
    }

    int getTransferStatusPollMillis() {
        return transferStatusPollMillis;
    }

    boolean isCollaborationEnabled() {
        return collaborationEnabled;
    }

    boolean isHospitalAccessEnforced() {
        return hospitalAccessEnforced;
    }

    private static boolean hospitalAccessEnforced() {
        String value = optionalEnv("REMOTE_OPS_HOSPITAL_ACCESS_ENFORCED", "false");
        if (!"true".equals(value) && !"false".equals(value))
            throw new IllegalArgumentException("hospital access runtime setting must be true or false");
        return "true".equals(value);
    }

    private static String requiredEnv(String name) {
        String value = System.getenv(name);
        if (value == null || value.trim().isEmpty())
            throw new IllegalArgumentException("required runtime setting is missing");
        return value.trim();
    }

    private static String optionalEnv(String name, String fallback) {
        String value = System.getenv(name);
        return value == null || value.trim().isEmpty() ? fallback : value.trim();
    }

    private static int integerEnv(String name, int fallback) {
        String value = System.getenv(name);
        if (value == null || value.trim().isEmpty())
            return fallback;
        try {
            int parsed = Integer.parseInt(value.trim());
            if (parsed <= 0)
                throw new NumberFormatException();
            return parsed;
        }
        catch (NumberFormatException exception) {
            throw new IllegalArgumentException("runtime timeout is invalid");
        }
    }

    private static String readSecret(String path) throws IOException {
        String value = new String(Files.readAllBytes(Paths.get(path)), StandardCharsets.UTF_8)
                .trim();
        if (value.isEmpty())
            throw new IllegalArgumentException("runtime secret is empty");
        return value;
    }

    private static SSLContext trustContext(Path caPath) throws Exception {
        CertificateFactory factory = CertificateFactory.getInstance("X.509");
        KeyStore keyStore = KeyStore.getInstance(KeyStore.getDefaultType());
        keyStore.load(null, null);
        InputStream input = Files.newInputStream(caPath);
        try {
            Collection<? extends Certificate> certificates = factory.generateCertificates(input);
            if (certificates.isEmpty())
                throw new IllegalArgumentException("Gateway CA bundle is empty");
            int index = 0;
            for (Certificate certificate : certificates)
                keyStore.setCertificateEntry("remote-ops-gateway-ca-" + index++, certificate);
        }
        finally {
            input.close();
        }
        TrustManagerFactory trustManagers = TrustManagerFactory.getInstance(
                TrustManagerFactory.getDefaultAlgorithm());
        trustManagers.init(keyStore);
        SSLContext context = SSLContext.getInstance("TLS");
        context.init(null, trustManagers.getTrustManagers(), new SecureRandom());
        return context;
    }
}
