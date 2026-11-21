package org.apache.guacamole.remoteops;

import java.util.Collections;
import java.util.Date;
import java.util.Map;
import java.util.UUID;
import org.apache.guacamole.GuacamoleException;
import org.apache.guacamole.net.GuacamoleTunnel;
import org.apache.guacamole.net.auth.AbstractAuthenticatedUser;
import org.apache.guacamole.net.auth.AbstractAuthenticationProvider;
import org.apache.guacamole.net.auth.AbstractConnection;
import org.apache.guacamole.net.auth.AuthenticatedUser;
import org.apache.guacamole.net.auth.AuthenticationProvider;
import org.apache.guacamole.net.auth.Credentials;
import org.apache.guacamole.net.auth.User;
import org.apache.guacamole.net.auth.UserContext;
import org.apache.guacamole.net.auth.permission.ObjectPermissionSet;
import org.apache.guacamole.net.auth.simple.SimpleObjectPermissionSet;
import org.apache.guacamole.net.auth.simple.SimpleUser;
import org.apache.guacamole.protocol.GuacamoleClientInformation;
import org.apache.guacamole.protocol.GuacamoleConfiguration;

/**
 * Production authentication provider for an authenticated browser handoff.
 *
 * <p>Redeem resolves one lease-frozen policy, then the returned connection
 * creates a real guacd socket and decorates it with the formal protocol
 * interpreter. No POC companion, synthetic lease, or filesystem audit store
 * is reachable from this provider.</p>
 */
public final class ProductionAuthenticationProvider extends AbstractAuthenticationProvider {

    private final ExtensionGateway gateway;
    private final ConnectionCatalog catalog;
    private final String ticketCookieName;
    private final String sessionCookieName;
    private final int transferStatusPollMillis;
    private final boolean collaborationEnabled;

    /** Guacamole extension manifest constructor. */
    public ProductionAuthenticationProvider() {
        RuntimeSettings runtime = null;
        try {
            runtime = RuntimeSettings.load();
        }
        catch (Exception ignored) {
            // An incomplete runtime remains loadable but exposes no connection.
        }
        gateway = runtime == null ? null : runtime.getGateway();
        catalog = runtime == null ? null : runtime.getCatalog();
        ticketCookieName = runtime == null
                ? RuntimeSettings.DEFAULT_TICKET_COOKIE : runtime.getTicketCookieName();
        sessionCookieName = runtime == null
                ? RuntimeSettings.DEFAULT_SESSION_COOKIE : runtime.getSessionCookieName();
        transferStatusPollMillis = runtime == null
                ? 2000 : runtime.getTransferStatusPollMillis();
        collaborationEnabled = runtime != null && runtime.isCollaborationEnabled();
    }

    /** Injectable constructor used by local contract tests. */
    public ProductionAuthenticationProvider(
            ExtensionGateway gateway,
            ConnectionCatalog catalog,
            String ticketCookieName,
            String sessionCookieName) {
        this(gateway, catalog, ticketCookieName, sessionCookieName, false);
    }

    ProductionAuthenticationProvider(
            ExtensionGateway gateway,
            ConnectionCatalog catalog,
            String ticketCookieName,
            String sessionCookieName,
            boolean collaborationEnabled) {
        if (gateway == null || catalog == null || ticketCookieName == null
                || sessionCookieName == null)
            throw new IllegalArgumentException("provider configuration is invalid");
        this.gateway = gateway;
        this.catalog = catalog;
        this.ticketCookieName = ticketCookieName;
        this.sessionCookieName = sessionCookieName;
        this.transferStatusPollMillis = 2000;
        this.collaborationEnabled = collaborationEnabled;
    }

    @Override
    public String getIdentifier() {
        return "remote-ops-controlled";
    }

    public Map<String, GuacamoleConfiguration> getAuthorizedConfigurations(
            Credentials credentials) throws GuacamoleException {
        ResolvedConnection resolved = resolve(credentials);
        if (resolved == null)
            return null;
        if (resolved.grant != null)
            return Collections.emptyMap();
        return Collections.singletonMap(resolved.result.getConnectionId(), resolved.configuration);
    }

