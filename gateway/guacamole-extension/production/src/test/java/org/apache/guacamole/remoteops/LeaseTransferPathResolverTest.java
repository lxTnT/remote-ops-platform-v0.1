package org.apache.guacamole.remoteops;

import java.nio.file.Files;
import java.nio.file.Path;
import java.nio.file.Paths;
import java.util.UUID;
import org.junit.Assert;
import org.junit.Assume;
import org.junit.Test;

/** Runtime realpath/symlink boundary tests for formal transfer paths. */
public final class LeaseTransferPathResolverTest {

    @Test
    public void resolvesOnlyInsideOpaqueLeaseDirectory() throws Exception {
        Path root = Files.createTempDirectory("remoteops-transfer-");
        try {
            String name = UUID.randomUUID().toString().replace("-", "");
            Path lease = Files.createDirectory(root.resolve(name));
            LeaseTransferPathResolver resolver = new LeaseTransferPathResolver(root, name);
            Assert.assertEquals(lease.resolve("new.txt"), resolver.resolveUpload("new.txt"));
            Path existing = Files.createFile(lease.resolve("old.txt"));
            Assert.assertEquals(existing.toRealPath(), resolver.resolveDownload("old.txt"));
            try {
                resolver.resolveUpload("../escape.txt");
                Assert.fail("root escape must be rejected");
            }
            catch (IllegalArgumentException expected) {
                // expected
            }
        }
        finally {
            deleteTree(root);
        }
    }

    @Test
    public void rejectsSymlinkParentAndTarget() throws Exception {
        Path root = Files.createTempDirectory("remoteops-transfer-");
        Path outside = Files.createTempDirectory("remoteops-outside-");
        try {
            String name = UUID.randomUUID().toString().replace("-", "");
            Path lease = Files.createDirectory(root.resolve(name));
            Path outsideFile = Files.createFile(outside.resolve("outside.txt"));
            Path link = lease.resolve("link");
            try {
                Files.createSymbolicLink(link, outside);
            }
            catch (UnsupportedOperationException | SecurityException exception) {
                Assume.assumeNoException(exception);
            }
            LeaseTransferPathResolver resolver = new LeaseTransferPathResolver(root, name);
            try {
                resolver.resolveUpload("link/new.txt");
                Assert.fail("symlink parent must be rejected");
            }
            catch (IllegalArgumentException expected) {
                // expected
            }
            Path targetLink = lease.resolve("target.txt");
            Files.createSymbolicLink(targetLink, outsideFile);
            try {
                resolver.resolveDownload("target.txt");
                Assert.fail("symlink target must be rejected");
            }
            catch (IllegalArgumentException expected) {
                // expected
            }
        }
        finally {
            deleteTree(root);
            deleteTree(outside);
        }
    }

    @Test
    public void fixedDriveFactoryRejectsNonTransferPath() throws Exception {
        try {
            LeaseTransferPathResolver.fromDrivePath("/tmp/" + UUID.randomUUID());
            Assert.fail("non-/transfer path must be rejected");
        }
        catch (IllegalArgumentException expected) {
            // expected
        }
    }

    private static void deleteTree(Path path) throws Exception {
        if (path == null || !Files.exists(path))
            return;
        Files.walk(path)
                .sorted(java.util.Comparator.reverseOrder())
                .forEach(item -> {
                    try {
                        Files.deleteIfExists(item);
                    }
                    catch (Exception ignored) {
                        // best-effort test cleanup
                    }
                });
    }
}
