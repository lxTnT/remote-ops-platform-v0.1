package org.apache.guacamole.remoteops;

import java.io.ByteArrayInputStream;
import java.io.IOException;
import java.nio.ByteBuffer;
import java.nio.channels.SeekableByteChannel;
import java.nio.charset.StandardCharsets;
import java.nio.file.Files;
import java.nio.file.LinkOption;
import java.nio.file.Path;
import java.nio.file.Paths;
import java.nio.file.StandardOpenOption;
import java.security.GeneralSecurityException;
import java.security.MessageDigest;
import java.util.Arrays;
import java.util.Base64;
import java.util.Objects;
import java.util.Properties;
import java.util.UUID;
import java.util.regex.Pattern;
import javax.crypto.Cipher;
import javax.crypto.spec.GCMParameterSpec;
import javax.crypto.spec.SecretKeySpec;

/** Reads a single published version. Shared by the extension and its JDK-only verifier. */
final class AssetConnectionStore {
    private static final int MAX_BYTES = 2 * 1024 * 1024;
    private static final int NONCE_BYTES = 12;
    private static final int TAG_BYTES = 16;
    static final String SEALED = "remoteops-sealed-v1.";
    private static final Pattern CONNECTION_ID = Pattern.compile("[A-Za-z0-9._-]{1,255}");
    private static final Pattern INDEX_ENTRY = Pattern.compile("[a-f0-9]{64}=[a-f0-9-]{36}");
    private final Path directory;
    private final Path keyPath;

    private AssetConnectionStore(Path directory, Path keyPath) {
        this.directory = directory;
        this.keyPath = keyPath;
    }

    static AssetConnectionStore configured(String directory, String keyPath) {
        if (directory == null && keyPath == null)
            return null;
        if (directory == null || keyPath == null || !Paths.get(directory).isAbsolute()
                || !Paths.get(keyPath).isAbsolute())
            throw new IllegalArgumentException("Incomplete asset store configuration");
        return new AssetConnectionStore(Paths.get(directory), Paths.get(keyPath));
    }

    static AssetConnectionStore fromEnvironment() {
        return configured(System.getenv("REMOTE_OPS_ASSET_STORE_DIR"),
                System.getenv("REMOTE_OPS_ASSET_KEY_FILE"));
    }

    Properties select(Properties base, String connectionId, String expected, boolean candidate)
            throws IOException {
        if (!CONNECTION_ID.matcher(connectionId).matches()
                || !Files.isDirectory(directory, LinkOption.NOFOLLOW_LINKS))
            throw invalid();
        byte[] key = read(keyPath, 32);
        try {
            if (key.length != 32)
                throw invalid();
            String hash = connectionHash(connectionId);
            String prefix = "connection." + connectionId + ".parameter.";
            String sealed = base.getProperty(prefix + "password", "");
            if (!sealed.startsWith(SEALED) || sealed.length() > MAX_BYTES)
                throw invalid();
            byte[] bytes = Base64.getDecoder().decode(sealed.substring(SEALED.length()));
            if (!sealed.equals(SEALED + Base64.getEncoder().encodeToString(bytes)))
                throw invalid();
            Properties original = decryptBytes(bytes, key, "remoteops-base-v1:" + hash, false);
            validate(base, original, connectionId);
            for (String field : Arrays.asList("hostname", "port", "username", "domain")) {
                String value = original.getProperty(prefix + field);
                if (value != null && (field.equals("username") || field.equals("domain")))
                    value = SEALED;
                if (!Objects.equals(base.getProperty(prefix + field), value))
                    throw invalid();
            }
            Properties index = decrypt("index.bin", key, "remoteops-index-v1", true);
            String published = index.getProperty(hash);
            if (expected != null && (!canonical(expected) || (!candidate && !expected.equals(published))))
                throw invalid();
            if (candidate && expected == null)
                throw invalid();
            String version = candidate ? expected : published;
            if (version == null)
                return original;
            Properties record = decrypt(version + ".bin", key,
                    "remoteops-asset-v1:" + hash + ":" + version, false);
            validate(base, record, connectionId);
            return record;
        }
        catch (GeneralSecurityException | IllegalArgumentException failure) {
            throw invalid();
        }
        finally {
            Arrays.fill(key, (byte) 0);
        }
    }

    private static boolean canonical(String version) {
        return version.length() == 36 && UUID.fromString(version).toString().equals(version);
    }

