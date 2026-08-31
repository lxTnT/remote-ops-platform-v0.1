/* FE012-04 POC ONLY. */
package org.apache.guacamole.remoteops.poc;

import java.io.IOException;
import java.net.MalformedURLException;
import java.net.URL;
import java.nio.file.Files;
import java.nio.file.LinkOption;
import java.nio.file.Path;
import java.nio.file.Paths;

/**
 * Explicit, isolated inputs for the non-production POC runtime.
 *
 * <p>The provider never falls back to a catalog, endpoint, or audit file
 * owned by the formal deployment.  Missing or invalid settings make the
 * provider unavailable (fail closed).  Existing files are resolved through
 * their real parent so a symlink cannot escape the configured POC root.</p>
 */
public final class Fe01204RuntimeSettings {

    private static final String RUNTIME_ROOT_PROPERTY =
            "remoteops.fe01204.poc.runtime.root";
    private static final String CATALOG_PROPERTY =
            "remoteops.fe01204.poc.catalog.path";
    private static final String AUDIT_PROPERTY =
            "remoteops.fe01204.poc.audit.path";
    private static final String TRANSFER_ROOT_PROPERTY =
            "remoteops.fe01204.poc.transfer.root";
    private static final String ENDPOINT_PROPERTY =
            "remoteops.fe01204.poc.redeem.endpoint";
    private static final String SECRET_PROPERTY =
            "remoteops.fe01204.poc.redeem.secret";
    private static final String ACTIVITY_SECRET_PROPERTY =
            "remoteops.fe01204.poc.activity.secret";
    private static final String CA_PROPERTY =
            "remoteops.fe01204.poc.redeem.ca";
    private static final String STATUS_ENDPOINT_PROPERTY =
            "remoteops.fe01204.poc.status.endpoint";
    private static final String POLL_MILLIS_PROPERTY =
            "remoteops.fe01204.poc.status.poll.millis";
    private static final String AUDIT_FAULT_GENERATION_PROPERTY =
            "remoteops.fe01204.poc.audit.fault.generation";

    private final Path runtimeRoot;
    private final Path catalogPath;
    private final Path auditPath;
    private final Path transferRoot;
    private final URL redeemEndpoint;
    private final String redeemSecret;
    private final String activitySecret;
    private final Path redeemCaPath;
    private final URL statusEndpoint;
    private final long statusPollMillis;
    private final Path auditFaultGenerationPath;

    private Fe01204RuntimeSettings(Path runtimeRoot, Path catalogPath, Path auditPath,
            Path transferRoot, URL redeemEndpoint, String redeemSecret, Path redeemCaPath,
            URL statusEndpoint, long statusPollMillis, String activitySecret,
            Path auditFaultGenerationPath) {
        this.runtimeRoot = runtimeRoot;
        this.catalogPath = catalogPath;
        this.auditPath = auditPath;
        this.transferRoot = transferRoot;
        this.redeemEndpoint = redeemEndpoint;
        this.redeemSecret = redeemSecret;
        this.activitySecret = activitySecret;
        this.redeemCaPath = redeemCaPath;
        this.statusEndpoint = statusEndpoint;
        this.statusPollMillis = statusPollMillis;
        this.auditFaultGenerationPath = auditFaultGenerationPath;
    }

