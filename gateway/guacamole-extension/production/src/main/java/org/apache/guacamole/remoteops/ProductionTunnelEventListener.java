package org.apache.guacamole.remoteops;

import java.util.UUID;
import org.apache.guacamole.GuacamoleException;
import org.apache.guacamole.net.GuacamoleTunnel;
import org.apache.guacamole.net.auth.Credentials;
import org.apache.guacamole.net.event.CredentialEvent;
import org.apache.guacamole.net.event.TunnelCloseEvent;
import org.apache.guacamole.net.event.TunnelConnectEvent;
import org.apache.guacamole.net.event.TunnelEvent;
import org.apache.guacamole.net.event.listener.Listener;

/** Sends authenticated tunnel lifecycle events to the Gateway outbox seam. */
public final class ProductionTunnelEventListener implements Listener {

    private final ExtensionGateway gateway;
    private final String ticketCookieName;
    private final String sessionCookieName;

    /** Guacamole extension manifest constructor. */
    public ProductionTunnelEventListener() {
        RuntimeSettings runtime = null;
        try {
            runtime = RuntimeSettings.load();
        }
        catch (Exception ignored) {
            // A missing/invalid runtime configuration is handled as a closed
            // event sink in handleEvent.
        }
        gateway = runtime == null ? null : runtime.getGateway();
        ticketCookieName = runtime == null
                ? RuntimeSettings.DEFAULT_TICKET_COOKIE : runtime.getTicketCookieName();
        sessionCookieName = runtime == null
                ? RuntimeSettings.DEFAULT_SESSION_COOKIE : runtime.getSessionCookieName();
    }

    /** Injectable constructor used by local contract tests. */
    public ProductionTunnelEventListener(
            ExtensionGateway gateway, String ticketCookieName, String sessionCookieName) {
        this.gateway = gateway;
        this.ticketCookieName = ticketCookieName;
        this.sessionCookieName = sessionCookieName;
    }

    @Override
    public void handleEvent(Object event) throws GuacamoleException {
        if (!(event instanceof TunnelConnectEvent) && !(event instanceof TunnelCloseEvent))
            return;
        if (gateway == null)
            throw new GuacamoleException("Remote Ops event sink is not configured");
        if (!(event instanceof TunnelEvent) || !(event instanceof CredentialEvent))
            throw new GuacamoleException("Tunnel event credentials are missing");
        TunnelEvent tunnelEvent = (TunnelEvent) event;
        GuacamoleTunnel tunnel = tunnelEvent.getTunnel();
        if (tunnel == null || tunnel.getUUID() == null)
            throw new GuacamoleException("Tunnel event has no tunnel UUID");
        Credentials credentials = ((CredentialEvent) event).getCredentials();
        CookieClaims cookies = CookieClaims.fromCredentials(
                credentials, ticketCookieName, sessionCookieName);
        if (cookies == null)
            throw new GuacamoleException("Tunnel event browser cookies are missing");
        boolean disconnect = event instanceof TunnelCloseEvent;
        UUID tunnelId = tunnel.getUUID();
        try {
            gateway.sendEvent(
                    cookies.getTicket(),
                    cookies.getBrowserSession(),
                    disconnect ? "disconnect" : "connect",
                    tunnelId,
                    disconnect ? "unknown" : null);
        }
        catch (Exception ignored) {
            // The Gateway persists the event before returning success.  If the
            // request cannot be accepted, fail closed rather than inventing a
            // local success that could leave an active lease untracked.
            throw new GuacamoleException("Remote Ops event sink failed");
        }
    }
}
