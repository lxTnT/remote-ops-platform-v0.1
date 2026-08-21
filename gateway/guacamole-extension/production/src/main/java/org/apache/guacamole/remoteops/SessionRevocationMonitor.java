package org.apache.guacamole.remoteops;

import org.slf4j.Logger;
import org.slf4j.LoggerFactory;

/** Performs one fail-closed status check for an active Guacamole tunnel. */
final class SessionRevocationMonitor {

    private static final Logger LOGGER =
            LoggerFactory.getLogger(SessionRevocationMonitor.class);

    interface TunnelControl {
        void close() throws Exception;
    }

    boolean checkOnce(
            ExtensionGateway gateway,
            String ticket,
            String browserSession,
            TunnelControl tunnel) {
        try {
            LOGGER.info("REMOTE_OPS_SESSION_STATUS_REQUEST");
            String status = gateway.sessionStatus(ticket, browserSession);
            if (!"REVOKED".equals(status) && !"EXPIRED".equals(status))
                return false;
            LOGGER.info("REMOTE_OPS_SESSION_STATUS_REVOKED action=TUNNEL_CLOSE");
            tunnel.close();
            return true;
        }
        catch (Exception ignored) {
            // An unavailable status channel cannot prove that the external
            // session is gone. Keep the tunnel/lease in its current state;
            // the next poll retries and the API remains RELEASING.
            LOGGER.warn("REMOTE_OPS_SESSION_STATUS_FAILED reason=STATUS_REQUEST_FAILED");
            return false;
        }
    }
}
