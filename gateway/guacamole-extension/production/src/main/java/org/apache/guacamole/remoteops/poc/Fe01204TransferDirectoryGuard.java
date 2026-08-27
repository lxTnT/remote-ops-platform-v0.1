/* FE012-04 POC ONLY. */
package org.apache.guacamole.remoteops.poc;

import java.io.IOException;
import java.nio.file.Files;
import java.nio.file.LinkOption;
import java.nio.file.Path;
import java.nio.file.attribute.BasicFileAttributes;
import java.util.regex.Pattern;

/**
 * Filesystem guard for the server-side transfer root returned by redeem.
 *
 * <p>The drive path remains a virtual {@code /transfer/&lt;opaque-lease&gt;}
 * value on the wire. This guard binds that value to one explicitly configured,
 * pre-created directory and rejects symlinked roots or lease directories. A
 * deployment may pre-create and re-check the directory before constructing
 * this guard; this class never creates it.</p>
 */
public final class Fe01204TransferDirectoryGuard {

    private static final String VIRTUAL_ROOT = "/transfer/";
    private static final Pattern OPAQUE_LEASE =
            Pattern.compile("[A-Za-z0-9_-]{24,64}");

    private final Path root;
    private final Object rootFileKey;

    public Fe01204TransferDirectoryGuard(Path transferRoot) throws IOException {
        if (transferRoot == null)
            throw new IOException("POC transfer root is required");
        Path requested = transferRoot.toAbsolutePath().normalize();
        if (!Files.isDirectory(requested, LinkOption.NOFOLLOW_LINKS))
            throw new IOException("POC transfer root is not an existing directory");
        if (Files.isSymbolicLink(requested))
            throw new IOException("POC transfer root must not be a symlink");
        Path real = requested.toRealPath();
        if (!Files.isDirectory(real, LinkOption.NOFOLLOW_LINKS))
            throw new IOException("POC transfer root is not a directory");
        if (!requested.equals(real))
            throw new IOException("POC transfer root must not contain symlinks");
        this.root = real;
        this.rootFileKey = Files.readAttributes(real, BasicFileAttributes.class,
                LinkOption.NOFOLLOW_LINKS).fileKey();
    }

    /** Validate and return the real path of the pre-created opaque lease directory. */
    public Path resolve(String drivePath) throws IOException {
        assertRootUnchanged();
        String leaseDirectory = leaseDirectory(drivePath);
        Path candidate = root.resolve(leaseDirectory).normalize();
        if (!root.equals(candidate.getParent()) || !candidate.startsWith(root))
            throw new IOException("POC drive path escapes the transfer root");
        if (Files.isSymbolicLink(candidate)
                || !Files.isDirectory(candidate, LinkOption.NOFOLLOW_LINKS))
            throw new IOException("POC lease directory is not a real directory");
        Path real = candidate.toRealPath();
        if (!candidate.equals(real) || !real.startsWith(root)
                || !root.equals(real.getParent()))
            throw new IOException("POC lease directory escapes the transfer root");
        return real;
    }

    private void assertRootUnchanged() throws IOException {
        if (Files.isSymbolicLink(root)
                || !Files.isDirectory(root, LinkOption.NOFOLLOW_LINKS)
                || !root.equals(root.toRealPath()))
            throw new IOException("POC transfer root was replaced");
        Object currentKey = Files.readAttributes(root, BasicFileAttributes.class,
                LinkOption.NOFOLLOW_LINKS).fileKey();
        if (rootFileKey != null && !rootFileKey.equals(currentKey))
            throw new IOException("POC transfer root was replaced");
    }

    /** One-shot convenience API used at the redeem boundary. */
    public static Path validate(Path transferRoot, String drivePath) throws IOException {
        return new Fe01204TransferDirectoryGuard(transferRoot).resolve(drivePath);
    }

    private static String leaseDirectory(String drivePath) throws IOException {
        if (drivePath == null || drivePath.indexOf('\0') >= 0
                || drivePath.indexOf('/') < 0 || !drivePath.startsWith(VIRTUAL_ROOT))
            throw new IOException("POC drive path is invalid");
        String directory = drivePath.substring(VIRTUAL_ROOT.length());
        if (!OPAQUE_LEASE.matcher(directory).matches())
            throw new IOException("POC drive path is not an opaque lease path");
        return directory;
    }
}
