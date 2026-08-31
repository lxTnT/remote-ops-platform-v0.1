/* FE012-04 POC ONLY. */
package org.apache.guacamole.remoteops.poc;

import java.util.Set;
import java.util.function.LongSupplier;
import java.util.concurrent.ConcurrentHashMap;
import org.apache.guacamole.GuacamoleException;
import org.apache.guacamole.net.GuacamoleSocket;
import org.apache.guacamole.protocol.GuacamoleInstruction;

/**
 * Exact protocol decorator facade for the POC.  The connection first creates
 * a real ConfiguredGuacamoleSocket; this class then attaches the socket
 * decorator and routes instructions to the state interpreter.
 */
public final class Fe01204TransferProtocol implements Fe01204TransferRegistry.ActivitySource {

    private final Fe01204TransferInterpreter interpreter;
    private final String leaseId;
    private final Set<Fe01204TransferSocket> sockets =
            java.util.Collections.newSetFromMap(
                    new ConcurrentHashMap<Fe01204TransferSocket, Boolean>());

    public Fe01204TransferProtocol(Fe01204DrivePolicy policy,
            Fe01204TransferEventBridge eventBridge, String leaseId, String operatorId) {
        this(policy, eventBridge, leaseId, operatorId, System::nanoTime,
                Fe01204TransferInterpreter.DEFAULT_METADATA_TERMINAL_CAPACITY,
                Fe01204TransferInterpreter.DEFAULT_METADATA_TERMINAL_TTL_NANOS,
                Fe01204TransferDiagnostics.loggingSink());
    }

    Fe01204TransferProtocol(Fe01204DrivePolicy policy,
            Fe01204TransferEventBridge eventBridge, String leaseId, String operatorId,
            LongSupplier clockNanos, int metadataTerminalCapacity,
            long metadataTerminalTtlNanos) {
        this(policy, eventBridge, leaseId, operatorId, clockNanos, metadataTerminalCapacity,
                metadataTerminalTtlNanos, Fe01204TransferDiagnostics.loggingSink());
    }

    Fe01204TransferProtocol(Fe01204DrivePolicy policy,
            Fe01204TransferEventBridge eventBridge, String leaseId, String operatorId,
            LongSupplier clockNanos, int metadataTerminalCapacity,
            long metadataTerminalTtlNanos, Fe01204TransferDiagnostics.Sink diagnostics) {
        this(policy, eventBridge, leaseId, operatorId, clockNanos, metadataTerminalCapacity,
                metadataTerminalTtlNanos, diagnostics, () -> null);
    }

    Fe01204TransferProtocol(Fe01204DrivePolicy policy,
            Fe01204TransferEventBridge eventBridge, String leaseId, String operatorId,
            LongSupplier clockNanos, int metadataTerminalCapacity,
            long metadataTerminalTtlNanos, Fe01204TransferDiagnostics.Sink diagnostics,
            Fe01204AuditStartFault auditStartFault) {
        interpreter = new Fe01204TransferInterpreter(policy, eventBridge, leaseId, operatorId,
                clockNanos, metadataTerminalCapacity, metadataTerminalTtlNanos, diagnostics,
                auditStartFault);
        this.leaseId = leaseId;
    }

    GuacamoleSocket decorate(GuacamoleSocket configuredSocket) {
        if (configuredSocket == null)
            throw new IllegalArgumentException("configured socket is required");
        Fe01204TransferRegistry.registerActivitySource(this);
        Fe01204TransferSocket decorated = new Fe01204TransferSocket(configuredSocket, this);
        sockets.add(decorated);
        Fe01204TransferRegistry.register(decorated);
        return decorated;
    }

    boolean observeClient(Fe01204TransferSocket socket, GuacamoleInstruction instruction)
            throws GuacamoleException {
        return interpreter.observeClient(socket, instruction);
    }

    boolean observeServer(Fe01204TransferSocket socket, GuacamoleInstruction instruction)
            throws GuacamoleException {
        return interpreter.observeServer(socket, instruction);
    }

    void cancelSocket(Fe01204TransferSocket socket, String reason) {
        interpreter.cancelSocket(socket, reason);
    }

    void closeSocket(Fe01204TransferSocket socket) {
        interpreter.closeSocket(socket);
        sockets.remove(socket);
        Fe01204TransferRegistry.unregister(socket);
        if (sockets.isEmpty())
            Fe01204TransferRegistry.retireActivitySource(this);
    }

    /** Cancel all transfers on this connection without closing any RDP socket. */
    public void cancelAll(String reason) {
        for (Fe01204TransferSocket socket : sockets.toArray(
                new Fe01204TransferSocket[sockets.size()]))
            socket.cancelActive(reason);
    }

    /** Global POC kill switch; only live decorated tunnel sockets are targeted. */
    public static void cancelAllActive(String reason) {
        Fe01204TransferRegistry.cancelAllActive(reason);
    }

    /**
     * Update the process-local admission gate after a successful companion
     * status poll. Re-enabling never resurrects a transfer cancelled by the
     * kill switch; it only permits a later transfer to start.
     */
    static void setGlobalTransfersEnabled(boolean enabled) {
        Fe01204TransferRegistry.setTransfersEnabled(enabled);
    }

    static int liveSocketCount() {
        return Fe01204TransferRegistry.liveSocketCount();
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
