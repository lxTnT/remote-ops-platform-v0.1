package org.apache.guacamole.remoteops;

import java.util.UUID;

/**
 * Source of application-level file-transfer identities.
 *
 * <p>Guacamole stream numbers are scoped to one tunnel and may be reused.
 * This seam keeps the business identity independent from that protocol
 * routing value while allowing deterministic tests.</p>
 */
@FunctionalInterface
interface TransferIdGenerator {

    /** Return a new, unpredictable application transfer identity. */
    UUID next();

    /** Production generator backed by the JDK's secure UUID implementation. */
    static TransferIdGenerator randomUuid() {
        return UUID::randomUUID;
    }
}
