/*
 * P2-003B LOCAL POC ONLY.
 *
 * This deliberately uses an in-memory synthetic claim map. It proves the
 * Guacamole 1.6.0 AuthenticationProvider surface and one-connection mapping;
 * it is not a signed-token implementation and must not be deployed.
 */
package org.apache.guacamole.p2_003b;

import java.util.Collections;
import java.util.HashMap;
import java.util.Map;
import org.apache.guacamole.GuacamoleException;
import org.apache.guacamole.net.auth.Credentials;
import org.apache.guacamole.net.auth.simple.SimpleAuthenticationProvider;
import org.apache.guacamole.protocol.GuacamoleConfiguration;

/**
 * Minimal provider used to answer whether a short claim can be translated to
 * exactly one Guacamole connection without a shared service account.
 */
public final class ControlledClaimAuthenticationProvider
        extends SimpleAuthenticationProvider {

    /** Request parameter names carried by the controlled browser entry. */
    public static final String LAUNCH_REFERENCE = "remote_launch_reference";
    public static final String LEASE_ID = "remote_lease_id";
    public static final String CONNECTION_ID = "remote_connection_id";

    /** Synthetic claim state; production code would use a server-side verifier. */
    private final Map<String, Claim> allowedClaims;

    /**
     * Creates an empty provider. This constructor is suitable for manifest
     * loading only as a proof of the extension shape; it authorizes nothing.
     */
    public ControlledClaimAuthenticationProvider() {
        this(Collections.<String, Claim>emptyMap());
    }

    /**
     * Creates a provider with an in-memory allow-list used by local tests.
     *
     * @param claims
     *     synthetic claims keyed by launch reference
     */
    public ControlledClaimAuthenticationProvider(Map<String, Claim> claims) {
        this.allowedClaims = Collections.unmodifiableMap(
                new HashMap<String, Claim>(claims));
    }

    @Override
    public String getIdentifier() {
        return "remote-ops-p2-003b-poc";
    }

    @Override
    public Map<String, GuacamoleConfiguration> getAuthorizedConfigurations(
            Credentials credentials) throws GuacamoleException {

        if (credentials == null)
            return null;

        // Credentials.getParameter() is the public 1.6.0 API for the copied
        // HTTP request details. No raw servlet request is retained here.
        String launchReference = credentials.getParameter(LAUNCH_REFERENCE);
        String leaseId = credentials.getParameter(LEASE_ID);
        String connectionId = credentials.getParameter(CONNECTION_ID);

        Claim claim = allowedClaims.get(launchReference);
        if (claim == null
                || !claim.leaseId.equals(leaseId)
                || !claim.connectionId.equals(connectionId))
            return null;

        // The hostname is reserved for documentation/testing and is never a
        // real target. Only this one connection is exposed for the claim.
        GuacamoleConfiguration configuration = new GuacamoleConfiguration();
        configuration.setProtocol("rdp");
        configuration.setParameter("hostname", "synthetic.invalid");
        configuration.setParameter("username", "synthetic-poc-user");

        return Collections.singletonMap(claim.connectionId, configuration);
    }

    /** Immutable synthetic launch claim used by tests. */
    public static final class Claim {

        private final String leaseId;
        private final String connectionId;

        public Claim(String leaseId, String connectionId) {
            this.leaseId = leaseId;
            this.connectionId = connectionId;
        }

        public String getLeaseId() {
            return leaseId;
        }

        public String getConnectionId() {
            return connectionId;
        }
    }

}
