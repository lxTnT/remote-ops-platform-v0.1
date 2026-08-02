package org.apache.guacamole.remoteops;

import java.time.Instant;
import java.util.UUID;

/** Fixed, non-secret mapping returned by the Gateway extension endpoint. */
public final class RedeemResult {

    private final String connectionId;
    private final UUID leaseId;
    private final String launchReference;
    private final String operation;
    private final Instant expiresAt;

    public RedeemResult(
            String connectionId,
            UUID leaseId,
            String launchReference,
            String operation,
            Instant expiresAt) {
        this.connectionId = require(connectionId, "connectionId");
        this.leaseId = leaseId;
        this.launchReference = require(launchReference, "launchReference");
        this.operation = require(operation, "operation");
        this.expiresAt = expiresAt;
    }

    public String getConnectionId() {
        return connectionId;
    }

    public UUID getLeaseId() {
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

    private static String require(String value, String name) {
        if (value == null || value.trim().isEmpty())
            throw new IllegalArgumentException(name + " is required");
        return value;
    }
}
