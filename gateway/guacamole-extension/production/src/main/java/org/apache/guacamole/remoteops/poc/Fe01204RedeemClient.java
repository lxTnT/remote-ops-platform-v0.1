/* FE012-04 POC ONLY. */
package org.apache.guacamole.remoteops.poc;

import java.io.ByteArrayOutputStream;
import java.io.IOException;
import java.io.InputStream;
import java.io.OutputStream;
import java.net.URLConnection;
import java.nio.charset.StandardCharsets;
import java.nio.file.Path;
import java.security.KeyStore;
import java.security.cert.Certificate;
import java.security.cert.CertificateFactory;
import java.time.Instant;
import java.util.Map;
import javax.net.ssl.HttpsURLConnection;
import javax.net.ssl.SSLContext;
import javax.net.ssl.TrustManagerFactory;

/**
 * Minimal server-to-server redeem client for the isolated POC companion
 * service. It accepts only opaque lease metadata and never serializes target
 * credentials into the browser response.
 */
public final class Fe01204RedeemClient implements Fe01204LeaseRedeemer {

    static final int MAX_RESPONSE_BYTES = 64 * 1024;

    private final Fe01204RuntimeSettings settings;

    public Fe01204RedeemClient(Fe01204RuntimeSettings settings) {
        if (settings == null)
            throw new IllegalArgumentException("runtime settings are required");
        this.settings = settings;
    }

    @Override
    public Fe01204RedeemResult redeem(String ticket, String browserSession) throws Exception {
        required(ticket, "ticket");
        required(browserSession, "browser session");
        URLConnection connection = settings.getRedeemEndpoint().openConnection();
        if (!(connection instanceof HttpsURLConnection))
            throw new IOException("POC redeem endpoint is not HTTPS");
        HttpsURLConnection https = (HttpsURLConnection) connection;
        https.setInstanceFollowRedirects(false);
        https.setRequestMethod("POST");
        https.setConnectTimeout(5000);
        https.setReadTimeout(5000);
        https.setDoOutput(true);
        https.setRequestProperty("Accept", "application/json");
        https.setRequestProperty("Content-Type", "application/json");
        https.setRequestProperty("Authorization", "Bearer " + settings.getRedeemSecret());
        https.setSSLSocketFactory(createSslContext(settings.getRedeemCaPath())
                .getSocketFactory());

        byte[] request = Fe01204JsonCodec.object(
                "ticket", ticket,
                "browserSession", browserSession).getBytes(StandardCharsets.UTF_8);
        try {
            OutputStream output = https.getOutputStream();
            try {
                output.write(request);
            }
            finally {
                output.close();
            }
            int status = https.getResponseCode();
            InputStream input = status >= 200 && status < 300
                    ? https.getInputStream() : https.getErrorStream();
            String response = input == null ? "" : readUtf8Limited(input);
            if (status < 200 || status >= 300)
                throw new IOException("POC redeem HTTPS status " + status);
            return parseResult(response, settings.getTransferRoot());
        }
        finally {
            https.disconnect();
        }
    }

