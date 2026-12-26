package org.apache.guacamole.remoteops;

import java.io.BufferedReader;
import java.io.InputStream;
import java.io.InputStreamReader;
import java.nio.charset.StandardCharsets;
import java.nio.file.Files;
import java.nio.file.LinkOption;
import java.nio.file.Paths;
import java.util.Properties;

/** Run inside the Guacamole container with the runtime user's read permissions. */
public final class AssetConfigCheck {
    private AssetConfigCheck() { }

    public static void main(String[] args) {
        try {
            BufferedReader input = new BufferedReader(new InputStreamReader(System.in, StandardCharsets.UTF_8));
            AssetConnectionStore store = AssetConnectionStore.fromEnvironment();
            if (args.length == 1 && "--all".equals(args[0]) && store != null) {
                Properties base = loadBase();
                int count = 0;
                for (String name : base.stringPropertyNames()) {
                    if (name.startsWith("connection.") && name.endsWith(".protocol")) {
                        store.select(base, name.substring("connection.".length(),
                                name.length() - ".protocol".length()), null, false);
                        count++;
                    }
                }
                if (count == 0)
                    throw new IllegalArgumentException();
                System.out.println(count);
                return;
            }
            String id = input.readLine();
            String expected = input.readLine();
            String mode = input.readLine();
            if (args.length == 0 && store != null && id != null && expected != null
                    && (mode == null || ("candidate".equals(mode) && input.readLine() == null))) {
                store.select(loadBase(), id, expected, mode != null);
                System.out.println(expected);
                return;
            }
        }
        catch (Exception ignored) {
            // The public result is deliberately limited to an exit status or the expected version.
        }
        System.exit(1);
    }

    private static Properties loadBase() throws java.io.IOException {
        Properties base = new Properties();
        try (InputStream catalog = Files.newInputStream(
                Paths.get(System.getenv("REMOTE_OPS_CONNECTION_CATALOG_FILE")),
                LinkOption.NOFOLLOW_LINKS)) {
            base.load(catalog);
        }
        return base;
    }
}