    /** Load only from explicit JVM properties or environment variables. */
    public static Fe01204RuntimeSettings fromEnvironment() throws IOException {
        String rootValue = setting(RUNTIME_ROOT_PROPERTY, "REMOTE_OPS_FE01204_POC_RUNTIME_ROOT");
        String catalogValue = setting(CATALOG_PROPERTY, "REMOTE_OPS_FE01204_POC_CATALOG_PATH");
        String auditValue = setting(AUDIT_PROPERTY, "REMOTE_OPS_FE01204_POC_AUDIT_PATH");
        String transferRootValue = setting(TRANSFER_ROOT_PROPERTY,
                "REMOTE_OPS_FE01204_POC_TRANSFER_ROOT");
        String endpointValue = setting(ENDPOINT_PROPERTY,
                "REMOTE_OPS_FE01204_POC_REDEEM_ENDPOINT");
        String secret = setting(SECRET_PROPERTY, "REMOTE_OPS_FE01204_POC_REDEEM_SECRET");
        String activitySecret = setting(ACTIVITY_SECRET_PROPERTY,
                "REMOTE_OPS_FE01204_POC_ACTIVITY_SECRET");
        String caValue = setting(CA_PROPERTY, "REMOTE_OPS_FE01204_POC_REDEEM_CA");
        String statusValue = setting(STATUS_ENDPOINT_PROPERTY,
                "REMOTE_OPS_FE01204_POC_STATUS_ENDPOINT");
        String pollValue = setting(POLL_MILLIS_PROPERTY,
                "REMOTE_OPS_FE01204_POC_STATUS_POLL_MILLIS");
        String auditFaultValue = setting(AUDIT_FAULT_GENERATION_PROPERTY,
                "REMOTE_OPS_FE01204_POC_AUDIT_FAULT_GENERATION");

        String rootRequired = required(rootValue, "POC runtime root");
        Path root = realDirectory(Paths.get(rootRequired), "POC runtime root");
        Path catalog = containedPath(root, required(catalogValue, "POC catalog path"),
                "POC catalog path");
        Path audit = containedPath(root, required(auditValue, "POC audit path"),
                "POC audit path");
        Path transferRoot = containedExistingDirectory(root,
                required(transferRootValue, "POC transfer root"), "POC transfer root");

        URL endpoint = httpsEndpoint(required(endpointValue, "POC redeem endpoint"),
                "/v1/extension/redeem", "POC redeem endpoint");
        URL status = statusValue == null || statusValue.trim().isEmpty()
                ? new URL(endpoint.getProtocol(), endpoint.getHost(), endpoint.getPort(),
                        "/v1/status")
                : httpsEndpoint(required(statusValue, "POC status endpoint"),
                        "/v1/status", "POC status endpoint");
        if (!endpoint.getHost().equalsIgnoreCase(status.getHost())
                || effectivePort(endpoint) != effectivePort(status))
            throw new IOException("POC status endpoint must share the redeem origin");

        long pollMillis = parsePollMillis(pollValue);

        Path auditFaultGeneration = null;
        if (auditFaultValue != null && !auditFaultValue.trim().isEmpty())
            auditFaultGeneration = containedPath(root,
                    required(auditFaultValue, "POC audit fault generation"),
                    "POC audit fault generation");

        String requiredSecret = required(secret, "POC redeem secret");
        rejectControls(requiredSecret, "POC redeem secret");
        String requiredActivitySecret = required(activitySecret, "POC activity secret");
        rejectControls(requiredActivitySecret, "POC activity secret");

        Path ca = containedExistingPath(root, required(caValue, "POC redeem CA"),
                "POC redeem CA");
        return new Fe01204RuntimeSettings(root, catalog, audit, transferRoot, endpoint,
                requiredSecret, ca, status, pollMillis, requiredActivitySecret,
                auditFaultGeneration);
    }

    public Path getRuntimeRoot() {
        return runtimeRoot;
    }

    public Path getCatalogPath() {
        return catalogPath;
    }

    public Path getAuditPath() {
        return auditPath;
    }

    /** Existing, non-symlink directory containing the opaque lease folders. */
    public Path getTransferRoot() {
        return transferRoot;
    }

    public URL getRedeemEndpoint() {
        return redeemEndpoint;
    }

    public String getRedeemSecret() {
        return redeemSecret;
    }

    /** Secret available only to the same-JVM extension activity reporter. */
    public String getActivitySecret() {
        return activitySecret;
    }

    public Path getRedeemCaPath() {
        return redeemCaPath;
    }

    public URL getStatusEndpoint() {
        return statusEndpoint;
    }

    public long getStatusPollMillis() {
        return statusPollMillis;
    }

    /** Optional read-only POC audit-fault generation marker. */
    public Path getAuditFaultGenerationPath() {
        return auditFaultGenerationPath;
    }

    private static String setting(String property, String environment) {
        String value = System.getProperty(property);
        if (value == null || value.trim().isEmpty())
            value = System.getenv(environment);
        return value;
    }

