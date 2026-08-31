/*
 * FE012-04 POC ONLY. This result is server-side and must never be serialized
 * into the browser handoff response.
 */
package org.apache.guacamole.remoteops.poc;

import java.time.Instant;

/** Narrow lease redeem result carrying policy, but no target credentials. */
public final class Fe01204RedeemResult {

    private final String connectionId;
    private final String leaseId;
    private final String launchReference;
    private final String operation;
    private final Instant expiresAt;
    private final String policy;
    private final Fe01204DrivePolicy drivePolicy;

    public Fe01204RedeemResult(
            String connectionId,
            String leaseId,
            String launchReference,
            String operation,
            Instant expiresAt,
            Fe01204DrivePolicy drivePolicy) {
        this(connectionId, leaseId, launchReference, operation, expiresAt,
                drivePolicy == null ? null : drivePolicy.getPolicyName(), drivePolicy);
    }

    /**
     * Construct a redeem result with the policy returned by the companion.
     * The explicit enum is checked against the booleans that become the
     * final Guacamole drive policy, preventing a stale or contradictory
     * diagnostic from being accepted.
     */
    public Fe01204RedeemResult(
            String connectionId,
            String leaseId,
            String launchReference,
            String operation,
            Instant expiresAt,
            String policy,
            Fe01204DrivePolicy drivePolicy) {
        this.connectionId = required(connectionId, "connection id");
        this.leaseId = required(leaseId, "lease id");
        this.launchReference = required(launchReference, "launch reference");
        this.operation = required(operation, "operation");
        if (expiresAt == null)
            throw new IllegalArgumentException("expiry is required");
        if (drivePolicy == null)
            throw new IllegalArgumentException("drive policy is required");
        this.policy = requiredPolicy(policy);
        if (!this.policy.equals(drivePolicy.getPolicyName()))
            throw new IllegalArgumentException("redeem policy does not match drive policy");
        this.expiresAt = expiresAt;
        this.drivePolicy = drivePolicy;
    }

    public String getConnectionId() {
        return connectionId;
    }

    public String getLeaseId() {
        return leaseId;
    }

    public String getLaunchReference() {
        return launchReference;
    }

    public String getOperation() {
        return operation;
    }

    public Instant getExpiresAt() {
        return expiresAt;
    }

    public String getPolicy() {
        return policy;
    }

    public Fe01204DrivePolicy getDrivePolicy() {
        return drivePolicy;
    }

    private static String required(String value, String name) {
        if (value == null || value.trim().isEmpty())
            throw new IllegalArgumentException(name + " is required");
        return value.trim();
    }

    private static String requiredPolicy(String value) {
        String policy = required(value, "policy");
        if (!"NO_FILE".equals(policy) && !"UPLOAD_ONLY".equals(policy)
                && !"DOWNLOAD_ONLY".equals(policy) && !"BOTH".equals(policy))
            throw new IllegalArgumentException("policy is invalid");
        return policy;
    }
}
