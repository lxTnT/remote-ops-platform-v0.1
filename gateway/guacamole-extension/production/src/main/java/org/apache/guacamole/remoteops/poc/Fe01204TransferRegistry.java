/* FE012-04 POC ONLY. */
package org.apache.guacamole.remoteops.poc;

import java.util.Collections;
import java.util.Set;
import java.util.concurrent.ConcurrentHashMap;

/**
 * Process-local kill-switch registry for live POC sockets only.
 *
 * <p>Registration starts when a tunnel socket is decorated and ends when
 * that socket closes.  A protocol object which has never connected therefore
 * cannot leak into the global registry, and closing one of two tunnels does
 * not remove the other tunnel.</p>
 */
public final class Fe01204TransferRegistry {

    interface Target {
        void cancelActive(String reason);
    }

    private static final Set<Target> LIVE_SOCKETS =
            Collections.newSetFromMap(new ConcurrentHashMap<Target, Boolean>());
    /**
     * A companion outage or kill switch blocks new transfers while leaving
     * the RDP tunnel itself usable.  The value is deliberately process-local:
     * only live POC sockets in this JVM may be cancelled.
     */
    private static volatile boolean transfersEnabled = true;

    private Fe01204TransferRegistry() {
    }

    static void register(Target target) {
        if (target != null)
            LIVE_SOCKETS.add(target);
    }

    static void unregister(Target target) {
        if (target != null)
            LIVE_SOCKETS.remove(target);
    }

    static boolean transfersEnabled() {
        return transfersEnabled;
    }

    static void setTransfersEnabled(boolean enabled) {
        transfersEnabled = enabled;
    }

    /** Externally callable POC-only kill switch. */
    public static void cancelAllActive(String reason) {
        transfersEnabled = false;
        String value = reason == null ? "TRANSFER_CANCELLED" : reason;
        for (int index = 0; index < value.length(); index++) {
            if (Character.isISOControl(value.charAt(index))) {
                value = "TRANSFER_CANCELLED";
                break;
            }
        }
        if (value.trim().isEmpty())
            value = "TRANSFER_CANCELLED";
        for (Target target : LIVE_SOCKETS.toArray(new Target[LIVE_SOCKETS.size()])) {
            try {
                target.cancelActive(value);
            }
            catch (RuntimeException ignored) {
                // One broken test tunnel must not prevent cancellation of the
                // remaining live tunnel sockets.
            }
        }
    }

    static int liveSocketCount() {
        return LIVE_SOCKETS.size();
    }
}
