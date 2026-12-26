package org.apache.guacamole.remoteops;

import java.io.ByteArrayOutputStream;
import java.io.IOException;
import java.io.InputStream;
import java.io.OutputStream;
import java.net.HttpURLConnection;
import java.net.URL;
import java.nio.charset.StandardCharsets;
import java.time.Instant;
import java.util.ArrayList;
import java.util.Arrays;
import java.util.HashSet;
import java.util.Map;
import java.util.Set;
import java.util.UUID;
import java.util.concurrent.TimeUnit;
import javax.net.ssl.HttpsURLConnection;
import javax.net.ssl.SSLContext;

/** HTTPS client for the fixed internal extension endpoints. */
public final class HttpGatewayClient implements ExtensionGateway {

    private static final int MAX_RESPONSE_BYTES = 64 * 1024;
    private static final String TRANSFER_EVENTS = "/v1/extension/transfer-events";
    private final String baseUrl;
    private final String extensionKey;
    private final SSLContext sslContext;
    private final int timeoutMillis;

    public HttpGatewayClient(
            String baseUrl, String extensionKey, SSLContext sslContext, int timeoutMillis) {
        if (baseUrl == null || !baseUrl.startsWith("https://"))
            throw new IllegalArgumentException("Gateway URL must use HTTPS");
        this.baseUrl = stripTrailingSlash(baseUrl);
        try {
            URL parsed = new URL(this.baseUrl);
            if (parsed.getHost().trim().isEmpty()
                    || (parsed.getPath() != null && !parsed.getPath().isEmpty()
                        && !"/".equals(parsed.getPath()))
                    || parsed.getQuery() != null
                    || parsed.getRef() != null
                    || parsed.getUserInfo() != null) {
                throw new IllegalArgumentException("Gateway URL must be a fixed HTTPS origin");
            }
        }
        catch (IOException exception) {
            throw new IllegalArgumentException("Gateway URL is invalid", exception);
        }
        this.extensionKey = require(extensionKey, "extension key");
        if (sslContext == null)
            throw new IllegalArgumentException("SSL context is required");
        this.sslContext = sslContext;
        if (timeoutMillis <= 0)
            throw new IllegalArgumentException("timeout must be positive");
        this.timeoutMillis = timeoutMillis;
    }

    @Override
    public RedeemResult redeem(String ticket, String browserSession, String catalogDigest)
            throws Exception {
        String body = JsonCodec.object(
                "browser_ticket", require(ticket, "ticket"),
                "browser_session", require(browserSession, "browser session"),
                "catalog_digest", requireDigest(catalogDigest));
        Map<String, String> response = JsonCodec.parseScalarObject(
                postRaw("/v1/extension/redeem", body));
        boolean tracking = response.containsKey("collaboration_tracking")
                && booleanField(response, "collaboration_tracking");
        response.remove("collaboration_tracking");
        // The old extension also validates exact fields; a mixed rollout fails
        // closed both ways instead of opening a stale address from the catalog.
        requireExactKeys(response, "endpoint_contract", "connection_id", "lease_id", "launch_reference",
                "operation", "expires_at", "file_upload_enabled",
                "file_download_enabled", "file_transfer_label", "file_transfer_drive_name",
                "file_transfer_drive_path", "file_transfer_create_drive_path",
                "file_transfer_kill_switch_enabled");
        if (!"live-v1".equals(response.get("endpoint_contract")))
            throw new IllegalArgumentException("RDP endpoint contract mismatch");
        String operation = response.get("operation");
        if (!"INITIAL_REDEEM".equals(operation) && !"RECONNECT".equals(operation))
            throw new IllegalArgumentException("Gateway operation is invalid");
        Instant expiresAt = Instant.parse(response.get("expires_at"));
        if (!expiresAt.isAfter(Instant.now()))
            throw new IllegalArgumentException("Gateway launch has expired");
        boolean upload = booleanField(response, "file_upload_enabled");
        boolean download = booleanField(response, "file_download_enabled");
        boolean createPath = booleanField(response, "file_transfer_create_drive_path");
        boolean killSwitch = booleanField(response, "file_transfer_kill_switch_enabled");
        String drivePath = response.get("file_transfer_drive_path");
        LeaseDrivePolicy drivePolicy = new LeaseDrivePolicy(
                upload,
                download,
                require(response.get("file_transfer_drive_name"), "drive name"),
                drivePath,
                createPath);
        if (!drivePolicy.getPolicyName().equals(response.get("file_transfer_label")))
            throw new IllegalArgumentException("Gateway transfer policy is inconsistent");
        return new RedeemResult(
                response.get("connection_id"),
                UUID.fromString(response.get("lease_id")),
                response.get("launch_reference"),
                operation,
                expiresAt,
                drivePolicy,
                killSwitch,
                tracking);
    }

