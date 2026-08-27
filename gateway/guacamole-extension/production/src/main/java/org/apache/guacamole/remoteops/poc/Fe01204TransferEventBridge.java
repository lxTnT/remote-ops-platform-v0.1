/* FE012-04 POC ONLY. */
package org.apache.guacamole.remoteops.poc;

/**
 * Emits transfer lifecycle events from the Guacamole protocol decorator.
 * This is deliberately a concrete audit boundary: the POC does not infer
 * events from a filesystem watcher and does not expose raw filenames.
 */
public final class Fe01204TransferEventBridge {

    private final Fe01204AuditStore auditStore;

    public Fe01204TransferEventBridge() {
        this(new Fe01204AuditStore());
    }

    public Fe01204TransferEventBridge(Fe01204AuditStore auditStore) {
        if (auditStore == null)
            throw new IllegalArgumentException("audit store is required");
        this.auditStore = auditStore;
    }

    public void start(EventContext context) throws Exception {
        emit(context, EventKind.START, 0L, "TRANSFER_STARTED");
    }

    public void complete(EventContext context, long byteCount) throws Exception {
        emit(context, EventKind.COMPLETE, byteCount, "TRANSFER_COMPLETED");
    }

    public void fail(EventContext context, String reasonCode) throws Exception {
        emit(context, EventKind.FAIL, 0L, requiredReason(reasonCode));
    }

    public void cancel(EventContext context) throws Exception {
        emit(context, EventKind.CANCEL, 0L, "TRANSFER_CANCELLED");
    }

    public void cancel(EventContext context, String reasonCode) throws Exception {
        emit(context, EventKind.CANCEL, 0L, requiredReason(reasonCode));
    }

    private void emit(EventContext context, EventKind kind, long byteCount, String reason)
            throws Exception {
        if (context == null)
            throw new IllegalArgumentException("event context is required");
        if (byteCount < 0)
            throw new IllegalArgumentException("byte count cannot be negative");
        auditStore.persist(new TransferEvent(context, kind, byteCount, reason));
    }

    private static String requiredReason(String value) {
        if (value == null || value.trim().isEmpty())
            throw new IllegalArgumentException("reason code is required");
        for (int index = 0; index < value.length(); index++) {
            if (Character.isISOControl(value.charAt(index)))
                throw new IllegalArgumentException("reason code contains a control character");
        }
        String reason = value.trim();
        if (!reason.matches("[A-Za-z0-9_.:-]{1,96}"))
            throw new IllegalArgumentException("reason code is invalid");
        return reason;
    }

    public enum Direction {
        UPLOAD,
        DOWNLOAD
    }

    public enum EventKind {
        START,
        COMPLETE,
        FAIL,
        CANCEL
    }

    /** No raw filename is accepted; the caller supplies only an irreversible digest. */
    public static final class EventContext {

        private final String leaseId;
        private final String operatorId;
        private final String transferId;
        private final Direction direction;
        private final String extension;
        private final String fileNameDigest;

        public EventContext(
                String leaseId,
                String operatorId,
                String transferId,
                Direction direction,
                String extension,
                String fileNameDigest) {
            this.leaseId = requiredToken(leaseId, "lease id");
            this.operatorId = requiredToken(operatorId, "operator id");
            this.transferId = requiredToken(transferId, "transfer id");
            this.direction = direction;
            this.extension = requiredToken(extension, "extension");
            this.fileNameDigest = requiredToken(fileNameDigest, "file name digest");
            if (direction == null)
                throw new IllegalArgumentException("direction is required");
            if (!fileNameDigest.matches("[0-9a-fA-F]{64}"))
                throw new IllegalArgumentException("file name digest is invalid");
        }

        public String getLeaseId() {
            return leaseId;
        }

        public String getOperatorId() {
            return operatorId;
        }

        public String getTransferId() {
            return transferId;
        }

        public Direction getDirection() {
            return direction;
        }

        public String getExtension() {
            return extension;
        }

        public String getFileNameDigest() {
            return fileNameDigest;
        }
    }

    public static final class TransferEvent {

        private final EventContext context;
        private final EventKind kind;
        private final long byteCount;
        private final String reasonCode;

        private TransferEvent(EventContext context, EventKind kind, long byteCount,
                String reasonCode) {
            this.context = context;
            this.kind = kind;
            this.byteCount = byteCount;
            this.reasonCode = reasonCode;
        }

        public EventContext getContext() {
            return context;
        }

        public EventKind getKind() {
            return kind;
        }

        public long getByteCount() {
            return byteCount;
        }

        public String getReasonCode() {
            return reasonCode;
        }
    }

    private static String requiredToken(String value, String name) {
        if (value == null || value.trim().isEmpty())
            throw new IllegalArgumentException(name + " is required");
        for (int index = 0; index < value.length(); index++) {
            if (Character.isISOControl(value.charAt(index)))
                throw new IllegalArgumentException(name + " contains a control character");
        }
        String normalized = value.trim();
        return normalized;
    }
}