    private static String connectionHash(String connectionId) throws GeneralSecurityException {
        byte[] digest = MessageDigest.getInstance("SHA-256")
                .digest(connectionId.getBytes(StandardCharsets.UTF_8));
        StringBuilder result = new StringBuilder(64);
        for (byte value : digest)
            result.append(String.format("%02x", value & 0xff));
        return result.toString();
    }

    private static byte[] read(Path file, int maximum) throws IOException {
        if (!Files.isRegularFile(file, LinkOption.NOFOLLOW_LINKS))
            throw invalid();
        try (SeekableByteChannel channel = Files.newByteChannel(file,
                StandardOpenOption.READ, LinkOption.NOFOLLOW_LINKS)) {
            long size = channel.size();
            if (size < 0 || size > maximum)
                throw invalid();
            ByteBuffer data = ByteBuffer.allocate((int) size);
            while (data.hasRemaining()) {
                if (channel.read(data) < 1)
                    throw invalid();
            }
            if (channel.size() != size)
                throw invalid();
            return data.array();
        }
    }

    private Properties decrypt(String filename, byte[] key, String aad, boolean index)
            throws IOException, GeneralSecurityException {
        return decryptBytes(read(directory.resolve(filename), MAX_BYTES), key, aad, index);
    }

    private static Properties decryptBytes(byte[] bytes, byte[] key, String aad, boolean index)
            throws IOException, GeneralSecurityException {
        if (bytes.length < NONCE_BYTES + TAG_BYTES)
            throw invalid();
        Cipher cipher = Cipher.getInstance("AES/GCM/NoPadding");
        cipher.init(Cipher.DECRYPT_MODE, new SecretKeySpec(key, "AES"),
                new GCMParameterSpec(TAG_BYTES * 8, bytes, 0, NONCE_BYTES));
        cipher.updateAAD(aad.getBytes(StandardCharsets.UTF_8));
        byte[] plaintext = cipher.doFinal(bytes, NONCE_BYTES, bytes.length - NONCE_BYTES);
        try {
            Properties values = new Properties() {
                @Override
                public synchronized Object put(Object key, Object value) {
                    if (containsKey(key))
                        throw new IllegalArgumentException("Duplicate property");
                    return super.put(key, value);
                }
            };
            if (index) {
                String text = new String(plaintext, StandardCharsets.US_ASCII);
                if (!text.isEmpty()) {
                    String[] entries = text.split("\\r?\\n", -1);
                    for (int position = 0; position < entries.length; position++) {
                        String entry = entries[position];
                        if (position == entries.length - 1 && entry.isEmpty())
                            break;
                        if (!INDEX_ENTRY.matcher(entry).matches() || !canonical(entry.substring(65)))
                            throw invalid();
                        values.setProperty(entry.substring(0, 64), entry.substring(65));
                    }
                }
            }
            else
                values.load(new ByteArrayInputStream(plaintext));
            return values;
        }
        finally {
            Arrays.fill(plaintext, (byte) 0);
        }
    }

    private static void validate(Properties base, Properties record, String id) throws IOException {
        String protocol = "connection." + id + ".protocol";
        String prefix = "connection." + id + ".parameter.";
        String security = prefix + "security";
        String certificate = prefix + "ignore-cert";
        if (!"rdp".equals(base.getProperty(protocol)) || !"rdp".equals(record.getProperty(protocol))
                || !"nla".equals(base.getProperty(security)) || !"nla".equals(record.getProperty(security))
                || !Objects.equals(base.getProperty(certificate), record.getProperty(certificate))
                || !"true".equals(record.getProperty(certificate, "true")))
            throw invalid();
        for (String field : Arrays.asList("hostname", "port", "username", "password")) {
            if (record.getProperty(prefix + field, "").trim().isEmpty()
                    || base.getProperty(prefix + field, "").trim().isEmpty())
                throw invalid();
        }
        String port = record.getProperty(prefix + "port");
        if (!port.matches("[0-9]{1,5}") || Integer.parseInt(port) < 1 || Integer.parseInt(port) > 65535)
            throw invalid();
        for (String field : record.stringPropertyNames()) {
            if (field.equals(protocol))
                continue;
            if (!field.startsWith(prefix) || !Arrays.asList("hostname", "port", "username",
                    "password", "domain", "security", "ignore-cert").contains(field.substring(prefix.length()))
                    || record.getProperty(field).trim().isEmpty())
                throw invalid();
        }
    }

    private static IOException invalid() {
        return new IOException("Asset connection unavailable");
    }
}
