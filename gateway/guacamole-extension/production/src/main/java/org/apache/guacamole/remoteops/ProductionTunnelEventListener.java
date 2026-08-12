package org.apache.guacamole.remoteops;

import java.util.UUID;
import java.util.concurrent.Executors;
import java.util.concurrent.ScheduledExecutorService;
import java.util.concurrent.ThreadFactory;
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

    private static final long DEFAULT_STATUS_POLL_MILLIS = 2000L;
    private static final int STATUS_WORKER_THREADS = 4;
    private static final ScheduledExecutorService STATUS_EXECUTOR =
            Executors.newScheduledThreadPool(STATUS_WORKER_THREADS, new ThreadFactory() {
                @Override
                public Thread newThread(Runnable runnable) {
                    Thread thread = new Thread(runnable, "remote-ops-session-status");
                    thread.setDaemon(true);
                    return thread;
                }
            });

    private final ExtensionGateway gateway;
    private final String ticketCookieName;
    private final String sessionCookieName;
    private final SessionRevocationMonitor revocationMonitor = new SessionRevocationMonitor();
    private final SessionStatusScheduler statusScheduler;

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
        statusScheduler = new SessionStatusScheduler(
                STATUS_EXECUTOR,
                runtime == null
                        ? DEFAULT_STATUS_POLL_MILLIS
                        : runtime.getSessionStatusPollMillis());
    }

    /** Injectable constructor used by local contract tests. */
    public ProductionTunnelEventListener(
            ExtensionGateway gateway, String ticketCookieName, String sessionCookieName) {
        this(
                gateway,
                ticketCookieName,
                sessionCookieName,
                STATUS_EXECUTOR,
                DEFAULT_STATUS_POLL_MILLIS);
    }

    /**
     * Injectable lifecycle boundary for contract tests.  Production always
     * uses the daemon scheduler above; tests can provide a bounded executor
     * and a short interval without bypassing the listener itself.
     */
    ProductionTunnelEventListener(
            ExtensionGateway gateway,
            String ticketCookieName,
            String sessionCookieName,
            ScheduledExecutorService executor,
            long intervalMillis) {
        if (gateway == null || ticketCookieName == null || sessionCookieName == null)
            throw new IllegalArgumentException("listener configuration is invalid");
        this.gateway = gateway;
        this.ticketCookieName = ticketCookieName;
        this.sessionCookieName = sessionCookieName;
        this.statusScheduler = new SessionStatusScheduler(
                executor, intervalMillis);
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
        if (disconnect)
            stopStatusChecks(tunnelId);
        try {
            gateway.sendEvent(
                    cookies.getTicket(),
                    cookies.getBrowserSession(),
                    disconnect ? "disconnect" : "connect",
                    tunnelId,
                    disconnect ? "unknown" : null);
            if (!disconnect)
                startStatusChecks(tunnel, tunnelId, cookies);
        }
        catch (Exception ignored) {
            // The Gateway persists the event before returning success.  If the
            // request cannot be accepted, fail closed rather than inventing a
            // local success that could leave an active lease untracked.
            throw new GuacamoleException("Remote Ops event sink failed");
        }
    }

    private void startStatusChecks(
            final GuacamoleTunnel tunnel, UUID tunnelId, final CookieClaims cookies) {
        final Runnable check = new Runnable() {
            @Override
            public void run() {
                boolean closed = revocationMonitor.checkOnce(
                        gateway,
                        cookies.getTicket(),
                        cookies.getBrowserSession(),
                        new SessionRevocationMonitor.TunnelControl() {
                            @Override
                            public void close() throws Exception {
                                tunnel.close();
                            }
                        });
                if (closed)
                    stopStatusChecks(tunnelId);
            }
        };
        // Prove the session status immediately.  A tunnel can close before
        // the configured interval elapses; without this first check the
        // close event cancels the scheduled task and the Gateway sees zero
        // session-status requests for the entire lifecycle.
        check.run();
        if (statusScheduler.isClosed(tunnelId))
            return;
        // watch() replaces an existing task for duplicate connect events.  Do
        // not call stop() here: stop permanently marks a tunnel closed and
        // would make the first poll a no-op, leaving force-release unable to
        // close the live Guacamole tunnel.
        statusScheduler.watch(tunnelId, check);
    }

    private void stopStatusChecks(UUID tunnelId) {
        statusScheduler.stop(tunnelId);
    }
}