    @Override
    public String guestEndpoint(CookieClaims cookies, UUID leaseId, String connectionId,
            String catalogDigest, String launchReference) throws Exception {
        String nonce = UUID.randomUUID().toString();
        String body = JsonCodec.object(
                "request_id", nonce,
                "launch_reference", require(launchReference, "launch reference"),
                "browser_ticket", cookies.getTicket(),
                "browser_session", cookies.getBrowserSession(),
                "catalog_digest", requireDigest(catalogDigest),
                "lease_id", leaseId.toString(),
                "connection_id", connectionId);
        long started = System.nanoTime();
        Map<String, String> response = JsonCodec.parseObject(
                postOnceRaw("/v1/extension/guest-endpoint", body, 10000));
        requireExactKeys(response, "request_id", "lease_id", "connection_id",
                "mode", "hostname", "expires_at");
        if (!nonce.equals(response.get("request_id"))
                || !leaseId.toString().equals(response.get("lease_id"))
                || !connectionId.equals(response.get("connection_id"))
                || !Instant.parse(response.get("expires_at")).isAfter(Instant.now())
                || System.nanoTime() - started >= TimeUnit.SECONDS.toNanos(10))
            throw new IOException("Invalid endpoint decision");
        String host = response.get("hostname");
        if ("MANUAL".equals(response.get("mode")) && "".equals(host))
            return host;
        if (!"AUTO".equals(response.get("mode")) || !isGuestIPv4(host))
            throw new IOException("Invalid endpoint address");
        return host;
    }

    private static boolean isGuestIPv4(String host) {
        String[] parts = host.split("\\.", -1);
        if (parts.length != 4)
            return false;
        for (String part : parts) {
            if (!part.matches("0|[1-9][0-9]{0,2}") || Integer.parseInt(part) > 255)
                return false;
        }
        int first = Integer.parseInt(parts[0]);
        int second = Integer.parseInt(parts[1]);
        return first == 10 || (first == 172 && second >= 16 && second <= 31)
                || (first == 192 && second == 168);
    }

    @Override
    public String sessionStatus(String ticket, String browserSession) throws Exception {
        String body = JsonCodec.object(
                "browser_ticket", require(ticket, "ticket"),
                "browser_session", require(browserSession, "browser session"));
        Map<String, String> response = post("/v1/extension/session-status", body);
        requireExactKeys(response, "status");
        String status = response.get("status");
        if (!"ACTIVE".equals(status) && !"REVOKED".equals(status) && !"EXPIRED".equals(status))
            throw new IllegalArgumentException("Gateway session status is invalid");
        return status;
    }

    @Override
    public TransferStatus transferStatus(String ticket, String browserSession) throws Exception {
        String body = JsonCodec.object(
                "browser_ticket", require(ticket, "ticket"),
                "browser_session", require(browserSession, "browser session"));
        return readTransferStatus(body);
    }

    @Override
    public TransferStatus collaborationTransferStatus(CookieClaims cookies, UUID runtime,
            UUID transport) throws Exception {
        return readTransferStatus(JsonCodec.object(
                "browser_ticket", cookies.getTicket(),
                "browser_session", cookies.getBrowserSession(),
                "guacamole_session_id", transport.toString(),
                "collaboration_runtime_id", runtime.toString()));
    }

