package org.apache.guacamole.remoteops;

import java.io.OutputStream;
import java.nio.ByteBuffer;
import java.nio.charset.StandardCharsets;
import java.nio.file.Files;
import java.nio.file.Path;
import java.nio.file.Paths;
import java.security.MessageDigest;
import java.security.SecureRandom;
import java.util.Base64;
import java.util.UUID;
import java.util.concurrent.TimeUnit;
import javax.crypto.Cipher;
import javax.crypto.spec.GCMParameterSpec;
import javax.crypto.spec.SecretKeySpec;
import org.apache.guacamole.GuacamoleException;
import org.apache.guacamole.protocol.GuacamoleConfiguration;
import org.junit.Before;
import org.junit.Rule;
import org.junit.Test;
import org.junit.rules.TemporaryFolder;

import static org.junit.Assert.*;

public class AssetConnectionStoreTest {

    @Rule public final TemporaryFolder temporary = new TemporaryFolder();
    private final SecureRandom random = new SecureRandom();
    private final byte[] key = new byte[32];
    private final String operation = UUID.randomUUID().toString();
    private Path root;
    private Path original;
    private Path secret;
    private ConnectionCatalog catalog;

    private static String record(String id, String host, boolean domain) {
        String base = "connection." + id + ".";
        String prefix = base + "parameter.";
        return base + "protocol=rdp\n" + prefix + "hostname=" + host + "\n"
                + prefix + "port=3389\n" + prefix + "username=synthetic\n"
                + prefix + "password=synthetic\\=\\u6d4b\\u8bd5\n"
                + (domain ? prefix + "domain=sample\n" : "")
                + prefix + "security=nla\n" + prefix + "ignore-cert=true\n";
    }

    @Before
    public void setup() throws Exception {
        root = temporary.newFolder("store").toPath();
        random.nextBytes(key);
        secret = Files.write(temporary.newFile("key").toPath(), key);
        original = Files.write(temporary.newFile("catalog").toPath(),
                (protectedRecord("one", "first.invalid") + protectedRecord("two", "second.invalid"))
                        .getBytes(StandardCharsets.ISO_8859_1));
        catalog = ConnectionCatalog.from(original).withStore(
                AssetConnectionStore.configured(root.toString(), secret.toString()));
        index("");
    }

    private static String hash(String id) throws Exception {
        StringBuilder result = new StringBuilder();
        for (byte value : MessageDigest.getInstance("SHA-256").digest(id.getBytes(StandardCharsets.UTF_8)))
            result.append(String.format("%02x", value & 255));
        return result.toString();
    }

    private void seal(String filename, String aad, String text) throws Exception {
        Files.write(root.resolve(filename), encrypt(aad, text));
    }

    private byte[] encrypt(String aad, String text) throws Exception {
        byte[] nonce = new byte[12];
        random.nextBytes(nonce);
        Cipher cipher = Cipher.getInstance("AES/GCM/NoPadding");
        cipher.init(Cipher.ENCRYPT_MODE, new SecretKeySpec(key, "AES"), new GCMParameterSpec(128, nonce));
        cipher.updateAAD(aad.getBytes(StandardCharsets.UTF_8));
        byte[] encrypted = cipher.doFinal(text.getBytes(StandardCharsets.ISO_8859_1));
        return ByteBuffer.allocate(nonce.length + encrypted.length).put(nonce).put(encrypted).array();
    }

    private String protectedRecord(String id, String host) throws Exception {
        String plain = record(id, host, true);
        String sealed = Base64.getEncoder().encodeToString(encrypt("remoteops-base-v1:" + hash(id), plain));
        return plain.replace("username=synthetic", "username=remoteops-sealed-v1.")
                .replace("domain=sample", "domain=remoteops-sealed-v1.")
                .replace("password=synthetic\\=\\u6d4b\\u8bd5", "password=remoteops-sealed-v1." + sealed);
    }

