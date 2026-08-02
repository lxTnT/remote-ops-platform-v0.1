/*
 * P2-003B LOCAL POC ONLY.
 *
 * This listener intentionally delegates durability, authentication, retry,
 * and deduplication to an injected sink. Guacamole listeners do not provide a
 * durable outbox. The class exists to make that boundary executable in tests.
 */
package org.apache.guacamole.p2_003b;

import java.util.UUID;
import org.apache.guacamole.GuacamoleException;
import org.apache.guacamole.net.GuacamoleTunnel;
import org.apache.guacamole.net.auth.Credentials;
import org.apache.guacamole.net.event.CredentialEvent;
import org.apache.guacamole.net.event.TunnelCloseEvent;
import org.apache.guacamole.net.event.TunnelConnectEvent;
import org.apache.guacamole.net.event.TunnelEvent;
import org.apache.guacamole.net.event.listener.Listener;

/**
 * Maps Guacamole tunnel events to an internal event payload without assuming
 * a private Guacamole API.
 */
public final class ControlledTunnelEventListener implements Listener {

    /** Optional synthetic parameter used only to demonstrate a reason fallback. */
    public static final String DISCONNECT_REASON = "remote_disconnect_reason";

    private final EventSink sink;

    /**
     * Public no-argument constructor required by the Guacamole extension
     * manifest. The POC intentionally refuses to send anything until a real
     * sink is injected by a test/container; it never creates an HTTP client or
     * reads a secret.
     */
    public ControlledTunnelEventListener() {
        this(new EventSink() {
            @Override
            public void send(EventRecord event) throws Exception {
                throw new IllegalStateException(
                        "P2-003B POC sink is not configured");
            }
        });
    }

    public ControlledTunnelEventListener(EventSink sink) {
        if (sink == null)
            throw new IllegalArgumentException("sink is required");
        this.sink = sink;
    }

    @Override
    public void handleEvent(Object event) throws GuacamoleException {

        final EventRecord record;
        if (event instanceof TunnelConnectEvent)
            record = map("connect", (TunnelConnectEvent) event, false);
        else if (event instanceof TunnelCloseEvent)
            record = map("disconnect", (TunnelCloseEvent) event, true);
        else
            return;

        try {
            sink.send(record);
        }
        catch (Exception e) {
            // Guacamole 1.6.0 documents that an exception from a listener can
            // veto the in-progress tunnel action. This is intentionally
            // fail-closed; reliable retries belong to the Gateway/API outbox.
            throw new GuacamoleException("P2-003B event sink failed", e);
        }
    }

    private EventRecord map(String type, TunnelEvent event, boolean close)
            throws GuacamoleException {

        GuacamoleTunnel tunnel = event.getTunnel();
        if (tunnel == null || tunnel.getUUID() == null)
            throw new GuacamoleException("Tunnel event has no tunnel UUID");

        if (!(event instanceof CredentialEvent))
            throw new GuacamoleException("Tunnel event has no credentials");

        Credentials credentials = ((CredentialEvent) event).getCredentials();
        if (credentials == null)
            throw new GuacamoleException("Tunnel event has no credentials");

        String launchReference = credentials.getParameter(
                ControlledClaimAuthenticationProvider.LAUNCH_REFERENCE);
        String leaseId = credentials.getParameter(
                ControlledClaimAuthenticationProvider.LEASE_ID);
        String connectionId = credentials.getParameter(
                ControlledClaimAuthenticationProvider.CONNECTION_ID);

        if (isBlank(launchReference) || isBlank(leaseId)
                || isBlank(connectionId))
            throw new GuacamoleException("Tunnel event claim is incomplete");

        // TunnelCloseEvent has no reason field in the 1.6.0 public API. The
        // optional value below is only a caller-provided fallback parameter.
        String reason = close ? credentials.getParameter(DISCONNECT_REASON) : null;
        String eventKey = close
                ? "disconnect:" + tunnel.getUUID().toString()
                : "connect:" + leaseId + ":" + launchReference + ":"
                        + tunnel.getUUID().toString();

        return new EventRecord(type, eventKey, tunnel.getUUID(), connectionId,
                launchReference, leaseId, reason);
    }

    private static boolean isBlank(String value) {
        return value == null || value.trim().isEmpty();
    }

    /** Boundary where the real P2-003C outbox/HTTP client would be injected. */
    public interface EventSink {
        void send(EventRecord event) throws Exception;
    }

    /** Immutable event payload emitted by the POC listener. */
    public static final class EventRecord {

        private final String type;
        private final String eventKey;
        private final UUID tunnelUuid;
        private final String connectionId;
        private final String launchReference;
        private final String leaseId;
        private final String reason;

        public EventRecord(String type, String eventKey, UUID tunnelUuid,
                String connectionId, String launchReference, String leaseId,
                String reason) {
            this.type = type;
            this.eventKey = eventKey;
            this.tunnelUuid = tunnelUuid;
            this.connectionId = connectionId;
            this.launchReference = launchReference;
            this.leaseId = leaseId;
            this.reason = reason;
        }

        public String getType() {
            return type;
        }

        public String getEventKey() {
            return eventKey;
        }

        public UUID getTunnelUuid() {
            return tunnelUuid;
        }

        public String getConnectionId() {
            return connectionId;
        }

        public String getLaunchReference() {
            return launchReference;
        }

        public String getLeaseId() {
            return leaseId;
        }

        public String getReason() {
            return reason;
        }
    }

}