    private static String required(String value, String name) throws IOException {
        if (value == null || value.trim().isEmpty())
            throw new IOException(name + " is not configured");
        rejectControls(value, name);
        return value.trim();
    }

    private static URL httpsEndpoint(String value, String path, String name)
            throws IOException {
        URL endpoint;
        try {
            endpoint = new URL(value);
        }
        catch (MalformedURLException exception) {
            throw new IOException(name + " is invalid", exception);
        }
        if (!"https".equalsIgnoreCase(endpoint.getProtocol()))
            throw new IOException(name + " must use HTTPS");
        if (endpoint.getHost() == null || endpoint.getHost().trim().isEmpty()
                || endpoint.getUserInfo() != null || endpoint.getQuery() != null
                || endpoint.getRef() != null || !path.equals(endpoint.getPath()))
            throw new IOException(name + " must use the fixed HTTPS origin");
        return endpoint;
    }

    private static int effectivePort(URL endpoint) {
        return endpoint.getPort() < 0 ? endpoint.getDefaultPort() : endpoint.getPort();
    }

    private static long parsePollMillis(String value) throws IOException {
        if (value == null || value.trim().isEmpty())
            return 1000L;
        try {
            long parsed = Long.parseLong(value.trim());
            if (parsed < 250L || parsed > 30000L)
                throw new NumberFormatException();
            return parsed;
        }
        catch (NumberFormatException exception) {
            throw new IOException("POC status poll interval must be 250..30000 ms", exception);
        }
    }

    private static Path realDirectory(Path value, String name) throws IOException {
        if (value.isAbsolute() == false)
            value = value.toAbsolutePath();
        if (!Files.isDirectory(value, LinkOption.NOFOLLOW_LINKS))
            throw new IOException(name + " is not an existing directory");
        Path real = value.toRealPath();
        if (!value.equals(real))
            throw new IOException(name + " must not contain symlinks");
        return real;
    }

    private static Path containedPath(Path root, String value, String name) throws IOException {
        Path requested = Paths.get(value);
        if (!requested.isAbsolute())
            requested = root.resolve(requested);
        requested = requested.toAbsolutePath().normalize();
        if (!requested.startsWith(root))
            throw new IOException(name + " escapes the POC runtime root");

        Path parent = requested.getParent();
        if (parent == null)
            throw new IOException(name + " has no parent");
        if (!Files.isDirectory(parent, LinkOption.NOFOLLOW_LINKS))
            throw new IOException(name + " parent is not an existing directory");
        Path realParent = parent.toRealPath();
        if (!realParent.equals(parent) || !realParent.startsWith(root))
            throw new IOException(name + " symlink escapes the POC runtime root");
        if (Files.isSymbolicLink(requested)
                || (Files.exists(requested)
                    && !requested.toRealPath().startsWith(root)))
            throw new IOException(name + " symlink escapes the POC runtime root");
        return requested;
    }

    private static Path containedExistingPath(Path root, String value, String name)
            throws IOException {
        Path path = containedPath(root, value, name);
        if (!Files.isRegularFile(path, LinkOption.NOFOLLOW_LINKS)
                || !Files.isReadable(path))
            throw new IOException(name + " is not a readable file");
        Path real = path.toRealPath();
        if (!real.equals(path))
            throw new IOException(name + " must not contain symlinks");
        return real;
    }

    private static Path containedExistingDirectory(Path root, String value, String name)
            throws IOException {
        Path path = containedPath(root, value, name);
        if (!Files.isDirectory(path, LinkOption.NOFOLLOW_LINKS))
            throw new IOException(name + " is not an existing directory");
        Path real = path.toRealPath();
        if (!real.equals(path) || !real.startsWith(root))
            throw new IOException(name + " symlink escapes the POC runtime root");
        return real;
    }

    private static void rejectControls(String value, String name) throws IOException {
        for (int index = 0; index < value.length(); index++) {
            if (Character.isISOControl(value.charAt(index)))
                throw new IOException(name + " contains a control character");
        }
    }
}
