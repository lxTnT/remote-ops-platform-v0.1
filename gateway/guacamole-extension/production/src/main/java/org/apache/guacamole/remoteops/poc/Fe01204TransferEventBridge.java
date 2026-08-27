/*
 * FE012-04 POC ONLY. This class is intentionally outside the production
 * manifest and must not be used as a formal file-transfer implementation.
 */
package org.apache.guacamole.remoteops.poc;

/**
 * Boundary for exact Guacamole upload/download protocol events.
 *
 * <p>Guacamole 1.6 tunnel lifecycle listeners do not expose file-transfer
 * start/complete/fail/cancel events. The bridge therefore rejects a missing
 * or watcher-like source rather than treating filesystem changes as events.
 * A future production seam may be injected only after a real protocol event
 * source is proven in the company Windows POC.</p>
 */
public final class Fe01204TransferEventBridge {

    private final ExactEventSource source;

    public Fe01204TransferEventBridge(ExactEventSource source) {
        this.source = source;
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

    private void emit(EventContext context, EventKind kind, long byteCount, String reason)
            throws Exception {
        requireExactSource();
        if (context == null)
            throw new IllegalArgumentException("event context is required");
        if (byteCount < 0)
            throw new IllegalArgumentException("byte count cannot be negative");
        source.emit(new TransferEvent(context, kind, byteCount, reason));
    }

    private void requireExactSource() {
        if (source == null || !source.isExact())
            throw new IllegalStateException("EXACT_EVENT_SOURCE_UNAVAILABLE");
    }

    private static String requiredReason(String value) {
        if (value == null || value.trim().isEmpty())
            throw new IllegalArgumentException("reason code is required");
        return value.trim();
    }

    /** A source must be backed by exact protocol/extension events. */
    public interface ExactEventSource {
        boolean isExact();

        void emit(TransferEvent event) throws Exception;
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
            this.leaseId = required(leaseId, "lease id");
            this.operatorId = required(operatorId, "operator id");
            this.transferId = required(transferId, "transfer id");
            this.direction = direction;
            this.extension = required(extension, "extension");
            this.fileNameDigest = required(fileNameDigest, "file name digest");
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

    private static String required(String value, String name) {
        if (value == null || value.trim().isEmpty())
            throw new IllegalArgumentException(name + " is required");
        return value.trim();
    }
}
