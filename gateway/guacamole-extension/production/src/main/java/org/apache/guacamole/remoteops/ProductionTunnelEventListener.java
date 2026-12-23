package org.apache.guacamole.remoteops;

import java.util.UUID;
import java.util.concurrent.ConcurrentHashMap;
import java.util.concurrent.ConcurrentMap;
import java.util.concurrent.Executor;
import java.util.concurrent.Executors;
import java.util.concurrent.ScheduledExecutorService;
import java.util.concurrent.ScheduledThreadPoolExecutor;
import java.util.concurrent.ThreadFactory;
import org.apache.guacamole.GuacamoleException;
import org.apache.guacamole.net.GuacamoleTunnel;
import org.apache.guacamole.net.auth.Credentials;
import org.apache.guacamole.net.event.CredentialEvent;
import org.apache.guacamole.net.event.TunnelCloseEvent;
import org.apache.guacamole.net.event.TunnelConnectEvent;
import org.apache.guacamole.net.event.TunnelEvent;
import org.apache.guacamole.net.event.UserEvent;
import org.apache.guacamole.net.event.listener.Listener;
import org.slf4j.Logger;
import org.slf4j.LoggerFactory;

/** Sends authenticated tunnel lifecycle events to the Gateway outbox seam. */
public final class ProductionTunnelEventListener implements Listener {

    private static final Logger LOGGER =
            LoggerFactory.getLogger(ProductionTunnelEventListener.class);

    private static final long DEFAULT_STATUS_POLL_MILLIS = 2000L;
    private static final long AUTHORIZATION_GRACE_MILLIS = 15000L;
    private static final int MAX_DISCONNECT_DELIVERY_ATTEMPTS = 3;
    private static final long DISCONNECT_RETRY_DELAY_MILLIS = 50L;
    private static final int STATUS_WORKER_THREADS = 4;
    private static final ScheduledExecutorService STATUS_EXECUTOR =
            Executors.newScheduledThreadPool(STATUS_WORKER_THREADS, daemon("remote-ops-session-status"));
    private static final ScheduledThreadPoolExecutor AUTHORIZATION_TIMER =
            new ScheduledThreadPoolExecutor(1, daemon("remote-ops-session-deadline"));
    private static final Executor AUTHORIZATION_CLOSER =
            Executors.newCachedThreadPool(daemon("remote-ops-session-close"));

    static {
        AUTHORIZATION_TIMER.setRemoveOnCancelPolicy(true);
    }

    private static ThreadFactory daemon(String name) {
        return runnable -> {
            Thread thread = new Thread(runnable, name);
            thread.setDaemon(true);
            return thread;
        };
    }

    static ScheduledExecutorService transferStatusExecutor() {
        return STATUS_EXECUTOR;
    }

    private final ExtensionGateway gateway;
    private final String ticketCookieName;
    private final String sessionCookieName;
    private final SessionRevocationMonitor revocationMonitor;
    private final SessionStatusScheduler statusScheduler;
    private final boolean enforceFreshness;
    private final ConcurrentMap<UUID, SessionAuthorizationWatchdog> watchdogs =
            new ConcurrentHashMap<>();

    /** Guacamole extension manifest constructor. */
    public ProductionTunnelEventListener() {
        RuntimeSettings runtime = null;
        try {
            runtime = RuntimeSettings.load();
        }
        catch (Exception ignored) {
            // A missing/invalid runtime configuration is handled as a closed
            // event sink in handleEvent.
            LOGGER.warn("REMOTE_OPS_LISTENER_INIT status=DISABLED reason=RUNTIME_CONFIG");
        }
        gateway = runtime == null ? null : runtime.getGateway();
        ticketCookieName = runtime == null
                ? RuntimeSettings.DEFAULT_TICKET_COOKIE : runtime.getTicketCookieName();
        sessionCookieName = runtime == null
                ? RuntimeSettings.DEFAULT_SESSION_COOKIE : runtime.getSessionCookieName();
        enforceFreshness = runtime != null && runtime.isHospitalAccessEnforced();
        revocationMonitor = new SessionRevocationMonitor(enforceFreshness);
        statusScheduler = new SessionStatusScheduler(
                STATUS_EXECUTOR,
                runtime == null
                        ? DEFAULT_STATUS_POLL_MILLIS
                        : runtime.getSessionStatusPollMillis());
        LOGGER.info("REMOTE_OPS_LISTENER_REGISTERED status={}",
                runtime == null ? "DISABLED" : "READY");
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
        this.enforceFreshness = false;
        this.revocationMonitor = new SessionRevocationMonitor();
        this.statusScheduler = new SessionStatusScheduler(
                executor, intervalMillis);
    }

