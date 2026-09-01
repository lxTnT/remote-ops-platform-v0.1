package org.apache.guacamole.remoteops;

import java.util.UUID;

/** Narrow seam between the Guacamole extension and the controlled Gateway. */
public interface ExtensionGateway {

    RedeemResult redeem(String ticket, String browserSession, String catalogDigest) throws Exception;

    String sessionStatus(String ticket, String browserSession) throws Exception;

    /** Fetch uncached, versioned transfer admission state for this browser launch. */
    default TransferStatus transferStatus(String ticket, String browserSession) throws Exception {
        throw new UnsupportedOperationException("transfer status source is unavailable");
    }

    void sendEvent(
            String ticket,
            String browserSession,
            String eventType,
            UUID guacamoleSessionId,
            String disconnectReason) throws Exception;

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
}
