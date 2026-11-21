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
    private final LeaseDrivePolicy drivePolicy;
    private final boolean killSwitchEnabled;
    private final boolean collaborationTracking;

    public RedeemResult(
            String connectionId,
            UUID leaseId,
            String launchReference,
            String operation,
            Instant expiresAt) {
        this(connectionId, leaseId, launchReference, operation, expiresAt,
                new LeaseDrivePolicy(false, false,
                        LeaseDrivePolicy.DEFAULT_DRIVE_NAME, null, true), true);
    }

    public RedeemResult(
            String connectionId,
            UUID leaseId,
            String launchReference,
            String operation,
            Instant expiresAt,
            LeaseDrivePolicy drivePolicy,
            boolean killSwitchEnabled) {
        this(connectionId, leaseId, launchReference, operation, expiresAt, drivePolicy,
                killSwitchEnabled, false);
    }

    RedeemResult(
            String connectionId,
            UUID leaseId,
            String launchReference,
            String operation,
            Instant expiresAt,
            LeaseDrivePolicy drivePolicy,
            boolean killSwitchEnabled,
            boolean collaborationTracking) {
        this.connectionId = require(connectionId, "connectionId");
        if (leaseId == null)
            throw new IllegalArgumentException("leaseId is required");
        this.leaseId = leaseId;
        this.launchReference = require(launchReference, "launchReference");
        this.operation = require(operation, "operation");
        if (expiresAt == null)
            throw new IllegalArgumentException("expiresAt is required");
        if (drivePolicy == null)
            throw new IllegalArgumentException("drivePolicy is required");
        this.expiresAt = expiresAt;
        this.drivePolicy = drivePolicy;
        this.killSwitchEnabled = killSwitchEnabled;
        this.collaborationTracking = collaborationTracking;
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

    public LeaseDrivePolicy getDrivePolicy() {
        return drivePolicy;
    }

    public boolean isKillSwitchEnabled() {
        return killSwitchEnabled;
    }

    boolean isCollaborationTracking() {
        return collaborationTracking;
    }

    private static String require(String value, String name) {
        if (value == null || value.trim().isEmpty())
            throw new IllegalArgumentException(name + " is required");
        return value;
    }
}
