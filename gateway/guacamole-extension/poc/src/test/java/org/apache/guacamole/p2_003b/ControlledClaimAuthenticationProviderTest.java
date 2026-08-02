/* P2-003B LOCAL POC TESTS ONLY. */
package org.apache.guacamole.p2_003b;

import java.util.HashMap;
import java.util.Map;
import java.util.Set;
import org.apache.guacamole.net.RequestDetails;
import org.apache.guacamole.net.auth.AuthenticatedUser;
import org.apache.guacamole.net.auth.Credentials;
import org.apache.guacamole.net.auth.UserContext;
import org.apache.guacamole.protocol.GuacamoleConfiguration;
import org.junit.Assert;
import org.junit.Test;

public class ControlledClaimAuthenticationProviderTest {

    private static final String LAUNCH = "remote-launch:00000000-0000-4000-8000-000000000001";
    private static final String LEASE = "lease-synthetic-001";
    private static final String CONNECTION = "connection-synthetic-001";

    @Test
    public void authenticatesExactlyOneMappedConnection() throws Exception {
        ControlledClaimAuthenticationProvider provider = provider();
        Credentials credentials = credentials(LEASE, CONNECTION);

        AuthenticatedUser user = provider.authenticateUser(credentials);
        Assert.assertNotNull(user);
        Assert.assertSame(credentials, user.getCredentials());

        UserContext context = provider.getUserContext(user);
        Set<String> identifiers = context.getConnectionDirectory().getIdentifiers();
        Assert.assertEquals(1, identifiers.size());
        Assert.assertTrue(identifiers.contains(CONNECTION));

        Map<String, GuacamoleConfiguration> configs =
                provider.getAuthorizedConfigurations(credentials);
        Assert.assertEquals(1, configs.size());
        Assert.assertEquals("rdp", configs.get(CONNECTION).getProtocol());
        Assert.assertEquals("synthetic.invalid",
                configs.get(CONNECTION).getParameter("hostname"));
    }

    @Test
    public void rejectsUnknownOrMismatchedClaims() throws Exception {
        ControlledClaimAuthenticationProvider provider = provider();

        Assert.assertNull(provider.getAuthorizedConfigurations(
                credentials(LEASE, "connection-other")));
        Assert.assertNull(provider.getAuthorizedConfigurations(
                credentials("lease-other", CONNECTION)));

        Map<String, String> values = new HashMap<String, String>();
        values.put(ControlledClaimAuthenticationProvider.LAUNCH_REFERENCE,
                "remote-launch:unknown");
        values.put(ControlledClaimAuthenticationProvider.LEASE_ID, LEASE);
        values.put(ControlledClaimAuthenticationProvider.CONNECTION_ID,
                CONNECTION);
        Assert.assertNull(provider.getAuthorizedConfigurations(
                credentials(values)));
    }

    private static ControlledClaimAuthenticationProvider provider() {
        Map<String, ControlledClaimAuthenticationProvider.Claim> claims =
                new HashMap<String, ControlledClaimAuthenticationProvider.Claim>();
        claims.put(LAUNCH, new ControlledClaimAuthenticationProvider.Claim(
                LEASE, CONNECTION));
        return new ControlledClaimAuthenticationProvider(claims);
    }

    private static Credentials credentials(String leaseId, String connectionId) {
        Map<String, String> values = new HashMap<String, String>();
        values.put(ControlledClaimAuthenticationProvider.LAUNCH_REFERENCE, LAUNCH);
        values.put(ControlledClaimAuthenticationProvider.LEASE_ID, leaseId);
        values.put(ControlledClaimAuthenticationProvider.CONNECTION_ID,
                connectionId);
        return credentials(values);
    }

    private static Credentials credentials(final Map<String, String> values) {
        // The POC deliberately avoids a servlet/container. Guacamole's public
        // Credentials API is exercised through the overridden copied parameter
        // lookup, with no real request or secret involved.
        return new Credentials("synthetic-poc-user", null,
                (RequestDetails) null) {
            @Override
            public String getParameter(String name) {
                return values.get(name);
            }
        };
    }

}
