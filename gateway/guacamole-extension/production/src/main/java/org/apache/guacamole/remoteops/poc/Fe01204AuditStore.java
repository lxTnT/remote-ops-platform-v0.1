/* FE012-04 POC ONLY. */
package org.apache.guacamole.remoteops.poc;

import java.io.IOException;
import java.nio.charset.StandardCharsets;
import java.nio.file.Files;
import java.nio.file.Path;
import java.nio.file.Paths;
import java.nio.file.StandardOpenOption;

/** Small durable append-only audit sink for the POC. */
public class Fe01204AuditStore {

    private final Path path;

    public Fe01204AuditStore() {
        this(Paths.get(System.getProperty(
                "remoteops.fe01204.audit.path",
                Paths.get(System.getProperty("java.io.tmpdir"),
                        "remoteops-fe01204-audit.log").toString())));
    }

    public Fe01204AuditStore(Path path) {
        if (path == null)
            throw new IllegalArgumentException("audit path is required");
        this.path = path;
    }

    public synchronized void persist(Fe01204TransferEventBridge.TransferEvent event)
            throws IOException {
        if (event == null)
            throw new IllegalArgumentException("audit event is required");
        Path parent = path.getParent();
        if (parent != null)
            Files.createDirectories(parent);
        String line = event.getKind().name()
                + "|lease=" + event.getContext().getLeaseId()
                + "|operator=" + event.getContext().getOperatorId()
                + "|transfer=" + event.getContext().getTransferId()
                + "|direction=" + event.getContext().getDirection().name()
                + "|extension=" + event.getContext().getExtension()
                + "|filename_sha256=" + event.getContext().getFileNameDigest()
                + "|bytes=" + event.getByteCount()
                + "|reason=" + event.getReasonCode() + "\n";
        Files.write(path, line.getBytes(StandardCharsets.UTF_8),
                StandardOpenOption.CREATE, StandardOpenOption.WRITE,
                StandardOpenOption.APPEND);
    }

    public Path getPath() {
        return path;
    }
}
