/* FE012-04 POC ONLY. */
package org.apache.guacamole.remoteops.poc;

import java.util.Set;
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
        interpreter = new Fe01204TransferInterpreter(policy, eventBridge, leaseId, operatorId);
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

    void observeClient(Fe01204TransferSocket socket, GuacamoleInstruction instruction)
            throws GuacamoleException {
        interpreter.observeClient(socket, instruction);
    }

    void observeServer(Fe01204TransferSocket socket, GuacamoleInstruction instruction)
            throws GuacamoleException {
        interpreter.observeServer(socket, instruction);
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
