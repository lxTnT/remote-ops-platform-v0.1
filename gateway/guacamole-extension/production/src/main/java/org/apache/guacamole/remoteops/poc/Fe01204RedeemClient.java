/* FE012-04 POC ONLY. */
package org.apache.guacamole.remoteops.poc;

import java.io.ByteArrayOutputStream;
import java.io.IOException;
import java.io.InputStream;
import java.io.OutputStream;
import java.net.HttpURLConnection;
import java.net.URLConnection;
import java.security.KeyStore;
import java.security.cert.Certificate;
import java.security.cert.CertificateFactory;
import java.time.Instant;
import java.util.LinkedHashMap;
import java.util.Map;
import javax.net.ssl.HttpsURLConnection;
import javax.net.ssl.SSLContext;
import javax.net.ssl.TrustManagerFactory;

/**
 * Minimal server-to-server redeem client for the isolated POC companion
 * service.  It accepts only opaque lease metadata and never serializes target
 * credentials into the browser response.
 */
public final class Fe01204RedeemClient implements Fe01204LeaseRedeemer {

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
        if (!(connection instanceof HttpURLConnection))
            throw new IOException("POC redeem endpoint is not HTTP");
        HttpURLConnection http = (HttpURLConnection) connection;
        http.setInstanceFollowRedirects(false);
        http.setRequestMethod("POST");
        http.setConnectTimeout(5000);
        http.setReadTimeout(5000);
        http.setDoOutput(true);
        http.setRequestProperty("Accept", "application/json");
        http.setRequestProperty("Content-Type", "application/json");
        http.setRequestProperty("Authorization", "Bearer " + settings.getRedeemSecret());
        if (http instanceof HttpsURLConnection && settings.getRedeemCaPath() != null)
            ((HttpsURLConnection) http).setSSLSocketFactory(createSslContext(
                    settings.getRedeemCaPath()).getSocketFactory());