    private TransferStatus readTransferStatus(String body) throws Exception {
        Map<String, String> response = JsonCodec.parseScalarObjectWithIntegers(
                postRaw("/v1/extension/transfer-status", body));
        requireExactKeys(response, "contract_version", "scope", "kill_switch_enabled", "state_version",
                "lease_transfer_allowed", "lease_status", "reason_code", "observed_at");
        if (!"v1".equals(response.get("contract_version")))
            throw new IllegalArgumentException("Gateway transfer status version is invalid");
        boolean killSwitch = booleanField(response, "kill_switch_enabled");
        boolean leaseAllowed = booleanField(response, "lease_transfer_allowed");
        long stateVersion;
        try {
            stateVersion = Long.parseLong(require(response.get("state_version"), "state version"));
        }
        catch (NumberFormatException exception) {
            throw new IllegalArgumentException("Gateway transfer state version is invalid", exception);
        }
        if (stateVersion < 0)
            throw new IllegalArgumentException("Gateway transfer state version is invalid");
        String leaseStatus = require(response.get("lease_status"), "lease status");
        String reasonCode = require(response.get("reason_code"), "reason code");
        Instant observedAt = Instant.parse(require(response.get("observed_at"), "observed time"));
        return new TransferStatus(killSwitch, stateVersion, leaseAllowed,
                leaseStatus, reasonCode, observedAt,
                require(response.get("scope"), "transfer status scope"));
    }

    @Override
    public void sendEvent(
            String ticket,
            String browserSession,
            String eventType,
            UUID guacamoleSessionId,
            String disconnectReason) throws Exception {
        Map<String, String> response = post("/v1/extension/events", eventBody(
                ticket, browserSession, eventType, guacamoleSessionId, disconnectReason));
        requireExactKeys(response, "event_id", "status");
        UUID.fromString(response.get("event_id"));
        require(response.get("status"), "event status");
    }

    @Override
    public void sendTerminalDisconnect(
            String ticket,
            String browserSession,
            UUID guacamoleSessionId,
            String disconnectReason) throws ExtensionGateway.TerminalEventDeliveryException {
        String body;
        try {
            body = eventBody(ticket, browserSession, "disconnect", guacamoleSessionId,
                    disconnectReason);
        }
        catch (Exception exception) {
            throw ExtensionGateway.TerminalEventDeliveryException.permanent(exception);
        }
        try {
            Map<String, String> response = postOnce("/v1/extension/events", body);
            requireExactKeys(response, "event_id", "status");
            UUID.fromString(response.get("event_id"));
            require(response.get("status"), "event status");
        }
        catch (HttpStatusException exception) {
            if (exception.isRetryable())
                throw ExtensionGateway.TerminalEventDeliveryException.retryable(exception);
            throw ExtensionGateway.TerminalEventDeliveryException.permanent(exception);
        }
        catch (IOException exception) {
            throw ExtensionGateway.TerminalEventDeliveryException.retryable(exception);
        }
        catch (Exception exception) {
            throw ExtensionGateway.TerminalEventDeliveryException.permanent(exception);
        }
    }

    @Override
    public void sendTransferEvent(
            String ticket,
            String browserSession,
            String guacamoleSessionId,
            String transferId,
            String direction,
            String status,
            long byteCount,
            String extension,
            String reasonCode,
            String fileNameDigest) throws Exception {
        String body = transferBody(ticket, browserSession, guacamoleSessionId, transferId,
                direction, status, byteCount, extension, reasonCode, fileNameDigest, null);
        transferEventStatus(post(TRANSFER_EVENTS, body));
    }

    @Override
    public void sendCollaborationTransferEvent(CookieClaims cookies, UUID runtime, UUID transport,
            LeaseTransferEventBridge.EventContext context, LeaseTransferEventBridge.EventKind kind,
            long byteCount, String reasonCode) throws Exception {
        String body = transferBody(cookies.getTicket(), cookies.getBrowserSession(),
                transport.toString(), context.getTransferId(), context.getDirection().name(),
                kind.wireStatus(), byteCount, context.getExtension(), reasonCode,
                context.getFileNameDigest(), runtime);
        if (kind != LeaseTransferEventBridge.EventKind.START) {
            transferEventStatus(post(TRANSFER_EVENTS, body));
            return;
        }
        try {
            awaitTransferStart(body);
        }
        catch (IOException | IllegalArgumentException startFailure) {
            // A lost reply may leave a committed START that never forwarded.
            // Reconcile that exact transfer; Gateway rejects an unknown START.
            String failed = transferBody(cookies.getTicket(), cookies.getBrowserSession(),
                    transport.toString(), context.getTransferId(), context.getDirection().name(),
                    "FAILED", 0L, context.getExtension(), "TRANSFER_START_AUDIT_FAILED",
                    context.getFileNameDigest(), runtime);
            try {
                postOnceRaw(TRANSFER_EVENTS, failed, Math.min(700, timeoutMillis));
            }
            catch (IOException unavailable) {
                startFailure.addSuppressed(unavailable);
            }
            throw startFailure;
        }
    }