    @Override
    public AuthenticatedUser authenticateUser(Credentials credentials)
            throws GuacamoleException {
        ResolvedConnection resolved = resolve(credentials);
        return resolved == null ? null
                : new ProductionAuthenticatedUser(this, credentials, resolved);
    }

    @Override
    public UserContext getUserContext(AuthenticatedUser authenticatedUser)
            throws GuacamoleException {
        if (authenticatedUser == null || authenticatedUser.getCredentials() == null)
            return null;
        try {
            ResolvedConnection resolved = authenticatedUser instanceof ProductionAuthenticatedUser
                    ? ((ProductionAuthenticatedUser) authenticatedUser).resolved
                    : resolve(authenticatedUser.getCredentials());
            if (resolved == null)
                return null;
            final String connectionIdentifier = resolved.grant == null
                    ? resolved.result.getConnectionId() : resolved.grant.collaborationId.toString();
            User user = new SimpleUser(authenticatedUser.getIdentifier()) {
                @Override
                public ObjectPermissionSet getConnectionPermissions()
                        throws GuacamoleException {
                    return new SimpleObjectPermissionSet(
                            Collections.singleton(connectionIdentifier));
                }
            };
            CookieClaims cookies = CookieClaims.fromCredentials(
                    authenticatedUser.getCredentials(), ticketCookieName, sessionCookieName);
            if (cookies == null)
                return null;
            if (resolved.grant != null) {
                return new LeaseTransferUserContext(this, user,
                        new CollaborationConnection(connectionIdentifier, resolved.grant, cookies));
            }
            final LeaseDrivePolicy policy = resolved.result.getDrivePolicy();
            final String ticket = cookies.getTicket();
            final String browserSession = cookies.getBrowserSession();
            final String operatorId = authenticatedUser.getIdentifier();
            final UUID leaseId = resolved.result.getLeaseId();
            final boolean killSwitch = resolved.result.isKillSwitchEnabled();
            final boolean policyEnabled = policy.isUploadEnabled() || policy.isDownloadEnabled();
            final boolean trackCollaboration = collaborationEnabled && !policyEnabled
                    && resolved.result.isCollaborationTracking();
            LeaseTransferRegistry.initializeLease(leaseId.toString(), !killSwitch && policyEnabled);
            return new LeaseTransferUserContext(
                    this,
                    user,
                    new LeaseTransferConnection(
                            connectionIdentifier,
                            connectionIdentifier,
                            resolved.configuration,
                            guacamoleSessionId -> {
                                LeaseTransferPathResolver pathResolver = null;
                                if (policy.getDrivePath() != null) {
                                    try {
                                        pathResolver = LeaseTransferPathResolver.fromDrivePath(
                                                policy.getDrivePath());
                                    }
                                    catch (IllegalArgumentException ignored) {
                                        // Keep RDP available.  Each own file
                                        // stream will fail closed on path proof.
                                        pathResolver = LeaseTransferPathResolver.unavailable();
                                    }
                                }
                                LeaseTransferStatusMonitor monitor =
                                        new LeaseTransferStatusMonitor(
                                                leaseId.toString(), gateway, ticket,
                                                browserSession,
                                                ProductionTunnelEventListener
                                                        .transferStatusExecutor(),
                                                transferStatusPollMillis);
                                return new LeaseTransferProtocol(
                                        policy,
                                        new LeaseTransferEventBridge(
                                                gateway, ticket, browserSession, guacamoleSessionId),
                                        leaseId.toString(),
                                        operatorId,
                                        pathResolver,
                                        monitor);
                            }, gateway, trackCollaboration ? cookies : null));
        }
        catch (Exception ignored) {
            return null;
        }
    }

