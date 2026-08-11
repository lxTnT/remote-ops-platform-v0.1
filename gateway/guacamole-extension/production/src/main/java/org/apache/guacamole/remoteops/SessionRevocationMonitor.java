package org.apache.guacamole.remoteops;

/** Performs one fail-closed status check for an active Guacamole tunnel. */
final class SessionRevocationMonitor {

    interface TunnelControl {
        void close() throws Exception;
    }

    boolean checkOnce(
            ExtensionGateway gateway,
            String ticket,
            String browserSession,
            TunnelControl tunnel) {
        try {
            String status = gateway.sessionStatus(ticket, browserSession);
            if (!"REVOKED".equals(status) && !"EXPIRED".equals(status))
                return false;
            tunnel.close();
            return true;
        }
        catch (Exception ignored) {
            // An unavailable status channel cannot prove that the external
            // session is gone. Keep the tunnel/lease in its current state;
            // the next poll retries and the API remains RELEASING.
            return false;
        }
    }
}
