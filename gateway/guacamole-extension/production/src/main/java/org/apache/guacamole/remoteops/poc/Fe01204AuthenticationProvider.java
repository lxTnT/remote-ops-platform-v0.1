/*
 * FE012-04 POC ONLY. This provider is deliberately absent from the
 * production manifest. It proves the future dynamic-policy seam without
 * changing the formal FE-009/FE-012 runtime.
 */
package org.apache.guacamole.remoteops.poc;

import java.util.Collections;
import java.util.Map;
import org.apache.guacamole.GuacamoleException;
import org.apache.guacamole.net.auth.Credentials;
import org.apache.guacamole.net.auth.simple.SimpleAuthenticationProvider;
import org.apache.guacamole.protocol.GuacamoleConfiguration;
import org.apache.guacamole.remoteops.ConnectionCatalog;
import org.apache.guacamole.remoteops.CookieClaims;

/**
 * Resolves an opaque browser handoff through a server-side lease redeemer,
 * then overlays the lease's drive policy onto a catalog configuration.
 */
public final class Fe01204AuthenticationProvider extends SimpleAuthenticationProvider {

    private final Fe01204LeaseRedeemer redeemer;
    private final ConnectionCatalog catalog;
    private final String ticketCookieName;
    private final String sessionCookieName;

    public Fe01204AuthenticationProvider(
            Fe01204LeaseRedeemer redeemer,
            ConnectionCatalog catalog,
            String ticketCookieName,
            String sessionCookieName) {
        if (redeemer == null || catalog == null || ticketCookieName == null
                || sessionCookieName == null)
            throw new IllegalArgumentException("POC provider configuration is invalid");
        this.redeemer = redeemer;
        this.catalog = catalog;
        this.ticketCookieName = ticketCookieName;
        this.sessionCookieName = sessionCookieName;
    }

    @Override
    public String getIdentifier() {
        return "remote-ops-fe012-04-poc";
    }

    @Override
    public Map<String, GuacamoleConfiguration> getAuthorizedConfigurations(
            Credentials credentials) throws GuacamoleException {
        CookieClaims cookies = CookieClaims.fromCredentials(
                credentials, ticketCookieName, sessionCookieName);
        if (cookies == null)
            return null;
        try {
            Fe01204RedeemResult result = redeemer.redeem(
                    cookies.getTicket(), cookies.getBrowserSession());
            GuacamoleConfiguration configuration = catalog.configurationFor(
                    result.getConnectionId());
            if (configuration == null)
                return null;
            result.getDrivePolicy().apply(configuration);
            return Collections.singletonMap(result.getConnectionId(), configuration);
        }
        catch (Exception ignored) {
            // An unavailable or malformed POC redeemer must not expose a
            // catalog entry or partially configured connection.
            return null;
        }
    }
}
