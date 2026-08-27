/* FE012-04 POC ONLY. */
package org.apache.guacamole.remoteops.poc;

import java.io.IOException;
import java.nio.ByteBuffer;
import java.nio.charset.StandardCharsets;
import java.nio.channels.FileChannel;
import java.nio.file.Files;
import java.nio.file.LinkOption;
import java.nio.file.Path;
import java.nio.file.Paths;
import java.nio.file.StandardOpenOption;

/** Structured JSONL audit sink for the isolated POC lifecycle. */
public class Fe01204AuditStore implements AutoCloseable {

    private final Path path;
    private final boolean configured;
    /** Open once at initialization; persist never resolves or reopens path. */
    private final FileChannel channel;

    /**
     * The default is intentionally unavailable unless an explicit POC audit
     * path is configured. It never silently writes to process temp or a formal
     * deployment directory.
     */
    public Fe01204AuditStore() {
        this(configuredDefaultPath());
    }

    /**
     * Compatibility constructor for injected test sinks and explicit local
     * paths. Runtime settings use {@link #withinRoot(Path, Path)} so the audit
     * file is bound to the controlled POC root before opening.
     */
    public Fe01204AuditStore(Path path) {
        this(path, tryOpen(path));
    }

    private Fe01204AuditStore(Path path, FileChannel channel) {
        this.path = path;
        this.channel = channel;
        this.configured = path != null && channel != null;
    }

    /** Open a long-lived audit channel after validating root and target. */
    static Fe01204AuditStore withinRoot(Path controlledRoot, Path auditPath)
            throws IOException {
        if (controlledRoot == null || auditPath == null)
            throw new IOException("POC audit root and path are required");
        Path requestedRoot = controlledRoot.toAbsolutePath().normalize();
        if (!Files.isDirectory(requestedRoot, LinkOption.NOFOLLOW_LINKS)
                || Files.isSymbolicLink(requestedRoot))
            throw new IOException("POC audit root is not a real directory");
        Path root = requestedRoot.toRealPath();
        if (!requestedRoot.equals(root))
            throw new IOException("POC audit root must not contain symlinks");
        Path requested = auditPath.toAbsolutePath().normalize();
        if (!requested.startsWith(root))
            throw new IOException("POC audit path escapes the controlled root");
        Path parent = requested.getParent();
        if (parent == null || !Files.isDirectory(parent, LinkOption.NOFOLLOW_LINKS))
            throw new IOException("POC audit parent is not a real directory");
        Path realParent = parent.toRealPath();
        if (!realParent.equals(parent) || !realParent.startsWith(root))
            throw new IOException("POC audit parent escapes the controlled root");
        if (Files.isSymbolicLink(requested)
                || (Files.exists(requested, LinkOption.NOFOLLOW_LINKS)
                    && !Files.isRegularFile(requested, LinkOption.NOFOLLOW_LINKS)))
            throw new IOException("POC audit path must be a regular non-symlink file");
        return new Fe01204AuditStore(requested, openNoFollow(requested));
    }

    static Fe01204AuditStore unavailable() {
        return new Fe01204AuditStore(null, null);
    }

    public synchronized void persist(Fe01204TransferEventBridge.TransferEvent event)
            throws IOException {
        if (event == null)
            throw new IllegalArgumentException("audit event is required");
        if (!configured)
            throw new IOException("POC audit path is not configured");
        validate(event);
        String line = "{"
                + "\"event\":" + Fe01204JsonCodec.quote(event.getKind().name())
                + ",\"lease_id\":" + Fe01204JsonCodec.quote(event.getContext().getLeaseId())
                + ",\"operator_id\":" + Fe01204JsonCodec.quote(event.getContext().getOperatorId())
                + ",\"transfer_id\":" + Fe01204JsonCodec.quote(event.getContext().getTransferId())
                + ",\"direction\":" + Fe01204JsonCodec.quote(event.getContext().getDirection().name())
                + ",\"extension\":" + Fe01204JsonCodec.quote(event.getContext().getExtension())
                + ",\"filename_sha256\":" + Fe01204JsonCodec.quote(
                        event.getContext().getFileNameDigest())
                + ",\"bytes\":" + event.getByteCount()
                + ",\"reason\":" + Fe01204JsonCodec.quote(event.getReasonCode())
                + "}\n";
        ByteBuffer bytes = ByteBuffer.wrap(line.getBytes(StandardCharsets.UTF_8));
        while (bytes.hasRemaining())
            channel.write(bytes);
        channel.force(true);
    }

    @Override
    public synchronized void close() throws IOException {
        if (channel != null)
            channel.close();
    }

    public Path getPath() {
        return path;
    }

    private static Path configuredDefaultPath() {
        String value = System.getProperty("remoteops.fe01204.poc.audit.path");
        if (value == null || value.trim().isEmpty())
            value = System.getenv("REMOTE_OPS_FE01204_POC_AUDIT_PATH");
        return value == null || value.trim().isEmpty()
                ? null : Paths.get(value.trim());
    }

    private static FileChannel tryOpen(Path path) {
        if (path == null)
            return null;
        try {
            return openNoFollow(path.toAbsolutePath().normalize());
        }
        catch (IOException ignored) {
            return null;
        }
    }

    private static FileChannel openNoFollow(Path path)
            throws IOException {
        Path parent = path.getParent();
        if (parent != null && !Files.isDirectory(parent, LinkOption.NOFOLLOW_LINKS))
            throw new IOException("POC audit parent is not a real directory");
        if (Files.isSymbolicLink(path))
            throw new IOException("POC audit path must not be a symlink");
        return FileChannel.open(path, StandardOpenOption.CREATE,
                StandardOpenOption.WRITE, StandardOpenOption.APPEND,
                LinkOption.NOFOLLOW_LINKS);
    }

    private static void validate(Fe01204TransferEventBridge.TransferEvent event)
            throws IOException {
        if (event.getKind() == null || event.getContext() == null
                || event.getContext().getDirection() == null)
            throw new IOException("audit event is incomplete");
        if (event.getByteCount() < 0)
            throw new IOException("audit byte count is invalid");
        rejectControls(event.getContext().getLeaseId(), "lease_id");
        rejectControls(event.getContext().getOperatorId(), "operator_id");
        rejectControls(event.getContext().getTransferId(), "transfer_id");
        rejectControls(event.getReasonCode(), "reason");
    }

    private static void rejectControls(String value, String field) throws IOException {
        if (value == null || value.trim().isEmpty())
            throw new IOException("audit " + field + " is missing");
        for (int index = 0; index < value.length(); index++) {
            if (Character.isISOControl(value.charAt(index)))
                throw new IOException("audit " + field + " contains a control character");
        }
    }

}