    static Fe01204RedeemResult parseResult(String response, Path transferRoot)
            throws IOException {
        Map<String, Fe01204JsonCodec.JsonValue> typedFields;
        try {
            typedFields = Fe01204JsonCodec.parseTypedObject(response);
        }
        catch (IllegalArgumentException exception) {
            throw new IOException("POC redeem response is invalid JSON", exception);
        }
        String connectionId = required(firstString(typedFields, "connectionId", "connection_id"),
                "connection id");
        String leaseId = required(firstString(typedFields, "leaseId", "lease_id"), "lease id");
        String launchReference = required(firstString(typedFields,
                "launchReference", "launch_reference"),
                "launch reference");
        String operation = required(stringField(typedFields, "operation"), "operation");
        String expiresAt = required(firstString(typedFields, "expiresAt", "expires_at"),
                "expiry");
        String policy = required(stringField(typedFields, "policy"), "policy");
        String driveName = required(firstString(typedFields, "driveName", "drive_name"),
                "drive name");
        String drivePath = required(firstString(typedFields, "drivePath", "drive_path"),
                "drive path");
        boolean upload = booleanField(typedFields, "uploadEnabled", "upload_enabled");
        boolean download = booleanField(typedFields, "downloadEnabled", "download_enabled");
        boolean createPath = booleanField(typedFields, "createDrivePath", "create_drive_path");
        Fe01204TransferDirectoryGuard.validate(transferRoot, drivePath);
        try {
            return new Fe01204RedeemResult(connectionId, leaseId, launchReference, operation,
                    Instant.parse(expiresAt),
                    policy,
                    new Fe01204DrivePolicy(upload, download, driveName, drivePath, createPath));
        }
        catch (RuntimeException exception) {
            throw new IOException("POC redeem response is invalid", exception);
        }
    }

    /** Read a bounded UTF-8 response and fail closed before retaining excess bytes. */
    static String readUtf8Limited(InputStream input) throws IOException {
        if (input == null)
            return "";
        try {
            ByteArrayOutputStream output = new ByteArrayOutputStream();
            byte[] buffer = new byte[4096];
            int total = 0;
            int read;
            while ((read = input.read(buffer)) != -1) {
                if (read > MAX_RESPONSE_BYTES - total)
                    throw new IOException("POC redeem response is too large");
                total += read;
                output.write(buffer, 0, read);
            }
            return new String(output.toByteArray(), StandardCharsets.UTF_8);
        }
        finally {
            input.close();
        }
    }

    private static boolean booleanField(
            Map<String, Fe01204JsonCodec.JsonValue> fields, String... names)
            throws IOException {
        Fe01204JsonCodec.JsonValue value = firstValue(fields, names);
        if (value == null || !value.isBoolean())
            throw new IOException("POC redeem response boolean is invalid");
        return Boolean.parseBoolean(value.asText());
    }

    private static String stringField(
            Map<String, Fe01204JsonCodec.JsonValue> fields, String name) {
        return firstString(fields, name);
    }

    private static String firstString(
            Map<String, Fe01204JsonCodec.JsonValue> fields, String... names) {
        Fe01204JsonCodec.JsonValue value = firstValue(fields, names);
        return value != null && value.isString() ? value.asText() : null;
    }

    private static Fe01204JsonCodec.JsonValue firstValue(
            Map<String, Fe01204JsonCodec.JsonValue> fields, String... names) {
        for (String name : names) {
            Fe01204JsonCodec.JsonValue value = fields.get(name);
            if (value != null)
                return value;
        }
        return null;
    }

    private static String required(String value, String name) throws IOException {
        if (value == null || value.trim().isEmpty())
            throw new IOException(name + " is missing");
        rejectControls(value, name);
        return value;
    }

    private static void rejectControls(String value, String name) throws IOException {
        for (int index = 0; index < value.length(); index++) {
            if (Character.isISOControl(value.charAt(index)))
                throw new IOException(name + " contains a control character");
        }
    }

    static SSLContext createSslContext(Path caPath) throws Exception {
        if (caPath == null)
            throw new IOException("POC redeem CA is not configured");
        CertificateFactory factory = CertificateFactory.getInstance("X.509");
        Certificate certificate;
        try (InputStream input = java.nio.file.Files.newInputStream(caPath)) {
            certificate = factory.generateCertificate(input);
        }
        KeyStore store = KeyStore.getInstance(KeyStore.getDefaultType());
        store.load(null, null);
        store.setCertificateEntry("fe012-04-poc-ca", certificate);
        TrustManagerFactory trust = TrustManagerFactory.getInstance(
                TrustManagerFactory.getDefaultAlgorithm());
        trust.init(store);
        SSLContext context = SSLContext.getInstance("TLS");
        context.init(null, trust.getTrustManagers(), null);
        return context;
    }
}
