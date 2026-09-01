package org.apache.guacamole.remoteops;

import java.util.Set;
import java.util.function.LongSupplier;
import java.util.concurrent.ConcurrentHashMap;
import org.apache.guacamole.GuacamoleException;
import org.apache.guacamole.net.GuacamoleSocket;
import org.apache.guacamole.protocol.GuacamoleInstruction;

/**
 * Exact protocol decorator facade for the formal lease transfer path.  The connection first creates
 * a real ConfiguredGuacamoleSocket; this class then attaches the socket
 * decorator and routes instructions to the state interpreter.
 */
public final class LeaseTransferProtocol implements LeaseTransferRegistry.ActivitySource {

    private final LeaseTransferInterpreter interpreter;
    private final String leaseId;
    private final Set<LeaseTransferSocket> sockets =
            java.util.Collections.newSetFromMap(
                    new ConcurrentHashMap<LeaseTransferSocket, Boolean>());

    public LeaseTransferProtocol(LeaseDrivePolicy policy,
            LeaseTransferEventBridge eventBridge, String leaseId, String operatorId) {
        this(policy, eventBridge, leaseId, operatorId, System::nanoTime,
                LeaseTransferInterpreter.DEFAULT_METADATA_TERMINAL_CAPACITY,
                LeaseTransferInterpreter.DEFAULT_METADATA_TERMINAL_TTL_NANOS,
                LeaseTransferDiagnostics.loggingSink());
    }

    LeaseTransferProtocol(LeaseDrivePolicy policy,
            LeaseTransferEventBridge eventBridge, String leaseId, String operatorId,
            LongSupplier clockNanos, int metadataTerminalCapacity,
            long metadataTerminalTtlNanos) {
        this(policy, eventBridge, leaseId, operatorId, clockNanos, metadataTerminalCapacity,
                metadataTerminalTtlNanos, LeaseTransferDiagnostics.loggingSink());
    }

    LeaseTransferProtocol(LeaseDrivePolicy policy,
            LeaseTransferEventBridge eventBridge, String leaseId, String operatorId,
            LongSupplier clockNanos, int metadataTerminalCapacity,
            long metadataTerminalTtlNanos, LeaseTransferDiagnostics.Sink diagnostics) {
        interpreter = new LeaseTransferInterpreter(policy, eventBridge, leaseId, operatorId,
                clockNanos, metadataTerminalCapacity, metadataTerminalTtlNanos, diagnostics);
        this.leaseId = leaseId;
    }

    GuacamoleSocket decorate(GuacamoleSocket configuredSocket) {
        if (configuredSocket == null)
            throw new IllegalArgumentException("configured socket is required");
        LeaseTransferRegistry.registerActivitySource(this);
        LeaseTransferSocket decorated = new LeaseTransferSocket(configuredSocket, this);
        sockets.add(decorated);
        LeaseTransferRegistry.register(decorated);
        return decorated;
    }

    boolean observeClient(LeaseTransferSocket socket, GuacamoleInstruction instruction)
            throws GuacamoleException {
        return interpreter.observeClient(socket, instruction);
    }

    boolean observeServer(LeaseTransferSocket socket, GuacamoleInstruction instruction)
            throws GuacamoleException {
        return interpreter.observeServer(socket, instruction);
    }

    void cancelSocket(LeaseTransferSocket socket, String reason) {
        interpreter.cancelSocket(socket, reason);
    }

    void closeSocket(LeaseTransferSocket socket) {
        interpreter.closeSocket(socket);
        sockets.remove(socket);
        LeaseTransferRegistry.unregister(socket);
        if (sockets.isEmpty())
            LeaseTransferRegistry.retireActivitySource(this);
    }

    /** Cancel all transfers on this connection without closing any RDP socket. */
    public void cancelAll(String reason) {
        for (LeaseTransferSocket socket : sockets.toArray(
                new LeaseTransferSocket[sockets.size()]))
            socket.cancelActive(reason);
    }

    /** Global transfer kill switch; only live decorated tunnel sockets are targeted. */
    public static void cancelAllActive(String reason) {
        LeaseTransferRegistry.cancelAllActive(reason);
    }

    /**
     * Update the process-local admission gate after a successful control-plane
     * status poll. Re-enabling never resurrects a transfer cancelled by the
     * kill switch; it only permits a later transfer to start.
     */
    static void setGlobalTransfersEnabled(boolean enabled) {
        LeaseTransferRegistry.setTransfersEnabled(enabled);
    }

    static int liveSocketCount() {
        return LeaseTransferRegistry.liveSocketCount();
    }

    int activeTransferCount() {
        return interpreter.activeTransferCount();
    }

    int metadataStreamCount() {
        return interpreter.metadataStreamCount();
    }

    int metadataTerminalCount() {
        return interpreter.metadataTerminalCount();
    }

    int transferTerminalCount() {
        return interpreter.transferTerminalCount();
    }

    @Override
    public String activityLeaseId() {
        return leaseId;
    }

    @Override
    public int activityTransferCount() {
        return Math.min(1024, interpreter.activeTransferCount());
    }

    @Override
    public int activityRdpSocketCount() {
        return Math.min(1024, sockets.size());
    }
}