    private void awaitTransferStart(String body) throws Exception {
        // The Gateway outbox polls every second. A short fixed retry count
        // would commonly expire before even the first durable delivery.
        long deadline = System.nanoTime() + TimeUnit.SECONDS.toNanos(4);
        long remainingMillis = 4000;
        while (remainingMillis > 0) {
            try {
                int attemptTimeout = (int) Math.max(1,
                        Math.min(timeoutMillis, remainingMillis / 2));
                String status = transferEventStatus(JsonCodec.parseObject(
                        postOnceRaw(TRANSFER_EVENTS, body, attemptTimeout)));
                if ("DELIVERED".equals(status))
                    return;
                if (!("READY".equals(status) || "IN_FLIGHT".equals(status)
                        || "RETRYABLE".equals(status)))
                    throw new IllegalArgumentException("Gateway rejected transfer start audit");
            }
            catch (IOException failure) {
                if (failure instanceof HttpStatusException
                        && !((HttpStatusException) failure).isRetryable())
                    throw failure;
            }
            remainingMillis = TimeUnit.NANOSECONDS.toMillis(deadline - System.nanoTime());
            if (remainingMillis > 0) {
                try {
                    Thread.sleep(Math.min(200, remainingMillis));
                }
                catch (InterruptedException failure) {
                    Thread.currentThread().interrupt();
                    throw failure;
                }
                remainingMillis = TimeUnit.NANOSECONDS.toMillis(deadline - System.nanoTime());
            }
        }
        throw new IOException("Collaboration transfer start audit was not delivered");
    }

    private static String transferBody(String ticket, String browserSession, String guacamoleSessionId,
            String transferId, String direction, String status, long byteCount, String extension,
            String reasonCode, String fileNameDigest, UUID runtime) {
        if (byteCount < 0)
            throw new IllegalArgumentException("byte count cannot be negative");
        ArrayList<String> fields = new ArrayList<>(Arrays.asList(
                "browser_ticket", require(ticket, "ticket"),
                "browser_session", require(browserSession, "browser session"),
                "guacamole_session_id", require(guacamoleSessionId, "Guacamole session id"),
                "transfer_id", require(transferId, "transfer id"),
                "direction", require(direction, "direction"),
                "status", require(status, "status"),
                "byte_count", String.valueOf(byteCount),
                "extension", require(extension, "extension"),
                "reason_code", require(reasonCode, "reason code"),
                "file_name_digest", requireDigest(fileNameDigest)));
        if (runtime != null) {
            fields.add("collaboration_runtime_id");
            fields.add(runtime.toString());
        }
        return JsonCodec.object(fields.toArray(new String[0]));
    }

    private static String transferEventStatus(Map<String, String> response) {
        requireExactKeys(response, "event_id", "status");
        UUID.fromString(response.get("event_id"));
        return require(response.get("status"), "transfer event status");
    }

    private Map<String, String> post(String path, String body) throws Exception {
        Exception last = null;
        for (int attempt = 0; attempt < 3; attempt++) {
            try {
                return postOnce(path, body);
            }
            catch (HttpStatusException exception) {
                if (!exception.isRetryable() || attempt == 2)
                    throw exception;
                last = exception;
            }
            catch (IOException exception) {
                if (attempt == 2)
                    throw exception;
                last = exception;
            }
            try {
                Thread.sleep(50L * (attempt + 1));
            }
            catch (InterruptedException exception) {
                Thread.currentThread().interrupt();
                throw exception;
            }
        }
        throw last == null ? new IOException("Gateway request failed") : last;
    }

    private static String eventBody(
            String ticket,
            String browserSession,
            String eventType,
            UUID guacamoleSessionId,
            String disconnectReason) {
        return JsonCodec.object(
                "browser_ticket", require(ticket, "ticket"),
                "browser_session", require(browserSession, "browser session"),
                "event_type", require(eventType, "event type"),
                "guacamole_session_id", String.valueOf(guacamoleSessionId),
                "disconnect_reason", disconnectReason == null ? "" : disconnectReason);
    }

