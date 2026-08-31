/*
 * FE012-04 POC ONLY. This provider is deliberately absent from the
 * production manifest. It proves the future dynamic-policy seam without
 * changing the formal FE-009/FE-012 runtime.
 */
package org.apache.guacamole.remoteops.poc;

import java.util.Collections;
import java.util.Map;
import java.nio.file.Files;
import org.apache.guacamole.GuacamoleException;
import org.apache.guacamole.net.auth.AuthenticatedUser;
import org.apache.guacamole.net.auth.AbstractAuthenticatedUser;
import org.apache.guacamole.net.auth.AbstractAuthenticationProvider;
import org.apache.guacamole.net.auth.Credentials;
import org.apache.guacamole.net.auth.AuthenticationProvider;
import org.apache.guacamole.net.auth.User;
import org.apache.guacamole.net.auth.UserContext;
import org.apache.guacamole.net.auth.permission.ObjectPermissionSet;
import org.apache.guacamole.net.auth.simple.SimpleUser;
import org.apache.guacamole.net.auth.simple.SimpleObjectPermissionSet;
import org.apache.guacamole.protocol.GuacamoleConfiguration;
import org.apache.guacamole.remoteops.ConnectionCatalog;
import org.apache.guacamole.remoteops.CookieClaims;


/**
 * Resolves an opaque browser handoff through a server-side lease redeemer,
 * then overlays the lease's drive policy onto a catalog configuration.
 */
public final class Fe01204AuthenticationProvider extends AbstractAuthenticationProvider {

    private final Fe01204LeaseRedeemer redeemer;
    private final ConnectionCatalog catalog;
    private final String ticketCookieName;
    private final String sessionCookieName;
    private final Fe01204AuditStore auditStore;
    private final Fe01204CompanionMonitor companionMonitor;
    private final Fe01204AuditStartFault auditStartFault;

    /** Public no-argument constructor required by Guacamole extension loading. */
    public Fe01204AuthenticationProvider() {
        this(loadRuntimeDependencies(), "remote_ops_guacamole_ticket",
                "remote_ops_browser_session");
    }

    public Fe01204AuthenticationProvider(
            Fe01204LeaseRedeemer redeemer,
            ConnectionCatalog catalog,
            String ticketCookieName,
            String sessionCookieName) {
        this(redeemer, catalog, ticketCookieName, sessionCookieName,
                new Fe01204AuditStore());
    }

    Fe01204AuthenticationProvider(
            Fe01204LeaseRedeemer redeemer,
            ConnectionCatalog catalog,
            String ticketCookieName,
            String sessionCookieName,
            Fe01204AuditStore auditStore) {
        if (redeemer == null || catalog == null || ticketCookieName == null
                || sessionCookieName == null || auditStore == null)
            throw new IllegalArgumentException("POC provider configuration is invalid");
        this.redeemer = redeemer;
        this.catalog = catalog;
        this.ticketCookieName = ticketCookieName;
        this.sessionCookieName = sessionCookieName;
        this.auditStore = auditStore;
        this.companionMonitor = null;
        this.auditStartFault = () -> null;
    }

    private Fe01204AuthenticationProvider(RuntimeDependencies dependencies,
            String ticketCookieName, String sessionCookieName) {
        if (dependencies == null || ticketCookieName == null || sessionCookieName == null)
            throw new IllegalArgumentException("POC provider runtime arguments are required");
        this.redeemer = dependencies.redeemer;
        this.catalog = dependencies.catalog;
        this.ticketCookieName = ticketCookieName;
        this.sessionCookieName = sessionCookieName;
        this.auditStore = dependencies.auditStore;
        this.companionMonitor = dependencies.monitor;
        this.auditStartFault = dependencies.auditStartFault;
    }

    @Override
    public String getIdentifier() {
        return "remote-ops-fe012-04-poc";
    }

    public Map<String, GuacamoleConfiguration> getAuthorizedConfigurations(
            Credentials credentials) throws GuacamoleException {
        try {
            ResolvedConnection resolved = resolve(credentials);
            if (resolved == null)
                return null;
            return Collections.singletonMap(resolved.result.getConnectionId(), resolved.configuration);
        }
        catch (Exception ignored) {
            // An unavailable or malformed POC redeemer must not expose a
            // catalog entry or partially configured connection.
            return null;
        }
    }

    @Override
    public AuthenticatedUser authenticateUser(Credentials credentials)
            throws GuacamoleException {
        try {
            ResolvedConnection resolved = resolve(credentials);
            return resolved == null ? null
                    : new Fe01204AuthenticatedUser(this, credentials, resolved);
        }
        catch (Exception ignored) {
            return null;
        }
    }