    @Override
    public void handleEvent(Object event) throws GuacamoleException {
        if (!(event instanceof TunnelConnectEvent) && !(event instanceof TunnelCloseEvent))
            return;
        try {
            handleTunnelEvent(event);
        }
        catch (GuacamoleException | RuntimeException rejected) {
            if (event instanceof TunnelConnectEvent)
                closeRejectedTunnel(((TunnelConnectEvent) event).getTunnel());
            throw rejected;
        }
    }

    private static void closeRejectedTunnel(GuacamoleTunnel tunnel) {
        if (tunnel == null)
            return;
        try {
            tunnel.close();
            LOGGER.info("REMOTE_OPS_CONNECT_CLEANUP result=CLOSED");
        }
        catch (GuacamoleException | RuntimeException failure) {
            LOGGER.warn("REMOTE_OPS_CONNECT_CLEANUP result=UNCONFIRMED");
        }
    }

    private void handleTunnelEvent(Object event) throws GuacamoleException {
        boolean disconnect = event instanceof TunnelCloseEvent;
        LOGGER.info("REMOTE_OPS_EVENT_RECEIVED type={}", disconnect ? "disconnect" : "connect");
        if (gateway == null) {
            LOGGER.warn("REMOTE_OPS_EVENT_REJECTED reason=LISTENER_NOT_READY");
            throw new GuacamoleException("Remote Ops event sink is not configured");
        }
        if (!(event instanceof TunnelEvent) || !(event instanceof CredentialEvent))
            throw new GuacamoleException("Tunnel event credentials are missing");
        TunnelEvent tunnelEvent = (TunnelEvent) event;
        GuacamoleTunnel tunnel = tunnelEvent.getTunnel();
        if (tunnel == null || tunnel.getUUID() == null)
            throw new GuacamoleException("Tunnel event has no tunnel UUID");
        UUID tunnelId = tunnel.getUUID();
        // Guacamole can wrap the concrete tunnel before publishing an event.
        // Only the server-provided UUID may resolve an already-owned handle.
        CollaborationRuntime runtime = CollaborationRuntime.INSTANCE;
        CollaborationRuntime.ParticipantTunnel participant = runtime.participantForEvent(tunnelId);
        if (participant != null) {
            if (disconnect)
                participant.close();
            else
                participant.connected();
            return;
        }
        if (runtime.wasClosedForEvent(tunnelId)) {
            if (!disconnect)
                throw new GuacamoleException("The collaboration transport has ended");
            stopStatusChecks(tunnelId);
            return;
        }
        if (disconnect && enforceFreshness)
            stopStatusChecks(tunnelId);
        CollaborationRuntime.Original original = runtime.originalForEvent(tunnelId);
        if (disconnect && original != null && !original.beginClosing()) {
            stopStatusChecks(tunnelId);
            original.close();
            return;
        }
        Credentials credentials = ((CredentialEvent) event).getCredentials();
        CookieClaims cookies = CookieClaims.fromCredentials(
                credentials, ticketCookieName, sessionCookieName);
        if (cookies == null && event instanceof UserEvent) {
            org.apache.guacamole.net.auth.AuthenticatedUser authenticatedUser =
                    ((UserEvent) event).getAuthenticatedUser();
            if (authenticatedUser != null) {
                cookies = CookieClaims.fromCredentials(
                        authenticatedUser.getCredentials(),
                        ticketCookieName,
                        sessionCookieName);
            }
        }
        if (cookies == null) {
            LOGGER.warn("REMOTE_OPS_EVENT_REJECTED reason=MISSING_BROWSER_COOKIES");
            throw new GuacamoleException("Tunnel event browser cookies are missing");
        }
        if (disconnect)
            stopStatusChecks(tunnelId);
        try {
            if (disconnect) {
                CookieClaims terminalCookies = cookies;
                if (original == null) {
                    sendDisconnectEvent(cookies.getTicket(), cookies.getBrowserSession(), tunnelId);
                }
                else {
                    original.closeBeforeLegacyEvent(() -> sendDisconnectEvent(
                            terminalCookies.getTicket(), terminalCookies.getBrowserSession(), tunnelId));
                }
            }
            else {
                gateway.sendEvent(
                        cookies.getTicket(),
                        cookies.getBrowserSession(),
                        "connect",
                        tunnelId,
                        null);
            }
            if (!disconnect) {
                if (original != null)
                    original.connected();
                startStatusChecks(tunnel, tunnelId, cookies, original);
            }
            LOGGER.info("REMOTE_OPS_EVENT_ACCEPTED type={}",
                    disconnect ? "disconnect" : "connect");
        }
        catch (Exception ignored) {
            // The Gateway persists the event before returning success.  If the
            // request cannot be accepted, fail closed rather than inventing a
            // local success that could leave an active lease untracked.
            throw new GuacamoleException("Remote Ops event sink failed");
        }
    }

