package org.apache.guacamole.remoteops;

import java.io.IOException;
import java.nio.file.Files;
import java.nio.file.LinkOption;
import java.nio.file.Path;
import java.nio.file.Paths;
import java.util.regex.Pattern;

/**
 * Runtime proof boundary for the formal transfer drive.
 *
 * <p>The resolver is intentionally independent of Guacamole's protocol
 * parser.  It proves the host path immediately before a transfer is admitted
 * and rejects any missing mount, symlink, parent replacement, or I/O error.
 * A caller must treat an exception as a per-stream refusal; this class never
 * closes an RDP socket and never returns a path outside the opaque lease
 * directory.</p>
 */
public final class LeaseTransferPathResolver {

    private static final Pattern OPAQUE_DIRECTORY =
            Pattern.compile("[A-Za-z0-9_-]{24,64}");
    private static final String TRANSFER_ROOT = "/transfer";

    private final Path transferRoot;
    private final Path leaseRoot;
    private final boolean unavailable;

    private LeaseTransferPathResolver() {
        this.transferRoot = null;
        this.leaseRoot = null;
        this.unavailable = true;
    }

    /**
     * Build a resolver for a mounted transfer root.  The explicit constructor
     * is also used by tests with a disposable root; production uses
     * {@link #fromDrivePath(String)} so the fixed /transfer mount is enforced.
     */
    public LeaseTransferPathResolver(Path transferRoot, String leaseDirectoryName) {
        if (transferRoot == null || leaseDirectoryName == null
                || !OPAQUE_DIRECTORY.matcher(leaseDirectoryName).matches())
            throw new IllegalArgumentException("transfer path boundary is invalid");
        Path root = requireDirectory(transferRoot, "transfer root");
        Path lease = root.resolve(leaseDirectoryName);
        if (Files.isSymbolicLink(lease) || !Files.isDirectory(lease, LinkOption.NOFOLLOW_LINKS))
            throw new IllegalArgumentException("lease transfer directory is unavailable");
        try {
            Path realRoot = root.toRealPath(LinkOption.NOFOLLOW_LINKS);
            Path realLease = lease.toRealPath(LinkOption.NOFOLLOW_LINKS);
            if (!realLease.getParent().equals(realRoot))
                throw new IllegalArgumentException("lease transfer directory escapes root");
            this.transferRoot = realRoot;
            this.leaseRoot = realLease;
            this.unavailable = false;
        }
        catch (IOException exception) {
            throw new IllegalArgumentException("transfer path boundary is unavailable", exception);
        }
    }

    /** Build the production resolver from the opaque /transfer/<directory> declaration. */
    public static LeaseTransferPathResolver fromDrivePath(String drivePath) {
        if (drivePath == null || !drivePath.startsWith(TRANSFER_ROOT + "/"))
            throw new IllegalArgumentException("drive path is not a transfer path");
        String directory = drivePath.substring((TRANSFER_ROOT + "/").length());
        if (directory.length() == 0 || directory.indexOf('/') >= 0
                || !OPAQUE_DIRECTORY.matcher(directory).matches())
            throw new IllegalArgumentException("drive path is not an opaque lease path");
        Path root = Paths.get(TRANSFER_ROOT);
        try {
            Path realRoot = root.toRealPath(LinkOption.NOFOLLOW_LINKS);
            if (!realRoot.equals(root.toAbsolutePath().normalize()))
                throw new IllegalArgumentException("transfer root realpath is not /transfer");
        }
        catch (IOException exception) {
            throw new IllegalArgumentException("transfer root is unavailable", exception);
        }
        return new LeaseTransferPathResolver(root, directory);
    }

    /** Resolve an upload target after proving every existing parent component. */
    public Path resolveUpload(String relativeName) {
        ensureAvailable();
        String[] parts = relativeParts(relativeName);
        Path parent = leaseRoot;
        for (int index = 0; index < parts.length - 1; index++)
            parent = requireExistingChild(parent, parts[index], true);
        Path target = parent.resolve(parts[parts.length - 1]);
        if (Files.exists(target, LinkOption.NOFOLLOW_LINKS) && Files.isSymbolicLink(target))
            throw new IllegalArgumentException("transfer target is a symlink");
        proveWithinLease(parent);
        return target;
    }