    @Override
    public UserContext getUserContext(AuthenticatedUser authenticatedUser)
            throws GuacamoleException {
        if (authenticatedUser == null || authenticatedUser.getCredentials() == null)
            return null;
        try {
            ResolvedConnection resolved = authenticatedUser instanceof Fe01204AuthenticatedUser
                    ? ((Fe01204AuthenticatedUser) authenticatedUser).resolved
                    : resolve(authenticatedUser.getCredentials());
            if (resolved == null)
                return null;
            final String connectionIdentifier = resolved.result.getConnectionId();
            // AbstractUserContext already builds ROOT from the connection
            // directory.  The connection tree endpoint additionally filters
            // children by the opaque user's effective connection permissions,
            // so grant exactly one READ permission and nothing else.
            User user = new SimpleUser(authenticatedUser.getIdentifier()) {
                @Override
                public ObjectPermissionSet getConnectionPermissions()
                        throws GuacamoleException {
                    return new SimpleObjectPermissionSet(
                            Collections.singleton(connectionIdentifier));
                }
            };
            Fe01204TransferProtocol protocol = new Fe01204TransferProtocol(
                    resolved.result.getDrivePolicy(),
                    new Fe01204TransferEventBridge(auditStore),
                    resolved.result.getLeaseId(),
                    authenticatedUser.getIdentifier(),
                    System::nanoTime,
                    Fe01204TransferInterpreter.DEFAULT_METADATA_TERMINAL_CAPACITY,
                    Fe01204TransferInterpreter.DEFAULT_METADATA_TERMINAL_TTL_NANOS,
                    Fe01204TransferDiagnostics.loggingSink(),
                    auditStartFault);
            Fe01204Connection connection = new Fe01204Connection(
                    resolved.result.getConnectionId(),
                    resolved.result.getConnectionId(),
                    resolved.configuration,
                    protocol);
            return new Fe01204UserContext(this, user, connection);
        }
        catch (Exception ignored) {
            return null;
        }
    }

    private ResolvedConnection resolve(Credentials credentials) throws Exception {
        if (redeemer == null || catalog == null)
            return null;
        CookieClaims cookies = CookieClaims.fromCredentials(
                credentials, ticketCookieName, sessionCookieName);
        if (cookies == null)
            return null;
        Fe01204RedeemResult result = redeemer.redeem(
                cookies.getTicket(), cookies.getBrowserSession());
        if (result == null)
            return null;
        GuacamoleConfiguration configuration = catalog.configurationFor(
                result.getConnectionId());
        if (configuration == null)
            return null;
        result.getDrivePolicy().apply(configuration);
        // Keep one redacted policy snapshot per fresh lease after the final
        // Guacamole configuration has been assembled.  A failure to record
        // this diagnostic keeps the POC provider fail-closed.
        if (auditStore.isConfigured())
            auditStore.persistPolicySnapshot(result, configuration);
        return new ResolvedConnection(result, configuration);
    }

    private static RuntimeDependencies loadRuntimeDependencies() {
        try {
            Fe01204RuntimeSettings settings = Fe01204RuntimeSettings.fromEnvironment();
            if (!Files.isRegularFile(settings.getCatalogPath())
                    || !Files.isReadable(settings.getCatalogPath()))
                throw new IllegalStateException("POC catalog is not readable");
            return new RuntimeDependencies(
                    new Fe01204RedeemClient(settings),
                    ConnectionCatalog.from(settings.getCatalogPath()),
                    Fe01204AuditStore.withinRoot(settings.getRuntimeRoot(),
                            settings.getAuditPath()),
                    Fe01204CompanionMonitor.start(settings),
                    settings.getAuditFaultGenerationPath() == null
                            ? () -> null
                            : new Fe01204AuditStartFaultInjector(
                                    settings.getAuditFaultGenerationPath()));
        }
        catch (Exception exception) {
            // Guacamole must still be able to instantiate the extension
            // class.  An unavailable explicit runtime is fail-closed: no
            // throwing fake redeemer and no empty catalog are exposed.
            return RuntimeDependencies.unavailable();
        }
    }

    private static final class RuntimeDependencies {
        private final Fe01204LeaseRedeemer redeemer;
        private final ConnectionCatalog catalog;
        private final Fe01204AuditStore auditStore;
        private final Fe01204CompanionMonitor monitor;
        private final Fe01204AuditStartFault auditStartFault;

        private RuntimeDependencies(Fe01204LeaseRedeemer redeemer,
                ConnectionCatalog catalog, Fe01204AuditStore auditStore,
                Fe01204CompanionMonitor monitor,
                Fe01204AuditStartFault auditStartFault) {
            this.redeemer = redeemer;
            this.catalog = catalog;
            this.auditStore = auditStore;
            this.monitor = monitor;
            this.auditStartFault = auditStartFault;
        }

        private static RuntimeDependencies unavailable() {
            return new RuntimeDependencies(null, null, Fe01204AuditStore.unavailable(), null,
                    () -> null);
        }
    }

    private static final class ResolvedConnection {
        private final Fe01204RedeemResult result;
        private final GuacamoleConfiguration configuration;

        private ResolvedConnection(Fe01204RedeemResult result,
                GuacamoleConfiguration configuration) {
            this.result = result;
            this.configuration = configuration;
        }
    }

    private static final class Fe01204AuthenticatedUser extends AbstractAuthenticatedUser {
        private final AuthenticationProvider authenticationProvider;
        private final Credentials credentials;
        private final ResolvedConnection resolved;

        private Fe01204AuthenticatedUser(AuthenticationProvider authenticationProvider,
                Credentials credentials, ResolvedConnection resolved) {
            this.authenticationProvider = authenticationProvider;
            this.credentials = credentials;
            this.resolved = resolved;
            String username = credentials == null ? null : credentials.getUsername();
            setIdentifier(username == null || username.trim().isEmpty()
                    ? java.util.UUID.randomUUID().toString() : username);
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
            return java.util.Collections.emptySet();
        }
    }
}
