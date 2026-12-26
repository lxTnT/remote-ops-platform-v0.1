package org.apache.guacamole.remoteops;

import java.io.ByteArrayInputStream;
import java.io.IOException;
import java.io.InputStream;
import java.nio.file.Files;
import java.nio.file.Path;
import java.security.MessageDigest;
import java.util.Map;
import java.util.Properties;
import org.apache.guacamole.protocol.GuacamoleConfiguration;

/**
 * Read-only runtime mapping from a server-issued connection ID to one
 * Guacamole configuration.  The file is a controlled company input and is
 * deliberately not part of source control or an offline package.
 */
public final class ConnectionCatalog {

    private final Properties properties;
    private final String digest;
    private final AssetConnectionStore store;

    private ConnectionCatalog(Properties properties, String digest, AssetConnectionStore store) {
        this.properties = properties;
        this.digest = digest;
        this.store = store;
    }

    ConnectionCatalog withStore(AssetConnectionStore store) {
        return new ConnectionCatalog(properties, digest, store);
    }

    boolean dynamic() {
        return store != null;
    }

    public static ConnectionCatalog from(InputStream input) throws IOException {
        if (input == null)
            throw new IllegalArgumentException("catalog input is required");
        byte[] bytes = readAll(input);
        Properties properties = new Properties();
        properties.load(new ByteArrayInputStream(bytes));
        return new ConnectionCatalog(properties, sha256(bytes), null);
    }

    public static ConnectionCatalog from(Path path) throws IOException {
        InputStream input = Files.newInputStream(path);
        try {
            return from(input);
        }
        finally {
            input.close();
        }
    }

    public GuacamoleConfiguration configurationFor(String connectionId) {
        if (connectionId == null || connectionId.trim().isEmpty())
            return null;
        String base = "connection." + connectionId + ".";
        String protocol = trim(properties.getProperty(base + "protocol"));
        if (protocol == null)
            return null;
        if (store == null && properties.getProperty(base + "parameter.password", "")
                .startsWith(AssetConnectionStore.SEALED))
            return null;
        Properties selected;
        try {
            selected = store == null ? properties : store.select(properties, connectionId, null, false);
        }
        catch (IOException | RuntimeException failure) {
            return null;
        }
        GuacamoleConfiguration configuration = new GuacamoleConfiguration();
        configuration.setProtocol(protocol);
        int parameters = 0;
        for (Map.Entry<Object, Object> entry : selected.entrySet()) {
            String key = String.valueOf(entry.getKey());
            if (!key.startsWith(base + "parameter."))
                continue;
            String name = key.substring((base + "parameter.").length()).trim();
            String value = String.valueOf(entry.getValue());
            if (name.isEmpty() || value.trim().isEmpty())
                continue;
            configuration.setParameter(name, value);
            parameters++;
        }
        // A protocol with no parameters is never a usable target and could
        // accidentally expose a connection selected by an incomplete record.
        return parameters == 0 ? null : configuration;
    }

    /** SHA-256 of the exact company-only catalog bytes loaded by this process. */
    public String getDigest() {
        return digest;
    }

    private static byte[] readAll(InputStream input) throws IOException {
        java.io.ByteArrayOutputStream output = new java.io.ByteArrayOutputStream();
        byte[] buffer = new byte[4096];
        int read;
        while ((read = input.read(buffer)) != -1)
            output.write(buffer, 0, read);
        return output.toByteArray();
    }

    private static String sha256(byte[] bytes) throws IOException {
        try {
            byte[] digest = MessageDigest.getInstance("SHA-256").digest(bytes);
            StringBuilder encoded = new StringBuilder(64);
            for (byte value : digest)
                encoded.append(String.format("%02x", value & 0xff));
            return encoded.toString();
        }
        catch (java.security.NoSuchAlgorithmException exception) {
            throw new IOException("SHA-256 is unavailable", exception);
        }
    }

    private static String trim(String value) {
        if (value == null)
            return null;
        String normalized = value.trim();
        return normalized.isEmpty() ? null : normalized;
    }
}
