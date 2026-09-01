package org.apache.guacamole.remoteops;

import java.time.Instant;
import java.util.regex.Pattern;

/** Immutable, validated live transfer admission state from the control API. */
public final class TransferStatus {

    private static final Pattern REASON = Pattern.compile("[A-Z0-9][A-Z0-9_]{0,63}");

    private final boolean killSwitchEnabled;
    private final long stateVersion;
    private final boolean leaseTransferAllowed;
    private final String leaseStatus;
    private final String reasonCode;
    private final Instant observedAt;
    private final String scope;

    public TransferStatus(boolean killSwitchEnabled, long stateVersion,
            boolean leaseTransferAllowed, String leaseStatus, String reasonCode,
            Instant observedAt, String scope) {
        if (stateVersion < 0)
            throw new IllegalArgumentException("transfer state version is invalid");
        if (!"LEASED".equals(leaseStatus) && !"IN_USE".equals(leaseStatus)
                && !"DISCONNECTED".equals(leaseStatus) && !"UNKNOWN".equals(leaseStatus))
            throw new IllegalArgumentException("transfer lease status is invalid");
        if (!"LEASE".equals(scope) && !"GLOBAL".equals(scope))
            throw new IllegalArgumentException("transfer status scope is invalid");
        if (reasonCode == null || !REASON.matcher(reasonCode).matches())
            throw new IllegalArgumentException("transfer reason code is invalid");
        if (observedAt == null)
            throw new IllegalArgumentException("transfer observed time is required");
        if (killSwitchEnabled && leaseTransferAllowed)
            throw new IllegalArgumentException("transfer status is contradictory");
        if ("LEASE".equals(scope) && killSwitchEnabled)
            throw new IllegalArgumentException("lease status cannot assert global kill switch");
        this.killSwitchEnabled = killSwitchEnabled;
        this.stateVersion = stateVersion;
        this.leaseTransferAllowed = leaseTransferAllowed;
        this.leaseStatus = leaseStatus;
        this.reasonCode = reasonCode;
        this.observedAt = observedAt;
        this.scope = scope;
    }

    public boolean isKillSwitchEnabled() { return killSwitchEnabled; }
    public long getStateVersion() { return stateVersion; }
    public boolean isLeaseTransferAllowed() { return leaseTransferAllowed; }
    public String getLeaseStatus() { return leaseStatus; }
    public String getReasonCode() { return reasonCode; }
    public Instant getObservedAt() { return observedAt; }
    public String getScope() { return scope; }
}
