/* FE012-04 POC ONLY. */
package org.apache.guacamole.remoteops.poc;

import java.io.IOException;
import java.nio.charset.StandardCharsets;
import java.nio.file.Files;
import java.nio.file.Path;
import java.nio.file.Paths;
import java.nio.file.StandardOpenOption;

/** Structured JSONL audit sink for the isolated POC lifecycle. */
public class Fe01204AuditStore {

    private final Path path;
    private final boolean configured;

    /**
     * The default is intentionally unavailable unless an explicit POC audit
     * path is configured.  It never silently writes to the process temp or a
     * formal deployment directory.
     */
    public Fe01204AuditStore() {
        this(configuredDefaultPath());
    }

    public Fe01204AuditStore(Path path) {
        this.path = path;
        this.configured = path != null;
    }

    static Fe01204AuditStore unavailable() {
        return new Fe01204AuditStore(null);
    }

    public synchronized void persist(Fe01204TransferEventBridge.TransferEvent event)
            throws IOException {
        if (event == null)
            throw new IllegalArgumentException("audit event is required");
        if (!configured)
            throw new IOException("POC audit path is not configured");
        validate(event);
        Path parent = path.getParent();
        if (parent != null)
            Files.createDirectories(parent);
        String line = "{"
                + "\"event\":" + json(event.getKind().name())
                + ",\"lease_id\":" + json(event.getContext().getLeaseId())
                + ",\"operator_id\":" + json(event.getContext().getOperatorId())
                + ",\"transfer_id\":" + json(event.getContext().getTransferId())
                + ",\"direction\":" + json(event.getContext().getDirection().name())
                + ",\"extension\":" + json(event.getContext().getExtension())
                + ",\"filename_sha256\":" + json(
                        event.getContext().getFileNameDigest())
                + ",\"bytes\":" + event.getByteCount()
                + ",\"reason\":" + json(event.getReasonCode())
                + "}\n";
        Files.write(path, line.getBytes(StandardCharsets.UTF_8),
                StandardOpenOption.CREATE, StandardOpenOption.WRITE,
                StandardOpenOption.APPEND);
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

    private static String json(String value) {
        StringBuilder result = new StringBuilder("\"");
        for (int index = 0; index < value.length(); index++) {
            char character = value.charAt(index);
            switch (character) {
                case '"': result.append("\\\""); break;
                case '\\': result.append("\\\\"); break;
                case '\b': result.append("\\b"); break;
                case '\f': result.append("\\f"); break;
                case '\n': result.append("\\n"); break;
                case '\r': result.append("\\r"); break;
                case '\t': result.append("\\t"); break;
                default:
                    if (character < 0x20)
                        result.append(String.format("\\u%04x", (int) character));
                    else
                        result.append(character);
            }
        }
        return result.append('"').toString();
    }
}