        byte[] request = jsonObject(
                "ticket", ticket,
                "browserSession", browserSession).getBytes("UTF-8");
        OutputStream output = http.getOutputStream();
        try {
            output.write(request);
        }
        finally {
            output.close();
        }
        int status = http.getResponseCode();
        InputStream input = status >= 200 && status < 300
                ? http.getInputStream() : http.getErrorStream();
        String response = input == null ? "" : readUtf8(input);
        if (status < 200 || status >= 300)
            throw new IOException("POC redeem HTTP status " + status);
        return parseResult(response);
    }

    private static Fe01204RedeemResult parseResult(String response) throws IOException {
        Map<String, String> fields = parseFlatObject(response);
        String connectionId = required(first(fields, "connectionId", "connection_id"),
                "connection id");
        String leaseId = required(first(fields, "leaseId", "lease_id"), "lease id");
        String launchReference = required(first(fields, "launchReference", "launch_reference"),
                "launch reference");
        String operation = required(fields.get("operation"), "operation");
        String expiresAt = required(first(fields, "expiresAt", "expires_at"), "expiry");
        String driveName = required(first(fields, "driveName", "drive_name"), "drive name");
        String drivePath = required(first(fields, "drivePath", "drive_path"), "drive path");
        boolean upload = booleanField(fields, "uploadEnabled", "upload_enabled");
        boolean download = booleanField(fields, "downloadEnabled", "download_enabled");
        boolean createPath = booleanField(fields, "createDrivePath", "create_drive_path");
        try {
            return new Fe01204RedeemResult(connectionId, leaseId, launchReference, operation,
                    Instant.parse(expiresAt),
                    new Fe01204DrivePolicy(upload, download, driveName, drivePath, createPath));
        }
        catch (RuntimeException exception) {
            throw new IOException("POC redeem response is invalid", exception);
        }
    }

    private static boolean booleanField(Map<String, String> fields, String... names)
            throws IOException {
        String value = first(fields, names);
        if (value == null || !("true".equalsIgnoreCase(value)
                || "false".equalsIgnoreCase(value)))
            throw new IOException("POC redeem response boolean is invalid");
        return Boolean.parseBoolean(value);
    }

    private static String first(Map<String, String> fields, String... names) {
        for (String name : names) {
            String value = fields.get(name);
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

    private static String jsonObject(String... fields) {
        if ((fields.length & 1) != 0)
            throw new IllegalArgumentException("JSON fields must be pairs");
        StringBuilder result = new StringBuilder("{");
        for (int index = 0; index < fields.length; index += 2) {
            if (index > 0)
                result.append(',');
            result.append(jsonString(fields[index])).append(':')
                    .append(jsonString(fields[index + 1]));
        }
        return result.append('}').toString();
    }

    private static String jsonString(String value) {
        StringBuilder result = new StringBuilder("\"");
        for (int index = 0; index < value.length(); index++) {
            char character = value.charAt(index);
            switch (character) {
                case '"': result.append("\\\""); break;
                case '\\': result.append("\\\\"); break;
                case '\b': result.append("\\b"); break;
                case '\f': result.append("\\f"); break;
                case '\n': result.append("\\n"); break;
                case '\r': result.append("\\r"); break;
                case '\t': result.append("\\t"); break;
                default:
                    if (character < 0x20)
                        result.append(String.format("\\u%04x", (int) character));
                    else
                        result.append(character);
            }
        }
        return result.append('"').toString();
    }

    private static Map<String, String> parseFlatObject(String json) throws IOException {
        if (json == null)
            throw new IOException("POC redeem response is null");
        Cursor cursor = new Cursor(json);
        Map<String, String> values = new LinkedHashMap<String, String>();
        cursor.skipWhitespace();
        cursor.expect('{');
        cursor.skipWhitespace();
        if (cursor.peek('}')) {
            cursor.advance();
            cursor.finish();
            return values;
        }
        while (true) {
            String key = cursor.string();
            cursor.skipWhitespace();
            cursor.expect(':');
            cursor.skipWhitespace();
            String value = cursor.value();
            if (values.put(key, value) != null)
                throw new IOException("duplicate POC redeem field");
            cursor.skipWhitespace();
            if (cursor.peek('}')) {
                cursor.advance();
                cursor.finish();
                return values;
            }
            cursor.expect(',');
            cursor.skipWhitespace();
        }
    }

    private static String readUtf8(InputStream input) throws IOException {
        ByteArrayOutputStream output = new ByteArrayOutputStream();
        byte[] buffer = new byte[4096];
        int read;
        try {
            while ((read = input.read(buffer)) != -1)
                output.write(buffer, 0, read);
        }
        finally {
            input.close();
        }
        return new String(output.toByteArray(), "UTF-8");
    }

    private static SSLContext createSslContext(java.nio.file.Path caPath) throws Exception {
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

    private static final class Cursor {
        private final String text;
        private int index;

        private Cursor(String text) {
            this.text = text;
        }

        private void skipWhitespace() {
            while (index < text.length() && Character.isWhitespace(text.charAt(index)))
                index++;
        }

        private void expect(char expected) throws IOException {
            if (index >= text.length() || text.charAt(index) != expected)
                throw new IOException("invalid POC redeem JSON");
            index++;
        }

        private boolean peek(char expected) {
            return index < text.length() && text.charAt(index) == expected;
        }

        private void advance() {
            index++;
        }

        private void finish() throws IOException {
            skipWhitespace();
            if (index != text.length())
                throw new IOException("trailing POC redeem JSON");
        }

        private String string() throws IOException {
            expect('"');
            StringBuilder result = new StringBuilder();
            while (index < text.length()) {
                char character = text.charAt(index++);
                if (character == '"')
                    return result.toString();
                if (character == '\\') {
                    if (index >= text.length())
                        throw new IOException("invalid POC redeem JSON escape");
                    char escaped = text.charAt(index++);
                    switch (escaped) {
                        case '"': result.append('"'); break;
                        case '\\': result.append('\\'); break;
                        case '/': result.append('/'); break;
                        case 'b': result.append('\b'); break;
                        case 'f': result.append('\f'); break;
                        case 'n': result.append('\n'); break;
                        case 'r': result.append('\r'); break;
                        case 't': result.append('\t'); break;
                        case 'u': result.append(unicode()); break;
                        default: throw new IOException("invalid POC redeem JSON escape");
                    }
                }
                else if (character < 0x20)
                    throw new IOException("control in POC redeem JSON");
                else
                    result.append(character);
            }
            throw new IOException("unterminated POC redeem JSON string");
        }

        private String value() throws IOException {
            if (peek('"'))
                return string();
            int start = index;
            while (index < text.length() && text.charAt(index) != ','
                    && text.charAt(index) != '}')
                index++;
            String value = text.substring(start, index).trim();
            if (value.isEmpty() || value.indexOf('{') >= 0 || value.indexOf('[') >= 0)
                throw new IOException("invalid POC redeem JSON value");
            if ("true".equals(value) || "false".equals(value)
                    || "null".equals(value) || value.matches("-?[0-9]+(?:\\.[0-9]+)?"))
                return value;
            throw new IOException("invalid POC redeem JSON scalar");
        }

        private char unicode() throws IOException {
            if (index + 4 > text.length())
                throw new IOException("invalid POC redeem JSON unicode");
            int value = 0;
            for (int offset = 0; offset < 4; offset++) {
                int digit = Character.digit(text.charAt(index++), 16);
                if (digit < 0)
                    throw new IOException("invalid POC redeem JSON unicode");
                value = value * 16 + digit;
            }
            return (char) value;
        }
    }
}
