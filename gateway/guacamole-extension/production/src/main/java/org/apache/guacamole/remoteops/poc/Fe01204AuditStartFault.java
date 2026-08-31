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