    @Test
    public void rejectsMissingKeyPlaintextAndTamperedBaseEvenWhenOverridden() throws Exception {
        assertEquals("synthetic=测试", catalog.configurationFor("one").getParameter("password"));
        assertEquals("sample", catalog.configurationFor("one").getParameter("domain"));
        assertNull(ConnectionCatalog.from(original).configurationFor("one"));
        stage("one", operation, record("one", "updated.invalid", false));
        index(hash("one") + "=" + operation + "\n");
        String valid = protectedRecord("one", "first.invalid");
        for (String invalid : new String[] {
                record("one", "first.invalid", true),
                valid.replace("first.invalid", "other.invalid"),
                valid.replace("password=remoteops-sealed-v1.", "password=remoteops-sealed-v1.X"),
                protectedRecord("other", "first.invalid").replace("connection.other.", "connection.one.")
        }) {
            Files.write(original, invalid.getBytes(StandardCharsets.ISO_8859_1));
            ConnectionCatalog damaged = ConnectionCatalog.from(original).withStore(
                    AssetConnectionStore.configured(root.toString(), secret.toString()));
            assertNull(damaged.configurationFor("one"));
        }
    }

    private void stage(String id, String version, String text) throws Exception {
        seal(version + ".bin", "remoteops-asset-v1:" + hash(id) + ":" + version, text);
    }

    private void index(String value) throws Exception {
        seal("index.bin", "remoteops-index-v1", value);
    }

    private LeaseTransferConnection redeemed(String id) {
        LeaseDrivePolicy policy = new LeaseDrivePolicy(false, false, LeaseDrivePolicy.DEFAULT_DRIVE_NAME,
                null, false);
        GuacamoleConfiguration config = catalog.configurationFor(id);
        policy.apply(config);
        return new LeaseTransferConnection(id, id, config,
                new LeaseTransferProtocol.Recipe(policy, UUID.randomUUID(), "test", 2000L),
                null, null, false, catalog, "synthetic-launch");
    }

    @Test
    public void readsNewVersionsWithoutInvalidatingOtherRedeemedConnections() throws Exception {
        LeaseTransferConnection first = redeemed("one");
        LeaseTransferConnection second = redeemed("two");
        stage("one", operation, record("one", "updated.invalid", false)
                .replace("port=3389", "port=3399").replace("username=synthetic", "username=changed"));
        assertEquals("first.invalid", first.configurationForOpen().getParameter("hostname"));
        index(hash("one") + "=" + operation + "\n");
        GuacamoleConfiguration changed = catalog.configurationFor("one");
        assertEquals("updated.invalid", changed.getParameter("hostname"));
        assertEquals("3399", changed.getParameter("port"));
        assertEquals("changed", changed.getParameter("username"));
        assertEquals("synthetic=测试", changed.getParameter("password"));
        assertNull(changed.getParameter("domain"));
        assertEquals("nla", changed.getParameter("security"));
        assertEquals("true", changed.getParameter("ignore-cert"));
        assertThrows(GuacamoleException.class, first::configurationForOpen);
        assertEquals("second.invalid", second.configurationForOpen().getParameter("hostname"));
        assertEquals(ConnectionCatalog.from(original).getDigest(), catalog.getDigest());
        assertNull(catalog.configurationFor("unknown"));
    }

    @Test
    public void lostDamagedOrMisboundRecordCannotUseStalePassword() throws Exception {
        index(hash("one") + "=" + operation + "\n");
        assertNull(catalog.configurationFor("one"));
        stage("one", operation, record("one", "updated.invalid", false));
        byte[] raw = Files.readAllBytes(root.resolve(operation + ".bin"));
        raw[raw.length - 1] ^= 1;
        Files.write(root.resolve(operation + ".bin"), raw);
        assertNull(catalog.configurationFor("one"));
        assertNotNull(catalog.configurationFor("two"));
        stage("two", operation, record("one", "updated.invalid", false));
        assertNull(catalog.configurationFor("one"));
        String version = UUID.randomUUID().toString();
        stage("one", version, record("one", "updated.invalid", false));
        Files.write(root.resolve(operation + ".bin"), Files.readAllBytes(root.resolve(version + ".bin")));
        assertNull(catalog.configurationFor("one"));
        assertNotNull(catalog.configurationFor("two"));
    }