    private String postRaw(String path, String body) throws Exception {
        Exception last = null;
        for (int attempt = 0; attempt < 3; attempt++) {
            try {
                return postOnceRaw(path, body);
            }
            catch (HttpStatusException exception) {
                if (!exception.isRetryable() || attempt == 2)
                    throw exception;
                last = exception;
            }
            catch (IOException exception) {
                if (attempt == 2)
                    throw exception;
                last = exception;
            }
            try {
                Thread.sleep(50L * (attempt + 1));
            }
            catch (InterruptedException exception) {
                Thread.currentThread().interrupt();
                throw exception;
            }
        }
        throw last == null ? new IOException("Gateway request failed") : last;
    }

    @Override
    public CollaborationWire.Command collaborationPoll(UUID originalTunnel, UUID runtime)
            throws Exception {
        return CollaborationWire.Command.parse(collaborationRequest("poll", JsonCodec.object(
                "original_tunnel_id", originalTunnel.toString(),
                "runtime_id", runtime.toString())));
    }

    @Override
    public CollaborationWire.Command collaborationPoll(UUID originalTunnel, UUID runtime,
            String presence, long epoch, long remainingMillis) throws Exception {
        return CollaborationWire.Command.parse(collaborationRequest("poll", JsonCodec.object(
                "original_tunnel_id", originalTunnel.toString(),
                "runtime_id", runtime.toString(),
                "presence", presence,
                "presence_epoch", Long.toString(epoch),
                "owner_remaining_ms", Long.toString(remainingMillis))));
    }

    @Override
    public void collaborationReceipt(CollaborationWire.Receipt receipt) throws Exception {
        java.util.List<String> body = new java.util.ArrayList<>(Arrays.asList(
                "collaboration_id", receipt.collaborationId.toString(),
                "runtime_id", receipt.runtimeId.toString(),
                "epoch", Long.toString(receipt.epoch),
                "kind", receipt.kind,
                "transport_id", receipt.transportId.toString()));
        if (receipt.commandId != null)
            body.addAll(Arrays.asList("command_id", receipt.commandId.toString()));
        if (receipt.stopGeneration != null)
            body.addAll(Arrays.asList("stop_generation", receipt.stopGeneration.toString()));
        Map<String, String> result = collaborationRequest("receipt",
                JsonCodec.object(body.toArray(new String[0])));
        if (!booleanField(result, "acknowledged"))
            throw new IOException("Collaboration transport witness was rejected");
    }

    @Override
    public CollaborationWire.Grant collaborationRedeem(CookieClaims cookies,
            String catalogDigest) throws Exception {
        try {
            return CollaborationWire.Grant.parse(collaborationRequest("redeem", JsonCodec.object(
                    "browser_ticket", cookies.getTicket(),
                    "browser_session", cookies.getBrowserSession(),
                    "catalog_digest", requireDigest(catalogDigest))));
        }
        catch (HttpStatusException exception) {
            if (exception.status == 404)
                return null;
            throw exception;
        }
    }

    @Override
    public CollaborationWire.Authorization collaborationReserve(CollaborationWire.Grant grant,
            CookieClaims cookies) throws Exception {
        Map<String, String> result = collaborationRequest("reserve", JsonCodec.object(
                "collaboration_id", grant.collaborationId.toString(),
                "runtime_id", grant.runtimeId.toString(),
                "epoch", Long.toString(grant.epoch),
                "reservation_id", grant.reservationId.toString(),
                "browser_ticket", cookies.getTicket(),
                "browser_session", cookies.getBrowserSession()));
        if (!booleanField(result, "reserved"))
            throw new IOException("Collaboration reservation was rejected");
        return CollaborationWire.Authorization.parse(result);
    }

    @Override
    public void collaborationOrdinaryOpen(CookieClaims cookies, UUID runtime, UUID transport)
            throws Exception {
        Map<String, String> result = collaborationRequest("ordinary-open", JsonCodec.object(
                "browser_ticket", cookies.getTicket(),
                "browser_session", cookies.getBrowserSession(),
                "runtime_id", runtime.toString(),
                "transport_id", transport.toString()));
        if (!booleanField(result, "reserved"))
            throw new IOException("Original transport reservation was rejected");
    }

    @Override
    public void collaborationOrdinaryEnd(CookieClaims cookies, UUID runtime, UUID transport,
            String kind) throws Exception {
        Map<String, String> result = collaborationRequest("ordinary-end", JsonCodec.object(
                "browser_ticket", cookies.getTicket(),
                "browser_session", cookies.getBrowserSession(),
                "runtime_id", runtime.toString(),
                "transport_id", transport.toString(),
                "kind", kind));
        if (!booleanField(result, "acknowledged"))
            throw new IOException("Original transport witness was rejected");
    }

