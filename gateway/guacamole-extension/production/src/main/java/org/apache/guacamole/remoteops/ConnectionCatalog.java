package org.apache.guacamole.remoteops;

import java.io.IOException;
import java.io.InputStream;
import java.nio.file.Files;
import java.nio.file.Path;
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

    private ConnectionCatalog(Properties properties) {
        this.properties = properties;
    }

    public static ConnectionCatalog from(InputStream input) throws IOException {
        if (input == null)
            throw new IllegalArgumentException("catalog input is required");
        Properties properties = new Properties();
        properties.load(input);
        return new ConnectionCatalog(properties);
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
        GuacamoleConfiguration configuration = new GuacamoleConfiguration();
        configuration.setProtocol(protocol);
        int parameters = 0;
        for (Map.Entry<Object, Object> entry : properties.entrySet()) {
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

    private static String trim(String value) {
        if (value == null)
            return null;
        String normalized = value.trim();
        return normalized.isEmpty() ? null : normalized;
    }
}