    private ResolvedConnection resolve(Credentials credentials) {
        if (gateway == null || catalog == null)
            return null;
        CookieClaims cookies = CookieClaims.fromCredentials(
                credentials, ticketCookieName, sessionCookieName);
        if (cookies == null)
            return null;
        try {
            RedeemResult result;
            try {
                result = gateway.redeem(cookies.getTicket(), cookies.getBrowserSession(),
                        catalog.getDigest());
            }
            catch (HttpGatewayClient.HttpStatusException deniedOrdinary) {
                // Collaboration tickets live in a separate namespace. A
                // valid ordinary redeem never needs a collaboration request.
                if (!collaborationEnabled || deniedOrdinary.statusCode() != 409)
                    return null;
                CollaborationWire.Grant grant = gateway.collaborationRedeem(cookies,
                        catalog.getDigest());
                return grant != null && CollaborationRuntime.INSTANCE.owns(grant)
                        ? new ResolvedConnection(grant) : null;
            }
            if (result == null || !result.getExpiresAt().isAfter(java.time.Instant.now()))
                return null;
            GuacamoleConfiguration configuration = catalog.configurationFor(
                    result.getConnectionId());
            if (configuration == null)
                return null;
            result.getDrivePolicy().apply(configuration);
            return new ResolvedConnection(result, configuration);
        }
        catch (Exception ignored) {
            // Invalid, expired, or unavailable upstream state never exposes a
            // partially configured Guacamole connection.
            return null;
        }
    }

    private static final class ResolvedConnection {
        private final RedeemResult result;
        private final GuacamoleConfiguration configuration;
        private final CollaborationWire.Grant grant;

        private ResolvedConnection(RedeemResult result, GuacamoleConfiguration configuration) {
            this.result = result;
            this.configuration = configuration;
            this.grant = null;
        }

        private ResolvedConnection(CollaborationWire.Grant grant) {
            this.result = null;
            this.configuration = null;
            this.grant = grant;
        }
    }

    private static final class CollaborationConnection extends AbstractConnection {

        private final CollaborationWire.Grant grant;
        private final CookieClaims cookies;
        private volatile GuacamoleTunnel activeTunnel;
        private volatile long lastActive;


        CollaborationConnection(String identifier, CollaborationWire.Grant grant,
                CookieClaims cookies) {
            this.grant = grant;
            this.cookies = cookies;
            setIdentifier(identifier);
            setName("RemoteOps");
            setParentIdentifier("ROOT");
            setConfiguration(new GuacamoleConfiguration());
        }

        @Override
        public GuacamoleTunnel connect(GuacamoleClientInformation information,
                Map<String, String> tokens) throws GuacamoleException {
            GuacamoleTunnel tunnel = CollaborationRuntime.INSTANCE.openParticipant(grant, cookies,
                    information == null ? new GuacamoleClientInformation() : information);
            activeTunnel = tunnel;
            lastActive = System.currentTimeMillis();
            return tunnel;
        }

        @Override
        public int getActiveConnections() {
            GuacamoleTunnel tunnel = activeTunnel;
            return tunnel != null && tunnel.isOpen() ? 1 : 0;
        }

        @Override
        public Date getLastActive() {
            return lastActive == 0 ? null : new Date(lastActive);
        }

        @Override
        public Map<String, String> getAttributes() {
            return Collections.emptyMap();
        }

        @Override
        public void setAttributes(Map<String, String> attributes) {
            // This scope has no editable connection properties.
        }
    }

    private static final class ProductionAuthenticatedUser extends AbstractAuthenticatedUser {
        private final AuthenticationProvider authenticationProvider;
        private final Credentials credentials;
        private final ResolvedConnection resolved;

        private ProductionAuthenticatedUser(AuthenticationProvider authenticationProvider,
                Credentials credentials, ResolvedConnection resolved) {
            this.authenticationProvider = authenticationProvider;
            this.credentials = credentials;
            this.resolved = resolved;
            String username = credentials == null ? null : credentials.getUsername();
            setIdentifier(username == null || username.trim().isEmpty()
                    ? UUID.randomUUID().toString() : username);
        }

        @Override
        public AuthenticationProvider getAuthenticationProvider() {
            return authenticationProvider;
        }

        @Override
        public Credentials getCredentials() {
            return credentials;
        }

        @Override
        public java.util.Set<String> getEffectiveUserGroups() {
            return Collections.emptySet();
        }
    }
}