    private Map<String, String> collaborationRequest(String operation, String body)
            throws Exception {
        return JsonCodec.parseScalarObjectWithIntegers(
                postOnceRaw("/v1/extension/collaboration/" + operation, body));
    }

    private String postOnceRaw(String path, String body) throws Exception {
        return postOnceRaw(path, body, timeoutMillis);
    }

    private String postOnceRaw(String path, String body, int requestTimeout) throws IOException {
        URL url = new URL(baseUrl + path);
        HttpURLConnection rawConnection = (HttpURLConnection) url.openConnection();
        if (!(rawConnection instanceof HttpsURLConnection))
            throw new IOException("Gateway connection is not HTTPS");
        HttpsURLConnection connection = (HttpsURLConnection) rawConnection;
        connection.setSSLSocketFactory(sslContext.getSocketFactory());
        connection.setInstanceFollowRedirects(false);
        connection.setRequestMethod("POST");
        connection.setConnectTimeout(requestTimeout);
        connection.setReadTimeout(requestTimeout);
        connection.setDoOutput(true);
        connection.setRequestProperty("Accept", "application/json");
        connection.setRequestProperty("Content-Type", "application/json");
        connection.setRequestProperty("Cache-Control", "no-store");
        connection.setRequestProperty("X-Guacamole-Extension-Key", extensionKey);
        byte[] bytes = body.getBytes(StandardCharsets.UTF_8);
        try {
            OutputStream output = connection.getOutputStream();
            try {
                output.write(bytes);
            }
            finally {
                output.close();
            }
            int status = connection.getResponseCode();
            String response = readResponse(connection, status);
            if (status < 200 || status >= 300)
                throw new HttpStatusException(status);
            return response;
        }
        finally {
            connection.disconnect();
        }
    }

    private Map<String, String> postOnce(String path, String body) throws Exception {
        return JsonCodec.parseObject(postOnceRaw(path, body));
    }

    private static String readResponse(HttpURLConnection connection, int status)
            throws IOException {
        InputStream input = status >= 400 ? connection.getErrorStream() : connection.getInputStream();
        if (input == null)
            return "{}";
        try {
            ByteArrayOutputStream output = new ByteArrayOutputStream();
            byte[] buffer = new byte[4096];
            int total = 0;
            int read;
            while ((read = input.read(buffer)) != -1) {
                total += read;
                if (total > MAX_RESPONSE_BYTES)
                    throw new IOException("Gateway response is too large");
                output.write(buffer, 0, read);
            }
            return new String(output.toByteArray(), StandardCharsets.UTF_8);
        }
        finally {
            input.close();
        }
    }

    private static void requireExactKeys(Map<String, String> values, String... keys) {
        Set<String> expected = new HashSet<String>(Arrays.asList(keys));
        if (!values.keySet().equals(expected))
            throw new IllegalArgumentException("Gateway response envelope is invalid");
    }

    private static boolean booleanField(Map<String, String> values, String name) {
        String value = values.get(name);
        if (!"true".equals(value) && !"false".equals(value))
            throw new IllegalArgumentException("Gateway boolean field is invalid: " + name);
        return Boolean.parseBoolean(value);
    }

    private static String stripTrailingSlash(String value) {
        String normalized = value.trim();
        while (normalized.endsWith("/"))
            normalized = normalized.substring(0, normalized.length() - 1);
        return normalized;
    }

    private static String require(String value, String name) {
        if (value == null || value.trim().isEmpty())
            throw new IllegalArgumentException(name + " is required");
        return value;
    }

    private static String requireDigest(String value) {
        String digest = require(value, "catalog digest");
        if (!digest.matches("[0-9a-f]{64}"))
            throw new IllegalArgumentException("catalog digest is invalid");
        return digest;
    }

    static final class HttpStatusException extends IOException {
        private final int status;

        HttpStatusException(int status) {
            super("Gateway returned HTTP status " + status);
            this.status = status;
        }

        boolean isRetryable() {
            return status == 408 || status == 429 || status >= 500;
        }

        int statusCode() {
            return status;
        }
    }
}