    /**
     * Deliver a close event with a small, typed retry budget.  The HTTP client
     * deliberately exposes one attempt for this endpoint so that the listener
     * owns the terminal-event retry policy and can fail closed after a fixed
     * number of attempts.  A 409 is a security/domain rejection and is never
     * retried; transport failures and retryable HTTP statuses are temporary.
     */
    private void sendDisconnectEvent(
            String ticket,
            String browserSession,
            UUID tunnelId) throws Exception {
        Exception last = null;
        for (int attempt = 0; attempt < MAX_DISCONNECT_DELIVERY_ATTEMPTS; attempt++) {
            try {
                gateway.sendTerminalDisconnect(ticket, browserSession, tunnelId, "unknown");
                return;
            }
            catch (ExtensionGateway.TerminalEventDeliveryException exception) {
                if (!exception.isRetryable()) {
                    LOGGER.warn(
                            "REMOTE_OPS_EVENT_DELIVERY_FAILED type=disconnect "
                                    + "outcome=REJECTED reason=NON_RETRYABLE");
                    throw exception;
                }
                last = exception;
            }
            catch (Exception exception) {
                LOGGER.warn(
                        "REMOTE_OPS_EVENT_DELIVERY_FAILED type=disconnect "
                                + "outcome=REJECTED reason=NON_RETRYABLE");
                throw exception;
            }

            if (attempt + 1 == MAX_DISCONNECT_DELIVERY_ATTEMPTS) {
                LOGGER.warn(
                        "REMOTE_OPS_EVENT_DELIVERY_FAILED type=disconnect "
                                + "outcome=RETRY_EXHAUSTED");
                throw last == null
                        ? ExtensionGateway.TerminalEventDeliveryException.retryable(
                                new Exception("terminal event delivery failed"))
                        : last;
            }
            try {
                Thread.sleep(DISCONNECT_RETRY_DELAY_MILLIS * (attempt + 1));
            }
            catch (InterruptedException exception) {
                Thread.currentThread().interrupt();
                throw exception;
            }
        }
        throw ExtensionGateway.TerminalEventDeliveryException.retryable(
                new Exception("terminal event delivery failed"));
    }

    private void startStatusChecks(
            final GuacamoleTunnel tunnel, UUID tunnelId, final CookieClaims cookies,
            final CollaborationRuntime.Original original) {
        if (enforceFreshness) {
            startScopedStatusChecks(tunnel, tunnelId, cookies, original);
            return;
        }
        final Runnable check = new Runnable() {
            @Override
            public void run() {
                if (original != null && original.isPromoted()) {
                    stopStatusChecks(tunnelId);
                    return;
                }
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
        LOGGER.info("REMOTE_OPS_STATUS_POLL_STARTED");
        check.run();
        if (statusScheduler.isClosed(tunnelId))
            return;
        // watch() replaces an existing task for duplicate connect events.  Do
        // not call stop() here: stop permanently marks a tunnel closed and
        // would make the first poll a no-op, leaving force-release unable to
        // close the live Guacamole tunnel.
        statusScheduler.watch(tunnelId, check);
    }

    private void startScopedStatusChecks(GuacamoleTunnel tunnel, UUID tunnelId, CookieClaims cookies,
            CollaborationRuntime.Original original) {
        if (statusScheduler.isClosed(tunnelId))
            return;
        SessionAuthorizationWatchdog watchdog = new SessionAuthorizationWatchdog(
                AUTHORIZATION_TIMER, AUTHORIZATION_CLOSER, AUTHORIZATION_GRACE_MILLIS, () -> {
                    if (original == null || original.beginOrdinaryRevocation())
                        tunnel.close();
                    stopStatusChecks(tunnelId);
                });
        // Duplicate connect events cannot replace a running watch or renew its initial grace.
        if (watchdogs.putIfAbsent(tunnelId, watchdog) != null)
            return;
        if (original != null)
            original.cancelOrdinaryMonitorOnPromotion(() -> stopStatusChecks(tunnelId));
        if (statusScheduler.isClosed(tunnelId)) {
            stopStatusChecks(tunnelId);
            return;
        }
        watchdog.start();
        Runnable check = () -> {
            if (!statusScheduler.isClosed(tunnelId)) {
                revocationMonitor.checkOnce(gateway, cookies.getTicket(),
                        cookies.getBrowserSession(), watchdog::revoke, watchdog::observeActive);
            }
        };
        LOGGER.info("REMOTE_OPS_STATUS_POLL_STARTED");
        check.run();
        statusScheduler.watch(tunnelId, check);
    }

    private void stopStatusChecks(UUID tunnelId) {
        statusScheduler.stop(tunnelId);
        SessionAuthorizationWatchdog watchdog = watchdogs.remove(tunnelId);
        if (watchdog != null)
            watchdog.cancel();
    }
}