    /** Resolve an existing download target and reject any symlink component. */
    public Path resolveDownload(String relativeName) {
        ensureAvailable();
        String[] parts = relativeParts(relativeName);
        Path current = leaseRoot;
        for (String part : parts)
            current = requireExistingChild(current, part, false);
        proveWithinLease(current);
        return current;
    }

    public Path getTransferRoot() {
        ensureAvailable();
        return transferRoot;
    }

    public Path getLeaseRoot() {
        ensureAvailable();
        return leaseRoot;
    }

    static LeaseTransferPathResolver unavailable() {
        return new LeaseTransferPathResolver();
    }

    private void ensureAvailable() {
        if (unavailable)
            throw new IllegalArgumentException("transfer path boundary is unavailable");
        // Re-prove the fixed mount and lease directory for every transfer.
        // The initial realpath check alone would not detect a mount/root
        // replacement between tunnel creation and the first file command.
        try {
            if (Files.isSymbolicLink(transferRoot) || Files.isSymbolicLink(leaseRoot))
                throw new IllegalArgumentException("transfer path boundary is unavailable");
            Path currentRoot = transferRoot.toRealPath();
            Path currentLease = leaseRoot.toRealPath();
            if (!transferRoot.equals(currentRoot)
                    || !leaseRoot.equals(currentLease)
                    || !currentLease.getParent().equals(currentRoot))
                throw new IllegalArgumentException("transfer path boundary is unavailable");
        }
        catch (IOException exception) {
            throw new IllegalArgumentException("transfer path boundary is unavailable", exception);
        }
    }

    private static Path requireDirectory(Path path, String label) {
        Path absolute = path.toAbsolutePath().normalize();
        if (Files.isSymbolicLink(absolute)
                || !Files.isDirectory(absolute, LinkOption.NOFOLLOW_LINKS))
            throw new IllegalArgumentException(label + " is unavailable");
        return absolute;
    }

    private Path requireExistingChild(Path parent, String part, boolean directory) {
        Path child = parent.resolve(part).normalize();
        if (Files.isSymbolicLink(child)
                || !Files.exists(child, LinkOption.NOFOLLOW_LINKS)
                || (directory && !Files.isDirectory(child, LinkOption.NOFOLLOW_LINKS)))
            throw new IllegalArgumentException("transfer path is unavailable");
        try {
            Path realParent = parent.toRealPath(LinkOption.NOFOLLOW_LINKS);
            Path realChild = child.toRealPath(LinkOption.NOFOLLOW_LINKS);
            if (!realChild.getParent().equals(realParent))
                throw new IllegalArgumentException("transfer path escapes lease");
        }
        catch (IOException exception) {
            throw new IllegalArgumentException("transfer path is unavailable", exception);
        }
        return child;
    }

    private void proveWithinLease(Path path) {
        try {
            Path real = path.toRealPath(LinkOption.NOFOLLOW_LINKS);
            if (!real.startsWith(leaseRoot) || real.equals(transferRoot))
                throw new IllegalArgumentException("transfer path escapes lease");
        }
        catch (IOException exception) {
            throw new IllegalArgumentException("transfer path is unavailable", exception);
        }
    }

    private static String[] relativeParts(String value) {
        if (value == null || value.length() == 0 || value.length() > 4096
                || value.startsWith("/") || value.indexOf('\\') >= 0
                || value.indexOf('\0') >= 0)
            throw new IllegalArgumentException("transfer path is invalid");
        String[] parts = value.split("/", -1);
        for (String part : parts) {
            if (part.length() == 0 || ".".equals(part) || "..".equals(part))
                throw new IllegalArgumentException("transfer path is invalid");
        }
        return parts;
    }
}
