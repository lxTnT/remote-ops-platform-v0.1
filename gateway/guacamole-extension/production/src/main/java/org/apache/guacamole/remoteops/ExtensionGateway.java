package org.apache.guacamole.remoteops;

import java.util.UUID;

/** Narrow seam between the Guacamole extension and the controlled Gateway. */
public interface ExtensionGateway {

    RedeemResult redeem(String ticket, String browserSession, String catalogDigest) throws Exception;

    String sessionStatus(String ticket, String browserSession) throws Exception;

    /** Empty string is an explicit manual decision. An outage must never act like one. */
    default String guestEndpoint(CookieClaims cookies, UUID leaseId, String connectionId,
            String catalogDigest, String launchReference) throws Exception {
        throw new UnsupportedOperationException("RDP endpoint decision unavailable");
    }

    default CollaborationWire.Command collaborationPoll(UUID originalTunnel,
            UUID runtime) throws Exception {
        throw new UnsupportedOperationException("collaboration control unavailable");
    }

    default CollaborationWire.Command collaborationPoll(UUID originalTunnel,
            UUID runtime, String presence, long epoch, long remainingMillis) throws Exception {
        return collaborationPoll(originalTunnel, runtime);
    }

    default void collaborationReceipt(CollaborationWire.Receipt receipt) throws Exception {
        throw new UnsupportedOperationException("collaboration control unavailable");
    }

    default CollaborationWire.Grant collaborationRedeem(CookieClaims cookies,
            String catalogDigest) throws Exception {
        throw new UnsupportedOperationException("collaboration control unavailable");
    }

    default CollaborationWire.Authorization collaborationReserve(CollaborationWire.Grant grant,
            CookieClaims cookies) throws Exception {
        throw new UnsupportedOperationException("collaboration control unavailable");
    }

    default void collaborationOrdinaryOpen(CookieClaims cookies, UUID runtime,
            UUID transport) throws Exception {
        throw new UnsupportedOperationException("collaboration control unavailable");
    }

    default void collaborationOrdinaryEnd(CookieClaims cookies, UUID runtime,
            UUID transport, String kind) throws Exception {
        throw new UnsupportedOperationException("collaboration control unavailable");
    }

    /** Fetch uncached, versioned transfer admission state for this browser launch. */
    default TransferStatus transferStatus(String ticket, String browserSession) throws Exception {
        throw new UnsupportedOperationException("transfer status source is unavailable");
    }

    default TransferStatus collaborationTransferStatus(CookieClaims cookies, UUID runtime,
            UUID transport) throws Exception {
        throw new UnsupportedOperationException("collaboration transfer status unavailable");
    }

    void sendEvent(
            String ticket,
            String browserSession,
            String eventType,
            UUID guacamoleSessionId,
            String disconnectReason) throws Exception;

    /**
     * Deliver one terminal disconnect attempt with a typed outcome.
     *
     * <p>The default keeps existing in-process implementations source
     * compatible while ensuring that transport failures are retryable and
     * programming/domain failures are permanent.  The production HTTP client
     * overrides this method so HTTP status classes are mapped before the
     * listener applies its terminal retry budget.</p>
     */
    default void sendTerminalDisconnect(
            String ticket,
            String browserSession,
            UUID guacamoleSessionId,
            String disconnectReason) throws TerminalEventDeliveryException {
        try {
            sendEvent(ticket, browserSession, "disconnect", guacamoleSessionId, disconnectReason);
        }
        catch (TerminalEventDeliveryException exception) {
            throw exception;
        }
        catch (java.io.IOException exception) {
            throw TerminalEventDeliveryException.retryable(exception);
        }
        catch (Exception exception) {
            throw TerminalEventDeliveryException.permanent(exception);
        }
    }

    /**
     * Send one protocol-observed transfer transition.  Implementations must
     * treat the filename value as an irreversible digest, never as a display
     * name or a filesystem path.
     */
    default void sendTransferEvent(
            String ticket,
            String browserSession,
            String guacamoleSessionId,
            String transferId,
            String direction,
            String status,
            long byteCount,
            String extension,
            String reasonCode,
            String fileNameDigest) throws Exception {
        throw new UnsupportedOperationException("transfer event sink is unavailable");
    }

    default void sendCollaborationTransferEvent(CookieClaims cookies, UUID runtime, UUID transport,
            LeaseTransferEventBridge.EventContext context, LeaseTransferEventBridge.EventKind kind,
            long byteCount, String reasonCode) throws Exception {
        throw new UnsupportedOperationException("collaboration transfer event sink unavailable");
    }

    /** Typed terminal delivery classification consumed by the listener. */
    final class TerminalEventDeliveryException extends Exception {

        private final boolean retryable;

        private TerminalEventDeliveryException(
                String message, boolean retryable, Throwable cause) {
            super(message, cause);
            this.retryable = retryable;
        }

        public static TerminalEventDeliveryException retryable(Throwable cause) {
            return new TerminalEventDeliveryException(
                    "Terminal event delivery is temporarily unavailable", true, cause);
        }

        public static TerminalEventDeliveryException permanent(Throwable cause) {
            return new TerminalEventDeliveryException(
                    "Terminal event delivery was rejected", false, cause);
        }

        public boolean isRetryable() {
            return retryable;
        }
    }
}