    @Test
    public void cannotBroadenBasePolicyOrRedirectGuacd() throws Exception {
        index(hash("one") + "=" + operation + "\n");
        String approved = record("one", "updated.invalid", false);
        for (String invalid : new String[] {
                approved.replace("rdp", "ssh"), approved.replace("nla", "tls"),
                approved.replace("ignore-cert=true", "ignore-cert=false"),
                approved.replace("connection.one.parameter.ignore-cert=true\n", ""),
                approved + "connection.one.parameter.guacd-host=test.invalid\n",
                approved + "connection.two.parameter.hostname=test.invalid\n",
                approved + "connection.one.parameter.hostname=test.invalid\n",
                approved.replace("port=3389", "port=65536"),
                approved.replace("password=synthetic\\=\\u6d4b\\u8bd5", "password=")
        }) {
            stage("one", operation, invalid);
            assertNull(catalog.configurationFor("one"));
        }
        stage("three", operation, record("three", "third.invalid", false));
        index(hash("three") + "=" + operation + "\n");
        assertNull(catalog.configurationFor("three"));
    }

    @Test
    public void invalidIndexAndPartialConfigurationFailClosed() throws Exception {
        assertNull(AssetConnectionStore.configured(null, null));
        assertThrows(IllegalArgumentException.class,
                () -> AssetConnectionStore.configured(root.toString(), null));
        assertThrows(IllegalArgumentException.class,
                () -> AssetConnectionStore.configured(null, secret.toString()));
        String valid = hash("one") + "=" + operation + "\n";
        for (String invalid : new String[] {valid + valid, "#ignored\n", hash("one") + "=..\n"}) {
            index(invalid);
            assertNull(catalog.configurationFor("two"));
        }
        Files.delete(root.resolve("index.bin"));
        assertNull(catalog.configurationFor("two"));
        index("");
        Files.write(secret, new byte[32]);
        assertNull(catalog.configurationFor("two"));
    }

    @Test
    public void verifierRequiresOnlyJdkAndExtensionAndPrintsOnlyConfirmedVersion() throws Exception {
        stage("one", operation, record("one", "updated.invalid", false));
        String input = "one\n" + operation + "\n";
        verify(input, false);
        verify(input + "candidate\n", true);
        index(hash("one") + "=" + operation + "\n");
        verify(input, true);
        verify("two\n" + operation + "\ncandidate\n", false);
        verify(input + "candidate\nextra\n", false);
    }

    private void verify(String request, boolean accepted) throws Exception {
        String extensionOnly = Paths.get(AssetConfigCheck.class.getProtectionDomain()
                .getCodeSource().getLocation().toURI()).toString();
        ProcessBuilder command = new ProcessBuilder(
                Paths.get(System.getProperty("java.home"), "bin", "java").toString(),
                "-cp", extensionOnly, AssetConfigCheck.class.getName());
        command.environment().put("REMOTE_OPS_ASSET_STORE_DIR", root.toString());
        command.environment().put("REMOTE_OPS_ASSET_KEY_FILE", secret.toString());
        command.environment().put("REMOTE_OPS_CONNECTION_CATALOG_FILE", original.toString());
        Path response = temporary.newFile().toPath();
        Process process = command.redirectErrorStream(true).redirectOutput(response.toFile()).start();
        try {
            try (OutputStream input = process.getOutputStream()) {
                input.write(request.getBytes(StandardCharsets.UTF_8));
            }
            assertTrue(process.waitFor(10, TimeUnit.SECONDS));
            assertEquals(accepted ? 0 : 1, process.exitValue());
            assertEquals(accepted ? operation + System.lineSeparator() : "",
                    new String(Files.readAllBytes(response), StandardCharsets.UTF_8));
        }
        finally {
            process.destroyForcibly();
        }
    }
}
