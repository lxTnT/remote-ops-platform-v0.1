package org.apache.guacamole.remoteops;

import java.util.UUID;

/**
 * Production audit boundary for protocol-observed transfer state.
 *
 * <p>The interpreter calls this bridge before forwarding a file start and
 * after each terminal transition.  The bridge sends only an irreversible
 * filename digest to the control plane; the raw display name never crosses
 * the extension boundary.</p>
 */
public final class LeaseTransferEventBridge {

    private final Sink sink;

    /** Injectable sink used by focused protocol tests. */
    public LeaseTransferEventBridge(Sink sink) {
        if (sink == null)
            throw new IllegalArgumentException("transfer event sink is required");
        this.sink = sink;
    }

    /** Production bridge which emits authenticated events to the Gateway. */
    public LeaseTransferEventBridge(
            final ExtensionGateway gateway,
            final String browserTicket,
            final String browserSession,
            final UUID guacamoleSessionId) {
        this(new Sink() {
            @Override
            public void emit(EventContext context, EventKind kind, long byteCount,
                    String reasonCode) throws Exception {
                gateway.sendTransferEvent(
                        browserTicket,
                        browserSession,
                        String.valueOf(guacamoleSessionId),
                        context.getTransferId(),
                        context.getDirection().name(),
                        kind.wireStatus(),
                        byteCount,
                        context.getExtension(),
                        reasonCode,
                        context.getFileNameDigest());
            }
        });
        if (gateway == null || browserTicket == null || browserSession == null
                || guacamoleSessionId == null)
            throw new IllegalArgumentException("transfer event gateway arguments are required");
    }

    public void start(EventContext context) throws Exception {
        emit(context, EventKind.START, 0L, "TRANSFER_STARTED");
    }

    public void complete(EventContext context, long byteCount) throws Exception {
        complete(context, byteCount, false);
    }

    void complete(EventContext context, long byteCount, boolean sawBlob) throws Exception {
        emit(context, EventKind.COMPLETE, byteCount, byteCount > 0 ? "TRANSFER_COMPLETED"
                : sawBlob ? "TRANSFER_ZERO_BYTES" : "TRANSFER_NO_BLOB");
    }

    public void fail(EventContext context, String reasonCode) throws Exception {
        fail(context, reasonCode, 0L);
    }

    void fail(EventContext context, String reasonCode, long byteCount) throws Exception {
        emit(context, EventKind.FAIL, byteCount, requiredReason(reasonCode));
    }

    public void cancel(EventContext context) throws Exception {
        emit(context, EventKind.CANCEL, 0L, "TRANSFER_CANCELLED");
    }

    public void cancel(EventContext context, String reasonCode) throws Exception {
        cancel(context, reasonCode, 0L);
    }

    void cancel(EventContext context, String reasonCode, long byteCount) throws Exception {
        emit(context, EventKind.CANCEL, byteCount, requiredReason(reasonCode));
    }

    private void emit(EventContext context, EventKind kind, long byteCount, String reason)
            throws Exception {
        if (context == null || kind == null)
            throw new IllegalArgumentException("transfer event context is required");
        if (byteCount < 0)
            throw new IllegalArgumentException("byte count cannot be negative");
        sink.emit(context, kind, byteCount, reason);
    }

    private static String requiredReason(String value) {
        if (value == null || value.trim().isEmpty()
                || !value.trim().matches("[A-Za-z0-9_.:-]{1,96}"))
            throw new IllegalArgumentException("reason code is invalid");
        return value.trim();
    }

    public interface Sink {
        void emit(EventContext context, EventKind kind, long byteCount, String reasonCode)
                throws Exception;
    }

    public enum Direction { UPLOAD, DOWNLOAD }

    public enum EventKind {
        START("STARTED"),
        COMPLETE("COMPLETED"),
        FAIL("FAILED"),
        CANCEL("CANCELLED");

        private final String wireStatus;

        EventKind(String wireStatus) {
            this.wireStatus = wireStatus;
        }

        String wireStatus() {
            return wireStatus;
        }
    }

    /**
     * Immutable business-transfer context; no raw file name or protocol
     * stream number is accepted.
     */
    public static final class EventContext {

        private final String leaseId;
        private final String operatorId;
        private final String transferId;
        private final Direction direction;
        private final String extension;
        private final String fileNameDigest;

        public EventContext(String leaseId, String operatorId, String transferId,
                Direction direction, String extension, String fileNameDigest) {
            this.leaseId = requiredToken(leaseId, "lease id");
            this.operatorId = requiredToken(operatorId, "operator id");
            this.transferId = requiredToken(transferId, "transfer id");
            if (direction == null)
                throw new IllegalArgumentException("direction is required");
            this.direction = direction;
            this.extension = requiredToken(extension, "extension");
            this.fileNameDigest = requiredToken(fileNameDigest, "file name digest");
            if (!this.fileNameDigest.matches("[0-9a-f]{64}"))
                throw new IllegalArgumentException("file name digest is invalid");
        }

        public String getLeaseId() { return leaseId; }
        public String getOperatorId() { return operatorId; }
        public String getTransferId() { return transferId; }
        public Direction getDirection() { return direction; }
        public String getExtension() { return extension; }
        public String getFileNameDigest() { return fileNameDigest; }
    }

    private static String requiredToken(String value, String name) {
        if (value == null || value.trim().isEmpty())
            throw new IllegalArgumentException(name + " is required");
        for (int index = 0; index < value.length(); index++) {
            if (Character.isISOControl(value.charAt(index)))
                throw new IllegalArgumentException(name + " contains a control character");
        }
        return value.trim();
    }
}
