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
import java.security.MessageDigest;
import java.security.NoSuchAlgorithmException;
import java.util.HashSet;
import java.util.Map;
import java.util.Set;
import org.apache.guacamole.protocol.GuacamoleConfiguration;

/** Structured JSONL audit sink for the isolated POC lifecycle. */
public class Fe01204AuditStore implements AutoCloseable {

    private final Path path;
    private final boolean configured;
    /** Open once at initialization; persist never resolves or reopens path. */
    private final FileChannel channel;
    /** One policy diagnostic per lease while this provider process is alive. */
    private final Set<String> policySnapshotLeaseDigests = new HashSet<String>();
    /** Optional POC-only read-only fault seam, owned by the persist boundary. */
    private final Fe01204AuditStartFault auditStartFault;

    /**
     * The default is intentionally unavailable unless an explicit POC audit
     * path is configured. It never silently writes to process temp or a formal
     * deployment directory.
     */
    public Fe01204AuditStore() {
        this(configuredDefaultPath(), noAuditStartFault());
    }

    /**
     * Compatibility constructor for injected test sinks and explicit local
     * paths. Runtime settings use {@link #withinRoot(Path, Path)} so the audit
     * file is bound to the controlled POC root before opening.
     */
    public Fe01204AuditStore(Path path) {
        this(path, noAuditStartFault());
    }

    /** POC-only constructor binding a read-only audit fault to this sink. */
    Fe01204AuditStore(Path path, Fe01204AuditStartFault auditStartFault) {
        this(path, tryOpen(path), auditStartFault);
    }

    private Fe01204AuditStore(Path path, FileChannel channel,
            Fe01204AuditStartFault auditStartFault) {
        if (auditStartFault == null)
            throw new IllegalArgumentException("audit start fault seam is invalid");
        this.path = path;
        this.channel = channel;
        this.configured = path != null && channel != null;
        this.auditStartFault = auditStartFault;
    }

    /** Open a long-lived audit channel after validating root and target. */
    static Fe01204AuditStore withinRoot(Path controlledRoot, Path auditPath)
            throws IOException {
        return withinRoot(controlledRoot, auditPath, noAuditStartFault());
    }

    /** Open a long-lived audit channel with an optional POC fault seam. */
    static Fe01204AuditStore withinRoot(Path controlledRoot, Path auditPath,
            Fe01204AuditStartFault auditStartFault) throws IOException {
        if (controlledRoot == null || auditPath == null)
            throw new IOException("POC audit root and path are required");
        if (auditStartFault == null)
            throw new IOException("POC audit fault seam is invalid");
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
        return new Fe01204AuditStore(requested, openNoFollow(requested), auditStartFault);
    }

    static Fe01204AuditStore unavailable() {
        return new Fe01204AuditStore(null, null, noAuditStartFault());
    }

    public synchronized void persist(Fe01204TransferEventBridge.TransferEvent event)
            throws IOException {
        if (event == null)
            throw new IllegalArgumentException("audit event is required");
        if (!configured)
            throw new IOException("POC audit path is not configured");
        validate(event);
        if (event.getKind() == Fe01204TransferEventBridge.EventKind.START)
            injectAuditStartFailureIfArmed();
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

    /**
     * Persist a redacted redeem-to-configuration policy diagnostic once for a
     * fresh lease.  The line intentionally contains only an irreversible
     * lease digest, the four-value policy and boolean Guacamole parameters;
     * drive names, paths, tickets and target metadata never enter this file.
     */
    public synchronized void persistPolicySnapshot(Fe01204RedeemResult result,
            GuacamoleConfiguration configuration) throws IOException {
        if (result == null || configuration == null)
            throw new IllegalArgumentException("policy snapshot arguments are required");
        if (!configured)
            throw new IOException("POC audit path is not configured");
        String leaseDigest = sha256(result.getLeaseId());
        if (policySnapshotLeaseDigests.contains(leaseDigest))
            return;
        Fe01204DrivePolicy policy = result.getDrivePolicy();
        Map<String, String> expected = policy.toParameters();
        String enableDrive = requiredBooleanParameter(configuration, "enable-drive",
                expected.get("enable-drive"));
        String disableUpload = requiredBooleanParameter(configuration, "disable-upload",
                expected.get("disable-upload"));
        String disableDownload = requiredBooleanParameter(configuration, "disable-download",
                expected.get("disable-download"));
        String createDrivePath = requiredBooleanParameter(configuration, "create-drive-path",
                expected.get("create-drive-path"));
        String line = "{"
                + "\"event\":\"POLICY_SNAPSHOT\""
                + ",\"source\":\"COMPANION_REDEEM_TO_GUACAMOLE\""
                + ",\"lease_digest\":" + Fe01204JsonCodec.quote(leaseDigest)
                + ",\"policy\":" + Fe01204JsonCodec.quote(result.getPolicy())
                + ",\"upload_enabled\":" + policy.isUploadEnabled()
                + ",\"download_enabled\":" + policy.isDownloadEnabled()
                + ",\"enable_drive\":" + enableDrive
                + ",\"disable_upload\":" + disableUpload
                + ",\"disable_download\":" + disableDownload
                + ",\"create_drive_path\":" + createDrivePath
                + "}\n";
        ByteBuffer bytes = ByteBuffer.wrap(line.getBytes(StandardCharsets.UTF_8));
        while (bytes.hasRemaining())
            channel.write(bytes);
        channel.force(true);
        policySnapshotLeaseDigests.add(leaseDigest);
    }

    @Override
    public synchronized void close() throws IOException {
        if (channel != null)
            channel.close();
    }

    public Path getPath() {
        return path;
    }

    boolean isConfigured() {
        return configured;
    }

    private static Path configuredDefaultPath() {
        String value = System.getProperty("remoteops.fe01204.poc.audit.path");
        if (value == null || value.trim().isEmpty())
            value = System.getenv("REMOTE_OPS_FE01204_POC_AUDIT_PATH");
        return value == null || value.trim().isEmpty()
                ? null : Paths.get(value.trim());
    }

    private static Fe01204AuditStartFault noAuditStartFault() {
        return () -> null;
    }

    private void injectAuditStartFailureIfArmed() throws IOException {
        try {
            String generationDigest = auditStartFault.consumeGeneration();
            if (generationDigest != null)
                throw new Fe01204AuditStartFailure(generationDigest);
        }
        catch (Fe01204AuditStartFailure failure) {
            throw failure;
        }
        catch (IOException failure) {
            throw new Fe01204AuditStartFaultControlFailure(failure);
        }
        catch (RuntimeException failure) {
            throw new Fe01204AuditStartFaultControlFailure(failure);
        }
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

    private static String requiredBooleanParameter(GuacamoleConfiguration configuration,
            String name, String expected) throws IOException {
        String value = configuration.getParameter(name);
        if (!("true".equals(value) || "false".equals(value)) || !expected.equals(value))
            throw new IOException("policy snapshot parameter is invalid: " + name);
        return value;
    }

    private static String sha256(String value) throws IOException {
        if (value == null || value.trim().isEmpty())
            throw new IOException("policy snapshot lease is missing");
        try {
            byte[] digest = MessageDigest.getInstance("SHA-256")
                    .digest(value.getBytes(StandardCharsets.UTF_8));
            StringBuilder result = new StringBuilder(64);
            for (byte item : digest)
                result.append(String.format("%02x", item & 0xff));
            return result.toString();
        }
        catch (NoSuchAlgorithmException exception) {
            throw new IOException("SHA-256 is unavailable", exception);
        }
    }

}
