package org.apache.guacamole.remoteops;

import java.util.Set;
import java.util.UUID;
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

    /** Frozen policy of the ordinary lease that opened the shared desktop. */
    static final class Recipe {
        final LeaseDrivePolicy policy;
        final UUID leaseId;
        final String ownerId;
        final long pollMillis;

        Recipe(LeaseDrivePolicy policy, UUID leaseId, String ownerId, long pollMillis) {
            this.policy = policy;
            this.leaseId = leaseId;
            this.ownerId = ownerId;
            this.pollMillis = pollMillis;
        }

        boolean enabled() {
            return policy.isUploadEnabled() || policy.isDownloadEnabled();
        }

        LeaseTransferProtocol create(ExtensionGateway gateway, CookieClaims cookies,
                UUID transport, UUID runtime, String operatorId) {
            LeaseTransferPathResolver resolver = null;
            if (policy.getDrivePath() != null) {
                try {
                    resolver = LeaseTransferPathResolver.fromDrivePath(policy.getDrivePath());
                }
                catch (IllegalArgumentException ignored) {
                    // Keep RDP available and fail closed on individual file operations.
                    resolver = LeaseTransferPathResolver.unavailable();
                }
            }
            String lease = leaseId.toString();
            LeaseTransferStatusMonitor monitor = new LeaseTransferStatusMonitor(
                    admissionKey(lease, operatorId),
                    () -> runtime == null
                            ? gateway.transferStatus(cookies.getTicket(), cookies.getBrowserSession())
                            : gateway.collaborationTransferStatus(cookies, runtime, transport),
                    ProductionTunnelEventListener.transferStatusExecutor(), pollMillis);
            LeaseTransferEventBridge bridge = runtime == null
                    ? new LeaseTransferEventBridge(gateway, cookies.getTicket(),
                            cookies.getBrowserSession(), transport)
                    : new LeaseTransferEventBridge((context, kind, count, reason) ->
                            gateway.sendCollaborationTransferEvent(cookies, runtime, transport,
                                    context, kind, count, reason));
            return new LeaseTransferProtocol(policy, bridge, lease, operatorId, resolver, monitor);
        }
    }

    private final LeaseTransferInterpreter interpreter;
    private final String leaseId;
    private final String admissionKey;
    private final LeaseTransferStatusMonitor statusMonitor;
    private final LeaseTransferDiagnostics.Sink diagnostics;
    private volatile String connectionGeneration = "UNKNOWN";
    private final String protocolGeneration;
    private final String interpreterGeneration;
    private final Set<LeaseTransferSocket> sockets =
            java.util.Collections.newSetFromMap(
                    new ConcurrentHashMap<LeaseTransferSocket, Boolean>());
    private static volatile Runnable ownershipCheckHookForTesting;

    public LeaseTransferProtocol(LeaseDrivePolicy policy,
            LeaseTransferEventBridge eventBridge, String leaseId, String operatorId) {
        this(policy, eventBridge, leaseId, operatorId, System::nanoTime,
                LeaseTransferInterpreter.DEFAULT_METADATA_TERMINAL_CAPACITY,
                LeaseTransferInterpreter.DEFAULT_METADATA_TERMINAL_TTL_NANOS,
                LeaseTransferDiagnostics.defaultSink(leaseId), null, null);
    }

    public LeaseTransferProtocol(LeaseDrivePolicy policy,
            LeaseTransferEventBridge eventBridge, String leaseId, String operatorId,
            LeaseTransferPathResolver pathResolver) {
        this(policy, eventBridge, leaseId, operatorId, System::nanoTime,
                LeaseTransferInterpreter.DEFAULT_METADATA_TERMINAL_CAPACITY,
                LeaseTransferInterpreter.DEFAULT_METADATA_TERMINAL_TTL_NANOS,
                LeaseTransferDiagnostics.defaultSink(leaseId), pathResolver, null);
    }

    LeaseTransferProtocol(LeaseDrivePolicy policy,
            LeaseTransferEventBridge eventBridge, String leaseId, String operatorId,
            LeaseTransferPathResolver pathResolver,
            LeaseTransferStatusMonitor statusMonitor) {
        this(policy, eventBridge, leaseId, operatorId, System::nanoTime,
                LeaseTransferInterpreter.DEFAULT_METADATA_TERMINAL_CAPACITY,
                LeaseTransferInterpreter.DEFAULT_METADATA_TERMINAL_TTL_NANOS,
                LeaseTransferDiagnostics.defaultSink(leaseId), pathResolver, statusMonitor);
    }

    LeaseTransferProtocol(LeaseDrivePolicy policy,
            LeaseTransferEventBridge eventBridge, String leaseId, String operatorId,
            LongSupplier clockNanos, int metadataTerminalCapacity,
            long metadataTerminalTtlNanos) {
        this(policy, eventBridge, leaseId, operatorId, clockNanos, metadataTerminalCapacity,
                metadataTerminalTtlNanos, LeaseTransferDiagnostics.defaultSink(leaseId), null, null);
    }

    LeaseTransferProtocol(LeaseDrivePolicy policy,
            LeaseTransferEventBridge eventBridge, String leaseId, String operatorId,
            LongSupplier clockNanos, int metadataTerminalCapacity,
            long metadataTerminalTtlNanos, LeaseTransferDiagnostics.Sink diagnostics) {
        this(policy, eventBridge, leaseId, operatorId, clockNanos, metadataTerminalCapacity,
                metadataTerminalTtlNanos, diagnostics, null, null);
    }

    LeaseTransferProtocol(LeaseDrivePolicy policy,
            LeaseTransferEventBridge eventBridge, String leaseId, String operatorId,
            LongSupplier clockNanos, int metadataTerminalCapacity,
            long metadataTerminalTtlNanos, LeaseTransferDiagnostics.Sink diagnostics,
            LeaseTransferPathResolver pathResolver) {
        this(policy, eventBridge, leaseId, operatorId, clockNanos, metadataTerminalCapacity,
                metadataTerminalTtlNanos, diagnostics, pathResolver, null);
    }

    LeaseTransferProtocol(LeaseDrivePolicy policy,
            LeaseTransferEventBridge eventBridge, String leaseId, String operatorId,
            LongSupplier clockNanos, int metadataTerminalCapacity,
            long metadataTerminalTtlNanos, LeaseTransferDiagnostics.Sink diagnostics,
            LeaseTransferPathResolver pathResolver, LeaseTransferStatusMonitor statusMonitor) {
        this(policy, eventBridge, leaseId, operatorId, clockNanos, metadataTerminalCapacity,
                metadataTerminalTtlNanos, diagnostics, pathResolver, statusMonitor,
                TransferIdGenerator.randomUuid());
    }

    LeaseTransferProtocol(LeaseDrivePolicy policy,
            LeaseTransferEventBridge eventBridge, String leaseId, String operatorId,
            LongSupplier clockNanos, int metadataTerminalCapacity,
            long metadataTerminalTtlNanos, LeaseTransferDiagnostics.Sink diagnostics,
            LeaseTransferPathResolver pathResolver, LeaseTransferStatusMonitor statusMonitor,
            TransferIdGenerator transferIdGenerator) {
        interpreter = new LeaseTransferInterpreter(policy, eventBridge, leaseId, operatorId,
                clockNanos, metadataTerminalCapacity, metadataTerminalTtlNanos, diagnostics,
                pathResolver, transferIdGenerator);
        this.leaseId = leaseId;
        this.admissionKey = admissionKey(leaseId, operatorId);
        this.statusMonitor = statusMonitor;
        this.diagnostics = diagnostics;
        this.protocolGeneration = LeaseTransferDiagnostics.generationDigest(this);
        this.interpreterGeneration = LeaseTransferDiagnostics.generationDigest(interpreter);
        interpreter.setDiagnosticGenerations(connectionGeneration, protocolGeneration,
                interpreterGeneration);
    }

    void setDiagnosticConnectionGeneration(String connectionGeneration) {
        this.connectionGeneration = connectionGeneration == null ? "UNKNOWN" : connectionGeneration;
        interpreter.setDiagnosticGenerations(this.connectionGeneration, protocolGeneration,
                interpreterGeneration);
    }

    LeaseTransferSocket decorate(GuacamoleSocket configuredSocket) {
        return decorate(configuredSocket, null);
    }

    LeaseTransferSocket decorate(GuacamoleSocket configuredSocket,
            CollaborationFileFilter collaborationFilter) {
        if (configuredSocket == null)
            throw new IllegalArgumentException("configured socket is required");
        LeaseTransferRegistry.registerActivitySource(this);
        if (collaborationFilter == null)
            startStatusMonitor();
        LeaseTransferSocket decorated = new LeaseTransferSocket(configuredSocket, this,
                collaborationFilter);
        sockets.add(decorated);
        LeaseTransferRegistry.register(decorated);
        LeaseTransferDiagnostics.connected(diagnostics, decorated,
                connectionGeneration, protocolGeneration, interpreterGeneration);
        return decorated;
    }

    private void startStatusMonitor() {
        if (statusMonitor != null)
            statusMonitor.start();
    }

    void startCollaborationStatusMonitor() {
        if (statusMonitor == null)
            return;
        statusMonitor.start();
        for (LeaseTransferSocket socket : sockets)
            LeaseTransferRegistry.bindStatusMonitor(socket, statusMonitor.generation());
    }

    boolean observeClient(LeaseTransferSocket socket, GuacamoleInstruction instruction)
            throws GuacamoleException {
        requireOwnedSocket(socket, "CLIENT", instruction);
        boolean forwarded = interpreter.observeClient(socket, instruction);
        if (isOpcode(instruction, "disconnect"))
            retireSocket(socket, "CLIENT_DISCONNECT");
        return forwarded;
    }

    void forwardClient(LeaseTransferSocket socket, GuacamoleInstruction instruction,
            LeaseTransferInterpreter.FrameWrite write) throws GuacamoleException {
        if (isOpcode(instruction, "end")) {
            requireOwnedSocket(socket, "CLIENT", instruction);
            interpreter.forwardEnd(socket, instruction, write);
        }
        else if (observeClient(socket, instruction))
            write.forward();
    }

    boolean observeServer(LeaseTransferSocket socket, GuacamoleInstruction instruction)
            throws GuacamoleException {
        requireOwnedSocket(socket, "SERVER", instruction);
        boolean forwarded = interpreter.observeServer(socket, instruction);
        if (isOpcode(instruction, "disconnect"))
            retireSocket(socket, "SERVER_DISCONNECT");
        return forwarded;
    }

    boolean knownFileDataStream(LeaseTransferSocket socket, String stream, boolean server)
            throws GuacamoleException {
        return interpreter.knownFileDataStream(socket, stream, server);
    }

    /**
     * Keep the protocol interpreter bound to the socket generation that this
     * protocol instance decorated.  A stream number is meaningful only after
     * this ownership check; otherwise an internal cross-lease/cross-generation
     * caller could make this interpreter emit audit state for a foreign socket.
     */
    void requireOwnedSocket(LeaseTransferSocket socket, String direction,
            GuacamoleInstruction instruction)
            throws GuacamoleException {
        if (socket == null || !socket.isActive() || !sockets.contains(socket)) {
            LeaseTransferDiagnostics.emit(diagnostics, direction, instruction, socket,
                    new GuacamoleException("FILE_TRANSFER_SOCKET_NOT_REGISTERED"), false, false,
                    connectionGeneration, protocolGeneration, interpreterGeneration,
                    "REJECTED", "NOT_ATTEMPTED", false);
            throw new GuacamoleException("FILE_TRANSFER_SOCKET_NOT_REGISTERED");
        }
        Runnable hook = ownershipCheckHookForTesting;
        if (hook != null)
            hook.run();
    }

    static void setOwnershipCheckHookForTesting(Runnable hook) {
        ownershipCheckHookForTesting = hook;
    }

    void cancelSocket(LeaseTransferSocket socket, String reason) {
        interpreter.cancelSocket(socket, reason);
    }

    void cancelSocket(LeaseTransferSocket socket, String reason,
            long maxTransferEpoch) {
        interpreter.cancelSocket(socket, reason, maxTransferEpoch);
    }

    void closeSocket(LeaseTransferSocket socket) {
        closeSocket(socket, "TUNNEL_CLOSE");
    }

    void closeSocket(LeaseTransferSocket socket, String source) {
        if (socket == null || !sockets.contains(socket))
            return;
        // Invalidate first. An observer which passed the concurrent-set check
        // but has not entered the interpreter must fail closed rather than
        // creating state after this decorator generation was closed.
        socket.retire();
        try {
            // Keep the existing business cleanup order: interpreter state is
            // retired before the live-socket registration is removed.
            interpreter.closeSocket(socket);
        }
        finally {
            retireSocket(socket, source);
        }
    }

    /**
     * Retire this decorator generation without closing its underlying RDP
     * socket. A protocol-level disconnect may arrive before the wrapper's
     * close callback, so subsequent frames must fail the ownership check
     * instead of entering a freshly-cleared interpreter state.
     */
    private void retireSocket(LeaseTransferSocket socket, String source) {
        if (socket == null)
            return;
        socket.retire();
        if (!sockets.remove(socket))
            return;
        recordDisconnect(socket, source);
        LeaseTransferRegistry.unregister(socket);
        if (sockets.isEmpty()) {
            if (statusMonitor != null)
                statusMonitor.close();
            LeaseTransferRegistry.retireActivitySource(this);
        }
    }

    /** Record a bounded close-source marker without changing socket state. */
    void recordDisconnect(LeaseTransferSocket socket, String source) {
        if (socket != null && socket.markDisconnectRecorded())
            LeaseTransferDiagnostics.disconnected(diagnostics, socket, source,
                    connectionGeneration, protocolGeneration, interpreterGeneration);
    }

    void diagnosticBrowserAbort(LeaseTransferSocket socket,
            LeaseTransferEventBridge.Direction direction, String stream, String reason) {
        LeaseTransferDiagnostics.browserAbort(diagnostics, socket,
                direction == null ? "UNKNOWN" : direction.name(), stream, reason,
                connectionGeneration, protocolGeneration, interpreterGeneration);
    }

    /** Cancel all transfers on this connection without closing any RDP socket. */
    public void cancelAll(String reason) {
        for (LeaseTransferSocket socket : sockets.toArray(
                new LeaseTransferSocket[sockets.size()]))
            socket.cancelActive(reason);
    }

    // Scope the guest monitor independently. Activity and audit retain the real lease UUID.
    static String admissionKey(String lease, String actor) {
        return "guest".equals(actor) ? lease + ":guest" : lease;
    }

    String leaseId() {
        return admissionKey;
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

    static void applyTransferStatus(String leaseId, TransferStatus status) {
        LeaseTransferRegistry.applyTransferStatus(leaseId, status);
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

    private static boolean isOpcode(GuacamoleInstruction instruction, String opcode) {
        return instruction != null && opcode.equals(instruction.getOpcode());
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
