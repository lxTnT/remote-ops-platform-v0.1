package org.apache.guacamole.remoteops;

import java.util.Collections;
import java.util.Map;
import org.apache.guacamole.GuacamoleException;
import org.apache.guacamole.net.auth.Credentials;
import org.apache.guacamole.net.auth.simple.SimpleAuthenticationProvider;
import org.apache.guacamole.protocol.GuacamoleConfiguration;

/**
 * Production authentication provider for the controlled Gateway handoff.
 * Missing runtime inputs and all upstream failures return no configuration.
 */
public final class ProductionAuthenticationProvider extends SimpleAuthenticationProvider {

    private final ExtensionGateway gateway;
    private final ConnectionCatalog catalog;
    private final String ticketCookieName;
    private final String sessionCookieName;

    /** Guacamole extension manifest constructor. */
    public ProductionAuthenticationProvider() {
        RuntimeSettings runtime = null;
        try {
            runtime = RuntimeSettings.load();
        }
        catch (Exception ignored) {
            // Fail closed in getAuthorizedConfigurations; do not log secrets or
            // filesystem paths from an incomplete runtime configuration.
        }
        gateway = runtime == null ? null : runtime.getGateway();
        catalog = runtime == null ? null : runtime.getCatalog();
        ticketCookieName = runtime == null
                ? RuntimeSettings.DEFAULT_TICKET_COOKIE : runtime.getTicketCookieName();
        sessionCookieName = runtime == null
                ? RuntimeSettings.DEFAULT_SESSION_COOKIE : runtime.getSessionCookieName();
    }

    /** Injectable constructor used by local contract tests. */
    public ProductionAuthenticationProvider(
            ExtensionGateway gateway,
            ConnectionCatalog catalog,
            String ticketCookieName,
            String sessionCookieName) {
        this.gateway = gateway;
        this.catalog = catalog;
        this.ticketCookieName = ticketCookieName;
        this.sessionCookieName = sessionCookieName;
    }

    @Override
    public String getIdentifier() {
        return "remote-ops-controlled";
    }

    @Override
    public Map<String, GuacamoleConfiguration> getAuthorizedConfigurations(
            Credentials credentials) throws GuacamoleException {
        if (gateway == null || catalog == null)
            return null;
        CookieClaims cookies = CookieClaims.fromCredentials(
                credentials, ticketCookieName, sessionCookieName);
        if (cookies == null)
            return null;
        try {
            RedeemResult result = gateway.redeem(
                    cookies.getTicket(), cookies.getBrowserSession(), catalog.getDigest());
            GuacamoleConfiguration configuration = catalog.configurationFor(
                    result.getConnectionId());
            if (configuration == null)
                return null;
            return Collections.singletonMap(result.getConnectionId(), configuration);
        }
        catch (Exception ignored) {
            return null;
        }
    }
}
