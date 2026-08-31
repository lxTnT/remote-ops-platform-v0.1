/* FE012-04 POC ONLY. */
package org.apache.guacamole.remoteops.poc;

import java.io.IOException;

/** Read-only seam for deterministic POC audit START fault injection. */
interface Fe01204AuditStartFault {

    /**
     * Return an irreversible generation digest exactly once for each newly
     * observed marker, or null when no one-shot fault is armed.
     */
    String consumeGeneration() throws IOException;
}

/** Fixed POC-only failure raised from the audit persistence boundary. */
final class Fe01204AuditStartFailure extends IOException {

    private final String generationDigest;

    Fe01204AuditStartFailure(String generationDigest) {
        super("AUDIT_START_FAILURE_INJECTED");
        this.generationDigest = generationDigest;
    }

    String getGenerationDigest() {
        return generationDigest;
    }
}

/** Fixed POC-only failure for an invalid or unavailable fault control. */
final class Fe01204AuditStartFaultControlFailure extends IOException {

    Fe01204AuditStartFaultControlFailure(Throwable cause) {
        super("AUDIT_START_FAULT_CONTROL_INVALID", cause);
    }
}
