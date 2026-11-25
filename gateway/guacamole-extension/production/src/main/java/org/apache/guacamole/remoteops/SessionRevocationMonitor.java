package org.apache.guacamole.remoteops;

import java.util.function.LongConsumer;
import org.slf4j.Logger;
import org.slf4j.LoggerFactory;

/** Performs one fail-closed status check for an active Guacamole tunnel. */
final class SessionRevocationMonitor {

    private static final Logger LOGGER =
            LoggerFactory.getLogger(SessionRevocationMonitor.class);
    private final boolean requirePermissionEvidence;

    SessionRevocationMonitor() {
        this(false);
    }

    SessionRevocationMonitor(boolean requirePermissionEvidence) {
        this.requirePermissionEvidence = requirePermissionEvidence;
    }

    interface TunnelControl {
        void close() throws Exception;
    }

    boolean checkOnce(
            ExtensionGateway gateway,
            String ticket,
            String browserSession,
            TunnelControl tunnel) {
        return checkOnce(gateway, ticket, browserSession, tunnel, ignored -> { });
    }

    boolean checkOnce(
            ExtensionGateway gateway,
            String ticket,
            String browserSession,
            TunnelControl tunnel,
            LongConsumer observeActive) {
        String status;
        long observationStarted = System.nanoTime();
        try {
            LOGGER.info("REMOTE_OPS_SESSION_STATUS_REQUEST");
            status = gateway.sessionStatus(ticket, browserSession);
        }
        catch (Exception ignored) {
            LOGGER.warn("REMOTE_OPS_SESSION_STATUS_FAILED reason=STATUS_REQUEST_FAILED");
            if (!requirePermissionEvidence)
                return false;
            status = "UNAVAILABLE";
        }
        if ("ACTIVE".equals(status)) {
            observeActive.accept(observationStarted);
            return false;
        }
        boolean mustClose = requirePermissionEvidence
                ? !"ACTIVE".equals(status)
                : "REVOKED".equals(status) || "EXPIRED".equals(status);
        if (!mustClose)
            return false;
        try {
            LOGGER.info("REMOTE_OPS_SESSION_STATUS_REVOKED action=TUNNEL_CLOSE");
            tunnel.close();
            return true;
        }
        catch (Exception ignored) {
            LOGGER.warn("REMOTE_OPS_SESSION_STATUS_FAILED reason=TUNNEL_CLOSE_FAILED");
            return false;
        }
    }
}
