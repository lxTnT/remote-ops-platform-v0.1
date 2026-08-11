package org.apache.guacamole.remoteops;

import java.util.UUID;

/** Narrow seam between the Guacamole extension and the controlled Gateway. */
public interface ExtensionGateway {

    RedeemResult redeem(String ticket, String browserSession, String catalogDigest) throws Exception;

    String sessionStatus(String ticket, String browserSession) throws Exception;

    void sendEvent(
            String ticket,
            String browserSession,
            String eventType,
            UUID guacamoleSessionId,
            String disconnectReason) throws Exception;
}
