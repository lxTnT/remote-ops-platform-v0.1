package org.apache.guacamole.remoteops;

import java.nio.charset.StandardCharsets;
import java.security.MessageDigest;
import java.security.NoSuchAlgorithmException;
import java.util.ArrayList;
import java.util.Base64;
import java.util.HashMap;
import java.util.IdentityHashMap;
import java.util.Iterator;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Locale;
import java.util.Map;
import java.util.Set;
import java.util.UUID;
import java.util.concurrent.ConcurrentHashMap;
import java.util.concurrent.ConcurrentMap;
import java.util.concurrent.TimeUnit;
import java.util.function.LongSupplier;
import org.apache.guacamole.GuacamoleException;
import org.apache.guacamole.protocol.GuacamoleInstruction;

/**
 * Stateful interpreter for exact Guacamole file-transfer instructions.
 * Socket decoration and the live-socket registry are deliberately outside
 * this class so lifecycle, parsing, and state transitions do not diverge.
 */
final class LeaseTransferInterpreter {

    private enum MetadataDataDirection {
        CLIENT,
        SERVER
    }

    /** Whether a terminal stream must absorb all later stream instructions. */
    private enum TransferTerminalOutcome {
        /** Policy/audit/cancel failure: drop later blob/end/ack/error. */
        BLOCKED,
        /** Successful completion: only late data frames are terminal. */
        COMPLETED
    }

    private static final String FILESYSTEM_INDEX_MIME =
            "application/vnd.glyptodon.guacamole.stream-index+json";
    static final int DEFAULT_METADATA_TERMINAL_CAPACITY = 256;
    static final long DEFAULT_METADATA_TERMINAL_TTL_NANOS = TimeUnit.SECONDS.toNanos(5L);

    private final LeaseDrivePolicy policy;
    private final LeaseTransferEventBridge eventBridge;
    private final String leaseId;
    private final String operatorId;
    private final LeaseTransferPathResolver pathResolver;
    private final TransferIdGenerator transferIdGenerator;
    private final ConcurrentMap<TransferKey, TransferState> transfers =
            new ConcurrentHashMap<TransferKey, TransferState>();
    /**
     * Filesystem index streams are protocol metadata, not file transfers. The
     * socket identity and data direction are part of the state so a stream id
     * from another tunnel or direction can never consume or terminate this
     * tunnel's metadata state.
     */
    private final Map<LeaseTransferSocket, Map<String, MetadataDataDirection>> metadataStreams =
            new IdentityHashMap<LeaseTransferSocket, Map<String, MetadataDataDirection>>();
    /**
     * Recently completed metadata streams retain the original socket/stream
     * identity used by the protocol. The stored data direction is used for
     * diagnostic correlation and ACK validation; access order makes the
     * capacity bound deterministic while the identity socket key prevents a
     * stream number from crossing tunnels.
     */
    private final LinkedHashMap<MetadataTerminalKey, MetadataTerminal> metadataTerminals =
            new LinkedHashMap<MetadataTerminalKey, MetadataTerminal>(16, 0.75f, true);
    /** Recently completed real transfers absorb same-direction late data. */
    private final LinkedHashMap<TransferTerminalKey, TransferTerminal> transferTerminals =
            new LinkedHashMap<TransferTerminalKey, TransferTerminal>(16, 0.75f, true);
    /** Last bounded admission result per socket/stream for rejection correlation. */
    private final Map<LeaseTransferSocket, LinkedHashMap<String, Admission>> admissions =
            new IdentityHashMap<LeaseTransferSocket, LinkedHashMap<String, Admission>>();
    private final LongSupplier clockNanos;
    private final int metadataTerminalCapacity;
    private final long metadataTerminalTtlNanos;
    private final LeaseTransferDiagnostics.Sink diagnostics;
    private volatile String connectionGeneration = "UNKNOWN";
    private volatile String protocolGeneration = "UNKNOWN";
    private volatile String interpreterGeneration = "UNKNOWN";
    private final Object gate = new Object();

    LeaseTransferInterpreter(LeaseDrivePolicy policy,
            LeaseTransferEventBridge eventBridge, String leaseId, String operatorId) {
        this(policy, eventBridge, leaseId, operatorId, System::nanoTime,
                DEFAULT_METADATA_TERMINAL_CAPACITY, DEFAULT_METADATA_TERMINAL_TTL_NANOS,
                LeaseTransferDiagnostics.defaultSink());
    }

    LeaseTransferInterpreter(LeaseDrivePolicy policy,
            LeaseTransferEventBridge eventBridge, String leaseId, String operatorId,
            LongSupplier clockNanos, int metadataTerminalCapacity,
            long metadataTerminalTtlNanos) {
        this(policy, eventBridge, leaseId, operatorId, clockNanos, metadataTerminalCapacity,
                metadataTerminalTtlNanos, LeaseTransferDiagnostics.defaultSink());
    }

    LeaseTransferInterpreter(LeaseDrivePolicy policy,
            LeaseTransferEventBridge eventBridge, String leaseId, String operatorId,
            LongSupplier clockNanos, int metadataTerminalCapacity,
            long metadataTerminalTtlNanos, LeaseTransferDiagnostics.Sink diagnostics) {
        this(policy, eventBridge, leaseId, operatorId, clockNanos,
                metadataTerminalCapacity, metadataTerminalTtlNanos, diagnostics, null);
    }

    LeaseTransferInterpreter(LeaseDrivePolicy policy,
            LeaseTransferEventBridge eventBridge, String leaseId, String operatorId,
            LongSupplier clockNanos, int metadataTerminalCapacity,
            long metadataTerminalTtlNanos, LeaseTransferDiagnostics.Sink diagnostics,
            LeaseTransferPathResolver pathResolver) {
        this(policy, eventBridge, leaseId, operatorId, clockNanos, metadataTerminalCapacity,
                metadataTerminalTtlNanos, diagnostics, pathResolver,
                TransferIdGenerator.randomUuid());
    }

    LeaseTransferInterpreter(LeaseDrivePolicy policy,
            LeaseTransferEventBridge eventBridge, String leaseId, String operatorId,
            LongSupplier clockNanos, int metadataTerminalCapacity,
            long metadataTerminalTtlNanos, LeaseTransferDiagnostics.Sink diagnostics,
            LeaseTransferPathResolver pathResolver, TransferIdGenerator transferIdGenerator) {
        if (policy == null || eventBridge == null || leaseId == null || operatorId == null)
            throw new IllegalArgumentException("formal lease transfer protocol arguments are required");
        if (clockNanos == null || diagnostics == null
                || metadataTerminalCapacity < 1
                || metadataTerminalTtlNanos < 1L)
            throw new IllegalArgumentException("formal metadata terminal bounds are required");
        if (transferIdGenerator == null)
            throw new IllegalArgumentException("transfer ID generator is required");
        this.policy = policy;
        this.eventBridge = eventBridge;
        this.leaseId = leaseId;
        this.operatorId = operatorId;
        this.clockNanos = clockNanos;
        this.metadataTerminalCapacity = metadataTerminalCapacity;
        this.metadataTerminalTtlNanos = metadataTerminalTtlNanos;
        this.diagnostics = diagnostics;
        this.pathResolver = pathResolver;
        this.transferIdGenerator = transferIdGenerator;
        this.interpreterGeneration = LeaseTransferDiagnostics.generationDigest(this);
    }

    void setDiagnosticGenerations(String connectionGeneration, String protocolGeneration,
            String interpreterGeneration) {
        this.connectionGeneration = connectionGeneration == null ? "UNKNOWN" : connectionGeneration;
        this.protocolGeneration = protocolGeneration == null ? "UNKNOWN" : protocolGeneration;
        this.interpreterGeneration = interpreterGeneration == null
                ? "UNKNOWN" : interpreterGeneration;
    }

    boolean observeClient(LeaseTransferSocket socket, GuacamoleInstruction instruction)
            throws GuacamoleException {
        try {
            // Keep the ownership decision atomic with the socket lifecycle.
            // Transfer starts are dispatched after releasing the gate because
            // the synchronous audit callback is an external control-plane
            // operation and must not stall ordinary RDP instructions.
            if (startsExternalTransfer(instruction)) {
                synchronized (gate) {
                    requireActiveSocket(socket);
                }
                return observeClientInstruction(socket, instruction);
            }
            synchronized (gate) {
                requireActiveSocket(socket);
                return observeClientInstruction(socket, instruction);
            }
        }
        catch (GuacamoleException failure) {
            emitDiagnostic("CLIENT", socket, instruction, failure);
            throw failure;
        }
    }

    private boolean observeClientInstruction(LeaseTransferSocket socket,
            GuacamoleInstruction instruction) throws GuacamoleException {
        requireInstruction(instruction);
        String opcode = instruction.getOpcode();
        List<String> args = instruction.getArgs();
        if ("disconnect".equals(opcode)) {
            requireArgumentsExact(args, 0, "disconnect");
            disconnectSocket(socket);
            return true;
        }
        else if ("put".equals(opcode)) {
            requireArgumentsExact(args, 4, "put");
            // Guacamole's put object is args[0]; the stream key is args[1].
            // Keep both values so an object identifier can never be confused
            // with a stream identifier during cancellation or ack matching.
            return startTransfer(socket, LeaseTransferEventBridge.Direction.UPLOAD,
                    args.get(1), args.get(0), args.get(3), "put", args.get(3), "CLIENT");
        }
        else if ("file".equals(opcode)) {
            requireArgumentsExact(args, 3, "file");
            return startTransfer(socket, LeaseTransferEventBridge.Direction.UPLOAD,
                    args.get(0), null, args.get(2), "file", args.get(2), "CLIENT");
        }
        else if ("blob".equals(opcode)) {
            requireArgumentsExact(args, 2, "blob");
            String stream = streamId(args.get(0));
            if (isMetadataTerminal(socket, stream)
                    || (!hasMetadata(socket, stream)
                    && isTransferTerminal(socket,
                    LeaseTransferEventBridge.Direction.UPLOAD, stream))) {
                emitLateStreamDiagnostic("CLIENT", socket, instruction);
                return false;
            }
            if (consumeMetadataBlob(socket, args.get(0), MetadataDataDirection.CLIENT))
                return true;
            if (!hasTransfer(socket, LeaseTransferEventBridge.Direction.UPLOAD, stream)) {
                validateBlobEncoding(args.get(1));
                return true;
            }
            return addBlob(socket, LeaseTransferEventBridge.Direction.UPLOAD,
                    args.get(0), args.get(1));
        }
        else if ("end".equals(opcode)) {
            requireArgumentsExact(args, 1, "end");
            String stream = streamId(args.get(0));
            if (isMetadataTerminal(socket, stream)
                    || (!hasMetadata(socket, stream)
                    && isTransferTerminal(socket,
                    LeaseTransferEventBridge.Direction.UPLOAD, stream))) {
                emitLateStreamDiagnostic("CLIENT", socket, instruction);
                return false;
            }
            if (completeMetadata(socket, args.get(0), MetadataDataDirection.CLIENT))
                return true;
            if (!hasTransfer(socket, LeaseTransferEventBridge.Direction.UPLOAD, stream))
                return true;
            endUpload(socket, args.get(0));
            return true;
        }
        else if ("ack".equals(opcode)) {
            requireArgumentsExact(args, 3, "ack");
            String stream = streamId(args.get(0));
            int status = parseStatus(args.get(2), "ack code");
            if (!hasMetadata(socket, stream)
                    && !hasTransfer(socket,
                    LeaseTransferEventBridge.Direction.DOWNLOAD, stream)
                    && hasBlockingTransferTerminal(socket, stream)) {
                emitLateStreamDiagnostic("CLIENT", socket, instruction);
                return false;
            }
            if (acknowledgeMetadata(socket, args.get(0), MetadataDataDirection.CLIENT, status))
                return true;
            // A client ACK is the normal response for a server download.  If
            // the same socket/stream is an upload, preserve the historical
            // fail-closed same-direction handling instead of treating it as
            // an unrelated external stream.  An actually unregistered stream
            // remains transparent under R1.
            if (!hasTransfer(socket, LeaseTransferEventBridge.Direction.DOWNLOAD, stream)
                    && !hasTransfer(socket, LeaseTransferEventBridge.Direction.UPLOAD, stream))
                return true;
            acknowledgeDownload(socket, args.get(0), status);
            return true;
        }
        else if ("error".equals(opcode)) {
            return observeError(socket, args, "CLIENT");
        }
        return true;
    }

    boolean observeServer(LeaseTransferSocket socket, GuacamoleInstruction instruction)
            throws GuacamoleException {
        try {
            // The ordinary server route remains atomic with cancellation and
            // terminal tombstone updates. A real file start is dispatched
            // after releasing the gate for the same audit isolation rule as
            // the client route. Filesystem metadata bodies do not call the
            // external start bridge and remain on the ordinary path.
            if (startsExternalTransfer(instruction)) {
                synchronized (gate) {
                    requireActiveSocket(socket);
                }
                return observeServerInstruction(socket, instruction);
            }
            synchronized (gate) {
                requireActiveSocket(socket);
                return observeServerInstruction(socket, instruction);
            }
        }
        catch (GuacamoleException failure) {
            emitDiagnostic("SERVER", socket, instruction, failure);
            throw failure;
        }
    }

    private boolean startsExternalTransfer(GuacamoleInstruction instruction) {
        if (instruction == null)
            return false;
        String opcode = instruction.getOpcode();
        if ("put".equals(opcode) || "file".equals(opcode))
            return true;
        if (!"body".equals(opcode))
            return false;
        List<String> args = instruction.getArgs();
        return args != null && args.size() == 4
                && !FILESYSTEM_INDEX_MIME.equals(args.get(2));
    }

    boolean knownFileDataStream(LeaseTransferSocket socket, String streamValue,
            boolean server) throws GuacamoleException {
        String stream = streamId(streamValue);
        synchronized (gate) {
            return hasTransfer(socket, server ? LeaseTransferEventBridge.Direction.DOWNLOAD
                    : LeaseTransferEventBridge.Direction.UPLOAD, stream)
                    || hasMetadata(socket, stream,
                            server ? MetadataDataDirection.SERVER : MetadataDataDirection.CLIENT);
        }
    }

    private boolean observeServerInstruction(LeaseTransferSocket socket,
            GuacamoleInstruction instruction) throws GuacamoleException {
        requireInstruction(instruction);
        String opcode = instruction.getOpcode();
        List<String> args = instruction.getArgs();
        if ("disconnect".equals(opcode)) {
            requireArgumentsExact(args, 0, "disconnect");
            disconnectSocket(socket);
            return true;
        }
        else if ("body".equals(opcode)) {
            requireArgumentsExact(args, 4, "body");
            // Guacamole body is object, stream, mimetype, name.  The object
            // token is retained on state; stream is the second argument.
            if (FILESYSTEM_INDEX_MIME.equals(args.get(2))) {
                clearAdmission(socket, "SERVER", args.get(1));
                startMetadata(socket, args.get(1), MetadataDataDirection.SERVER,
                        args.get(0), args.get(3));
            }
            else {
                clearAdmission(socket, "SERVER", args.get(1));
                return startTransfer(socket, LeaseTransferEventBridge.Direction.DOWNLOAD,
                        args.get(1), args.get(0), safeDownloadFilename(args.get(3)), "body",
                        args.get(3), "SERVER");
            }
            return true;
        }
        else if ("file".equals(opcode)) {
            requireArgumentsExact(args, 3, "file");
            clearAdmission(socket, "SERVER", args.get(0));
            String filename = safeDownloadFilename(args.get(2));
            return startTransfer(socket, LeaseTransferEventBridge.Direction.DOWNLOAD,
                    args.get(0), null, filename, "file",
                    args.get(2), "SERVER");
        }
        else if ("blob".equals(opcode)) {
            requireArgumentsExact(args, 2, "blob");
            String stream = streamId(args.get(0));
            if (isMetadataTerminal(socket, stream)
                    || (!hasMetadata(socket, stream)
                    && isTransferTerminal(socket,
                    LeaseTransferEventBridge.Direction.DOWNLOAD, stream))) {
                emitLateStreamDiagnostic("SERVER", socket, instruction);
                return false;
            }
            if (consumeMetadataBlob(socket, args.get(0), MetadataDataDirection.SERVER))
                return true;
            if (!hasTransfer(socket, LeaseTransferEventBridge.Direction.DOWNLOAD, stream)) {
                validateBlobEncoding(args.get(1));
                return true;
            }
            return addBlob(socket, LeaseTransferEventBridge.Direction.DOWNLOAD,
                    args.get(0), args.get(1));
        }
        else if ("end".equals(opcode)) {
            requireArgumentsExact(args, 1, "end");
            String stream = streamId(args.get(0));
            if (isMetadataTerminal(socket, stream)
                    || (!hasMetadata(socket, stream)
                    && isTransferTerminal(socket,
                    LeaseTransferEventBridge.Direction.DOWNLOAD, stream))) {
                emitLateStreamDiagnostic("SERVER", socket, instruction);
                return false;
            }
            if (completeMetadata(socket, args.get(0), MetadataDataDirection.SERVER))
                return true;
            if (!hasTransfer(socket, LeaseTransferEventBridge.Direction.DOWNLOAD, stream))
                return true;
            completeDownload(socket, args.get(0));
            return true;
        }
        else if ("ack".equals(opcode)) {
            requireArgumentsExact(args, 3, "ack");
            String stream = streamId(args.get(0));
            int status = parseStatus(args.get(2), "ack code");
            if (!hasMetadata(socket, stream)
                    && !hasTransfer(socket,
                    LeaseTransferEventBridge.Direction.UPLOAD, stream)
                    && hasBlockingTransferTerminal(socket, stream)) {
                emitLateStreamDiagnostic("SERVER", socket, instruction);
                return false;
            }
            if (acknowledgeMetadata(socket, args.get(0), MetadataDataDirection.SERVER, status))
                return true;
            // Server ACKs retain the pre-existing transfer semantics: a
            // non-zero ACK fails whichever registered transfer owns the
            // stream (including a download), while a success ACK can advance
            // an upload.  Only a truly unregistered stream is external and
            // therefore transparent under R1.
            if (!hasTransfer(socket, LeaseTransferEventBridge.Direction.UPLOAD, stream)
                    && !hasTransfer(socket, LeaseTransferEventBridge.Direction.DOWNLOAD, stream))
                return true;
            acknowledgeUpload(socket, args.get(0), status);
            return true;
        }
        else if ("error".equals(opcode)) {
            return observeError(socket, args, "SERVER");
        }
        return true;
    }

    /**
     * Error instructions have the same stream/socket scope in both
     * directions. Metadata is consumed first so a browser-side filesystem
     * failure cannot be mistaken for a real file-transfer failure. An
     * unregistered stream is outside this extension's state machine and is
     * therefore forwarded without transfer or audit side effects.
     */
    private boolean observeError(LeaseTransferSocket socket, List<String> args,
            String protocolDirection)
            throws GuacamoleException {
        if (args == null || (args.size() != 2 && args.size() != 3))
            throw new GuacamoleException("Invalid error instruction");
        if (args.size() == 2) {
            clearMetadata(socket);
            failSocket(socket,
                    "GUAC_ERROR_" + parseStatus(args.get(1), "error code"));
            return true;
        }
        else {
            String stream = streamId(args.get(0));
            int status = parseStatus(args.get(2), "error code");
            LeaseTransferEventBridge.Direction transferDirection =
                    transferDirection(protocolDirection);
            if (hasBlockingTransferTerminal(socket, stream)
                    && !hasMetadata(socket, stream)) {
                emitLateStreamDiagnostic(protocolDirection, socket,
                        new GuacamoleInstruction("error", args.get(0), args.get(1), args.get(2)));
                return false;
            }
            if (!hasRegisteredStream(socket, stream))
                return true;
            if (removeMetadata(socket, stream) == null)
                failAnyDirection(socket, stream, "GUAC_ERROR_" + status);
            return true;
        }
    }

    void cancelSocket(LeaseTransferSocket socket, String reason) {
        cancelSocket(socket, reason, Long.MAX_VALUE);
    }

    void cancelSocket(LeaseTransferSocket socket, String reason,
            long maxTransferEpoch) {
        String safeReason = cancelReason(reason);
        List<TransferState> cancelled = new ArrayList<TransferState>();
        synchronized (gate) {
            for (TransferState state : transfers.values()) {
                if (state.socket == socket && state.transferEpoch <= maxTransferEpoch
                        && transfers.remove(state.key, state)) {
                    state.terminal = true;
                    rememberTransferTerminal(state);
                    cancelled.add(state);
                }
            }
        }
        for (TransferState state : cancelled) {
            try {
                eventBridge.cancel(state.context, safeReason, state.byteCount);
            }
            catch (Exception ignored) {
                // Cancellation still sends the protocol abort and never
                // closes the underlying RDP socket.
            }
            socket.sendAbort(state.direction, state.streamId, safeReason);
        }
    }

    void closeSocket(LeaseTransferSocket socket) {
        cancelSocket(socket, "TUNNEL_CLOSED");
        clearMetadata(socket);
    }

    /**
     * A protocol disconnect can arrive before the Guacamole socket wrapper's
     * close callback.  End this decorator generation at that boundary so a
     * later reconnect cannot inherit an in-flight transfer or its terminal
     * marker.  The disconnect instruction itself remains transparent to the
     * underlying tunnel.
     */
    private void disconnectSocket(LeaseTransferSocket socket) {
        socket.retire();
        cancelSocket(socket, "TUNNEL_DISCONNECTED");
        clearMetadata(socket);
    }

    private static String cancelReason(String value) {
        if (value == null)
            return "TRANSFER_CANCELLED";
        for (int index = 0; index < value.length(); index++) {
            if (Character.isISOControl(value.charAt(index)))
                return "TRANSFER_CANCELLED";
        }
        String normalized = value.trim();
        return normalized.matches("[A-Za-z0-9_.:-]{1,96}")
                ? normalized : "TRANSFER_CANCELLED";
    }

    int activeTransferCount() {
        return transfers.size();
    }

    int metadataStreamCount() {
        synchronized (gate) {
            int count = 0;
            for (Map<String, MetadataDataDirection> streams : metadataStreams.values())
                count += streams.size();
            return count;
        }
    }

    private void emitDiagnostic(String direction, LeaseTransferSocket socket,
            GuacamoleInstruction instruction, GuacamoleException failure) {
        boolean active = false;
        boolean recentTerminal = false;
        Admission admission = null;
        String stream = LeaseTransferDiagnostics.safeStream(instruction);
        if (socket != null && !"UNKNOWN".equals(stream)) {
            synchronized (gate) {
                purgeExpiredTerminals();
                // Diagnostic association observes the same socket/stream
                // boundary as the pre-existing protocol route.  Direction is
                // recorded separately and never narrows business matching.
                active = hasMetadata(socket, stream)
                        || transfers.containsKey(key(socket,
                                LeaseTransferEventBridge.Direction.UPLOAD, stream))
                        || transfers.containsKey(key(socket,
                                LeaseTransferEventBridge.Direction.DOWNLOAD, stream));
                recentTerminal = isMetadataTerminal(socket, stream)
                        || hasTransferTerminal(socket, stream);
                admission = admission(socket, direction, stream);
            }
        }
        LeaseTransferDiagnostics.emit(diagnostics, direction, instruction, socket, failure,
                active, recentTerminal,
                connectionGeneration, protocolGeneration, interpreterGeneration,
                admission == null ? "UNKNOWN" : admission.result,
                admission == null ? "UNKNOWN" : admission.bridgeResult,
                socket != null && socket.hasQueuedAbort(transferDirection(direction), stream));
    }

    private void emitAdmission(LeaseTransferSocket socket, String direction,
            String opcode, String stream, String classification, String result,
            String reason, String bridgeResult) {
        LeaseTransferDiagnostics.admission(diagnostics, socket,
                diagnosticDirection(direction), opcode, stream,
                classification, result, reason, bridgeResult, connectionGeneration,
                protocolGeneration, interpreterGeneration);
    }

    private void emitTerminal(LeaseTransferSocket socket, String direction,
            String stream, String classification, String action, String reason) {
        LeaseTransferDiagnostics.terminal(diagnostics, socket,
                diagnosticDirection(direction), stream,
                classification, action, reason, connectionGeneration, protocolGeneration,
                interpreterGeneration);
    }

    /** Normalize protocol-side CLIENT/SERVER labels to the data direction used
     * by every correlation event. */
    private static String diagnosticDirection(String direction) {
        if ("CLIENT".equals(direction))
            return "UPLOAD";
        if ("SERVER".equals(direction))
            return "DOWNLOAD";
        if ("UPLOAD".equals(direction) || "DOWNLOAD".equals(direction))
            return direction;
        return "UNKNOWN";
    }

    private void rememberAdmission(LeaseTransferSocket socket, String direction, String stream,
            String result, String bridgeResult) {
        synchronized (gate) {
            LinkedHashMap<String, Admission> socketAdmissions = admissions.get(socket);
            if (socketAdmissions == null) {
                socketAdmissions = new LinkedHashMap<String, Admission>(16, 0.75f, true);
                admissions.put(socket, socketAdmissions);
            }
            socketAdmissions.put(admissionKey(direction, stream), new Admission(result, bridgeResult));
            while (socketAdmissions.size() > metadataTerminalCapacity)
                socketAdmissions.remove(socketAdmissions.keySet().iterator().next());
        }
    }

    private void clearAdmission(LeaseTransferSocket socket, String direction, String stream) {
        synchronized (gate) {
            Map<String, Admission> socketAdmissions = admissions.get(socket);
            if (socketAdmissions != null) {
                socketAdmissions.remove(admissionKey(direction, stream));
                if (socketAdmissions.isEmpty())
                    admissions.remove(socket);
            }
        }
    }

    /** Must be called while holding {@link #gate}. */
    private Admission admission(LeaseTransferSocket socket, String direction, String stream) {
        Map<String, Admission> socketAdmissions = admissions.get(socket);
        return socketAdmissions == null ? null
                : socketAdmissions.get(admissionKey(direction, stream));
    }

    private static String admissionKey(String direction, String stream) {
        return (direction == null ? "UNKNOWN" : direction) + ":" + stream;
    }

    int metadataTerminalCount() {
        synchronized (gate) {
            purgeExpiredMetadataTerminals();
            return metadataTerminals.size();
        }
    }

    int transferTerminalCount() {
        synchronized (gate) {
            purgeExpiredTransferTerminals();
            return transferTerminals.size();
        }
    }

    /**
     * Return whether this socket owns any live or recently terminal state for
     * a stream.  A stream number alone is never sufficient: both the socket
     * identity and transfer direction remain part of the ownership boundary.
     */
    private boolean hasRegisteredStream(LeaseTransferSocket socket, String stream) {
        synchronized (gate) {
            purgeExpiredTerminals();
            return hasMetadata(socket, stream)
                    || hasAnyMetadataTerminal(socket, stream)
                    || hasTransferTerminal(socket, stream)
                    || transfers.containsKey(key(socket,
                            LeaseTransferEventBridge.Direction.UPLOAD, stream))
                    || transfers.containsKey(key(socket,
                            LeaseTransferEventBridge.Direction.DOWNLOAD, stream));
        }
    }

    private boolean hasTransfer(LeaseTransferSocket socket,
            LeaseTransferEventBridge.Direction direction, String stream) {
        synchronized (gate) {
            return transfers.containsKey(key(socket, direction, stream));
        }
    }

    private void emitLateStreamDiagnostic(String direction, LeaseTransferSocket socket,
            GuacamoleInstruction instruction) {
        String stream = LeaseTransferDiagnostics.safeStream(instruction);
        String opcode = instruction == null ? "UNKNOWN" : instruction.getOpcode();
        boolean active;
        boolean recentTerminal;
        Admission admission;
        synchronized (gate) {
            purgeExpiredTerminals();
            active = hasMetadata(socket, stream)
                    || transfers.containsKey(key(socket,
                            LeaseTransferEventBridge.Direction.UPLOAD, stream))
                    || transfers.containsKey(key(socket,
                            LeaseTransferEventBridge.Direction.DOWNLOAD, stream));
            recentTerminal = isMetadataTerminal(socket, stream)
                    || hasTransferTerminal(socket, stream);
            admission = admission(socket, direction, stream);
        }
        String classification = terminalClassification(socket, stream, direction);
        LeaseTransferDiagnostics.admission(diagnostics, socket, direction,
                opcode, stream, classification, "DROPPED",
                "FOREIGN_OR_LATE_STREAM_DROPPED", "NOT_ATTEMPTED", connectionGeneration,
                protocolGeneration, interpreterGeneration);
        LeaseTransferDiagnostics.emitRejection(diagnostics, direction, opcode, stream, socket,
                "FOREIGN_OR_LATE_STREAM_DROPPED", "FOREIGN_OR_LATE_STREAM_DROPPED",
                classification, active, recentTerminal, true,
                socket != null && socket.hasQueuedAbort(transferDirection(direction), stream),
                connectionGeneration, protocolGeneration, interpreterGeneration,
                admission == null ? "UNKNOWN" : admission.result,
                "NOT_ATTEMPTED");
    }

    private String terminalClassification(LeaseTransferSocket socket, String stream,
            String protocolDirection) {
        if (socket == null || "UNKNOWN".equals(stream))
            return "UNKNOWN";
        synchronized (gate) {
            purgeExpiredTerminals();
            MetadataDataDirection metadataDirection = metadataDirection(protocolDirection);
            if (metadataDirection != null && isMetadataTerminal(socket, stream, metadataDirection))
                return "METADATA";
            if (isMetadataTerminal(socket, stream))
                return "METADATA";
            LeaseTransferEventBridge.Direction transferDirection =
                    transferDirection(protocolDirection);
            if (transferDirection != null && isTransferTerminal(socket, transferDirection, stream))
                return "FILE";
            if (isTransferTerminal(socket, stream))
                return "FILE";
            return "UNKNOWN";
        }
    }

    private static MetadataDataDirection metadataDirection(String protocolDirection) {
        if ("CLIENT".equals(protocolDirection))
            return MetadataDataDirection.CLIENT;
        if ("SERVER".equals(protocolDirection))
            return MetadataDataDirection.SERVER;
        return null;
    }

    private static LeaseTransferEventBridge.Direction transferDirection(
            String protocolDirection) {
        if ("CLIENT".equals(protocolDirection))
            return LeaseTransferEventBridge.Direction.UPLOAD;
        if ("SERVER".equals(protocolDirection))
            return LeaseTransferEventBridge.Direction.DOWNLOAD;
        return null;
    }

    private boolean isMetadataTerminal(LeaseTransferSocket socket, String stream,
            MetadataDataDirection direction) {
        if (direction == null)
            return false;
        synchronized (gate) {
            purgeExpiredMetadataTerminals();
            MetadataTerminal terminal = metadataTerminals.get(
                    new MetadataTerminalKey(socket, stream));
            return terminal != null && terminal.dataDirection == direction;
        }
    }

    /** Preserve the pre-diagnostic routing rule: any metadata terminal on the
     * same socket/stream absorbs protocol-terminal frames, regardless of the
     * direction used only for diagnostic correlation. */
    private boolean isMetadataTerminal(LeaseTransferSocket socket, String stream) {
        synchronized (gate) {
            purgeExpiredMetadataTerminals();
            return metadataTerminals.containsKey(new MetadataTerminalKey(socket, stream));
        }
    }

    private boolean isTransferTerminal(LeaseTransferSocket socket,
            LeaseTransferEventBridge.Direction direction, String stream) {
        synchronized (gate) {
            purgeExpiredTransferTerminals();
            return transferTerminals.containsKey(new TransferTerminalKey(socket, direction, stream));
        }
    }

    /** Preserve the pre-diagnostic any-direction terminal absorption rule. */
    private boolean isTransferTerminal(LeaseTransferSocket socket, String stream) {
        synchronized (gate) {
            purgeExpiredTransferTerminals();
            return hasTransferTerminal(socket, stream);
        }
    }

    private boolean startTransfer(LeaseTransferSocket socket,
            LeaseTransferEventBridge.Direction direction, String streamValue,
            String objectId, String filename, String opcode) throws GuacamoleException {
        return startTransfer(socket, direction, streamValue, objectId, filename, opcode,
                filename, direction == LeaseTransferEventBridge.Direction.UPLOAD
                        ? "CLIENT" : "SERVER");
    }

    private boolean startTransfer(LeaseTransferSocket socket,
            LeaseTransferEventBridge.Direction direction, String streamValue,
            String objectId, String filename, String opcode, String pathValue)
            throws GuacamoleException {
        return startTransfer(socket, direction, streamValue, objectId, filename, opcode,
                pathValue, direction == LeaseTransferEventBridge.Direction.UPLOAD
                        ? "CLIENT" : "SERVER");
    }

    private boolean startTransfer(LeaseTransferSocket socket,
            LeaseTransferEventBridge.Direction direction, String streamValue,
            String objectId, String filename, String opcode, String pathValue,
            String protocolDirection)
            throws GuacamoleException {
        String stream = streamId(streamValue);
        clearAdmission(socket, protocolDirection, stream);
        String object;
        try {
            object = objectId == null ? null : objectId(objectId);
        }
        catch (GuacamoleException failure) {
            rememberAdmission(socket, protocolDirection, stream, "REJECTED", "NOT_ATTEMPTED");
            emitAdmission(socket, protocolDirection, opcode, stream, "FILE", "REJECTED",
                    failure.getMessage(), "NOT_ATTEMPTED");
            throw failure;
        }
        // A browser put names the remote object path in the filename slot.
        // Resolve the path only for the upload opcode, retaining the
        // irreversible leaf for the audit context.  The legacy file opcode
        // carries a leaf name and remains subject to the strict leaf-only
        // contract.
        String safeFilename;
        try {
            safeFilename = direction == LeaseTransferEventBridge.Direction.UPLOAD
                    && "put".equals(opcode) ? safeUploadFilename(filename)
                    : validateFilename(filename);
        }
        catch (GuacamoleException failure) {
            // Once a production resolver is active, malformed or
            // unverifiable object paths are per-stream failures.  Preserve
            // the RDP tunnel and let the browser observe the stream abort.
            if (pathResolver != null) {
                rejectTransfer(socket, protocolDirection, direction, stream, opcode,
                        "FILE_TRANSFER_PATH_UNAVAILABLE");
                return false;
            }
            rememberAdmission(socket, protocolDirection, stream, "REJECTED", "NOT_ATTEMPTED");
            emitAdmission(socket, protocolDirection, opcode, stream, "FILE", "REJECTED",
                    failure.getMessage(), "NOT_ATTEMPTED");
            throw failure;
        }
        if (pathResolver != null) {
            try {
                String relativePath = direction == LeaseTransferEventBridge.Direction.DOWNLOAD
                        ? normalizeDownloadPath(pathValue)
                        : resolverPath(pathValue);
                if (relativePath.startsWith("/"))
                    relativePath = relativePath.substring(1);
                if (direction == LeaseTransferEventBridge.Direction.UPLOAD)
                    pathResolver.resolveUpload(relativePath);
                else
                    pathResolver.resolveDownload(relativePath);
            }
            catch (GuacamoleException | IllegalArgumentException failure) {
                rejectTransfer(socket, protocolDirection, direction, stream, opcode,
                        "FILE_TRANSFER_PATH_UNAVAILABLE");
                return false;
            }
        }
        TransferState state;
        synchronized (gate) {
            synchronized (LeaseTransferRegistry.admissionLock()) {
                // Global cancellation and transfer admission share the registry's
                // process-wide lock below. The registry flips the switch before
                // asking each live socket to cancel; holding it through admission
                // prevents a racing caller from inserting after cancellation.
                String rejectionReason = LeaseTransferRegistry
                        .transferRejectionReason(LeaseTransferProtocol.admissionKey(leaseId, operatorId));
                if (rejectionReason != null) {
                    rejectTransfer(socket, protocolDirection, direction, stream, opcode,
                            rejectionReason);
                    return false;
                }
                if ((direction == LeaseTransferEventBridge.Direction.UPLOAD
                        && !policy.isUploadEnabled())
                        || (direction == LeaseTransferEventBridge.Direction.DOWNLOAD
                        && !policy.isDownloadEnabled())) {
                    rejectTransfer(socket, protocolDirection, direction, stream, opcode,
                            "FILE_TRANSFER_DIRECTION_DISABLED");
                    return false;
                }
                if (hasMetadata(socket, stream)) {
                    rejectTransfer(socket, protocolDirection, direction, stream, opcode,
                            "FILE_TRANSFER_STREAM_BUSY");
                    return false;
                }
                LeaseTransferEventBridge.Direction opposite =
                        direction == LeaseTransferEventBridge.Direction.UPLOAD
                        ? LeaseTransferEventBridge.Direction.DOWNLOAD
                        : LeaseTransferEventBridge.Direction.UPLOAD;
                if (hasTransfer(socket, opposite, stream)) {
                    rejectTransfer(socket, protocolDirection, direction, stream, opcode,
                            "FILE_TRANSFER_STREAM_BUSY");
                    return false;
                }
                if (hasDirection(direction)) {
                    rejectTransfer(socket, protocolDirection, direction, stream, opcode,
                            "FILE_TRANSFER_DIRECTION_BUSY");
                    return false;
                }
                if (!socket.isActive())
                    throw new GuacamoleException("FILE_TRANSFER_SOCKET_NOT_REGISTERED");
                LeaseTransferEventBridge.EventContext context;
                try {
                    context = context(direction, nextTransferId(), safeFilename);
                }
                catch (GuacamoleException failure) {
                    rejectTransfer(socket, protocolDirection, direction, stream, opcode,
                            "FILE_TRANSFER_ID_UNAVAILABLE");
                    return false;
                }
                // A valid new transfer supersedes a prior terminal record with the
                // same socket/stream identity in either direction. This keeps
                // stream reuse explicit and prevents an opposite-direction stale
                // terminal from swallowing the new transfer's control frames.
                forgetMetadataTerminal(socket, stream);
                forgetTransferTerminal(socket,
                        LeaseTransferEventBridge.Direction.UPLOAD, stream);
                forgetTransferTerminal(socket,
                        LeaseTransferEventBridge.Direction.DOWNLOAD, stream);
                state = new TransferState(
                        key(socket, direction, stream), socket, direction,
                        stream, object, context,
                        LeaseTransferRegistry.globalTransferEpoch());
                state.startPending = true;
                transfers.put(state.key, state);
            }
        }
        try {
            // The audit bridge is synchronous by contract, but it is an
            // external control-plane callback. Keep it outside both the
            // interpreter gate and the process-wide admission lock so a slow
            // control request cannot stall ordinary RDP instructions.
            eventBridge.start(state.context);
        }
        catch (Exception exception) {
            return failPendingStart(state, protocolDirection, opcode);
        }
        synchronized (gate) {
            if (!state.startPending || state.terminal
                    || transfers.get(state.key) != state || !socket.isActive()) {
                if (state.startPending && transfers.remove(state.key, state)) {
                    state.startPending = false;
                    state.terminal = true;
                    rememberTransferTerminal(state);
                }
                return false;
            }
            state.startPending = false;
            rememberAdmission(socket, protocolDirection, stream, "STARTED", "SUCCESS");
            emitAdmission(socket, protocolDirection, opcode, stream, "FILE",
                    "STARTED", "TRANSFER_STARTED", "SUCCESS");
        }
        return true;
    }

    private boolean failPendingStart(TransferState state, String protocolDirection,
            String opcode) {
        boolean ownsState = false;
        synchronized (gate) {
            if (state.startPending && transfers.remove(state.key, state)) {
                state.startPending = false;
                state.terminal = true;
                rememberAdmission(state.socket, protocolDirection, state.streamId,
                        "REJECTED", "FAILED");
                rememberTransferTerminal(state);
                ownsState = true;
            }
        }
        if (!ownsState)
            return false;
        emitAdmission(state.socket, protocolDirection, opcode, state.streamId, "FILE",
                "REJECTED", "TRANSFER_START_AUDIT_FAILED", "FAILED");
        state.socket.sendAbort(state.direction, state.streamId,
                "TRANSFER_START_AUDIT_FAILED");
        LeaseTransferDiagnostics.emitRejection(diagnostics,
                diagnosticDirection(protocolDirection), opcode, state.streamId, state.socket,
                "TRANSFER_START_AUDIT_FAILED", "TRANSFER_START_AUDIT_FAILED", "FILE",
                false, false, false, state.socket.hasQueuedAbort(state.direction, state.streamId),
                connectionGeneration, protocolGeneration, interpreterGeneration,
                "REJECTED", "FAILED");
        return false;
    }

    private void rejectTransfer(LeaseTransferSocket socket, String protocolDirection,
            LeaseTransferEventBridge.Direction direction, String stream, String opcode,
            String reason) {
        rememberAdmission(socket, protocolDirection, stream, "REJECTED", "NOT_ATTEMPTED");
        emitAdmission(socket, protocolDirection,
                opcode, stream, "FILE", "REJECTED", reason, "NOT_ATTEMPTED");
        synchronized (gate) {
            // A rejected stream is terminal from this decorator's point of
            // view.  Absorb subsequent blob/end frames until an explicitly
            // accepted new transfer removes the marker, while leaving the
            // underlying RDP tunnel alive.
            rememberTransferTerminal(socket, direction, stream);
        }
        socket.sendAbort(direction, stream, reason);
        LeaseTransferDiagnostics.emitRejection(diagnostics,
                diagnosticDirection(protocolDirection), opcode, stream, socket, reason, reason,
                "FILE", false, false, false,
                socket.hasQueuedAbort(direction, stream), connectionGeneration,
                protocolGeneration, interpreterGeneration, "REJECTED", "NOT_ATTEMPTED");
    }

    private void startMetadata(LeaseTransferSocket socket, String streamValue,
            MetadataDataDirection dataDirection, String objectValue, String path)
            throws GuacamoleException {
        String stream = streamId(streamValue);
        String protocolDirection = dataDirection == null ? "UNKNOWN" : dataDirection.name();
        clearAdmission(socket, protocolDirection, stream);
        if (dataDirection == null)
            throw new GuacamoleException("FILE_TRANSFER_STREAM_DIRECTION_INVALID");
        try {
            objectId(objectValue);
            validateMetadataPath(path);
        }
        catch (GuacamoleException failure) {
            rememberAdmission(socket, protocolDirection, stream, "REJECTED", "NOT_ATTEMPTED");
            emitAdmission(socket, protocolDirection, "body", stream, "METADATA",
                    "REJECTED", failure.getMessage(), "NOT_ATTEMPTED");
            throw failure;
        }
        synchronized (gate) {
            if (transfers.containsKey(key(socket,
                    LeaseTransferEventBridge.Direction.UPLOAD, stream))
                    || transfers.containsKey(key(socket,
                            LeaseTransferEventBridge.Direction.DOWNLOAD, stream)))
                throw new GuacamoleException("FILE_TRANSFER_STREAM_BUSY");
            forgetMetadataTerminal(socket, stream);
            // A newly registered metadata stream explicitly reuses the
            // socket/stream identity and therefore supersedes either
            // direction's bounded transfer tombstone.
            forgetTransferTerminal(socket,
                    LeaseTransferEventBridge.Direction.UPLOAD, stream);
            forgetTransferTerminal(socket,
                    LeaseTransferEventBridge.Direction.DOWNLOAD, stream);
            Map<String, MetadataDataDirection> socketStreams = metadataStreams.get(socket);
            if (socketStreams == null) {
                socketStreams = new HashMap<String, MetadataDataDirection>();
                metadataStreams.put(socket, socketStreams);
            }
            if (socketStreams.containsKey(stream))
                throw new GuacamoleException("FILE_TRANSFER_STREAM_BUSY");
            socketStreams.put(stream, dataDirection);
            rememberAdmission(socket, protocolDirection, stream, "STARTED", "NOT_ATTEMPTED");
            emitAdmission(socket, dataDirection.name(), "body", stream, "METADATA",
                    "STARTED", "METADATA_STARTED", "NOT_ATTEMPTED");
        }
    }

    private boolean consumeMetadataBlob(LeaseTransferSocket socket, String streamValue,
            MetadataDataDirection dataDirection) throws GuacamoleException {
        String stream = streamId(streamValue);
        if (dataDirection == null)
            throw new GuacamoleException("FILE_TRANSFER_STREAM_DIRECTION_INVALID");
        synchronized (gate) {
            purgeExpiredMetadataTerminals();
            Map<String, MetadataDataDirection> socketStreams = metadataStreams.get(socket);
            MetadataDataDirection activeDirection = socketStreams == null
                    ? null : socketStreams.get(stream);
            MetadataTerminal terminal = metadataTerminals.get(
                    new MetadataTerminalKey(socket, stream));
            return activeDirection == dataDirection
                    || (terminal != null && terminal.dataDirection == dataDirection);
        }
    }

    private boolean completeMetadata(LeaseTransferSocket socket, String streamValue,
            MetadataDataDirection dataDirection) throws GuacamoleException {
        String stream = streamId(streamValue);
        if (dataDirection == null)
            throw new GuacamoleException("FILE_TRANSFER_STREAM_DIRECTION_INVALID");
        synchronized (gate) {
            purgeExpiredMetadataTerminals();
            Map<String, MetadataDataDirection> socketStreams = metadataStreams.get(socket);
            if (socketStreams != null && socketStreams.get(stream) == dataDirection) {
                socketStreams.remove(stream);
                if (socketStreams.isEmpty())
                    metadataStreams.remove(socket);
                rememberMetadataTerminal(socket, stream, dataDirection);
                return true;
            }
            MetadataTerminal terminal = metadataTerminals.get(
                    new MetadataTerminalKey(socket, stream));
            return terminal != null && terminal.dataDirection == dataDirection;
        }
    }

    private boolean acknowledgeMetadata(LeaseTransferSocket socket, String streamValue,
            MetadataDataDirection ackDirection, int status) throws GuacamoleException {
        String stream = streamId(streamValue);
        if (ackDirection == null)
            throw new GuacamoleException("FILE_TRANSFER_STREAM_DIRECTION_INVALID");
        synchronized (gate) {
            purgeExpiredMetadataTerminals();
            Map<String, MetadataDataDirection> socketStreams = metadataStreams.get(socket);
            MetadataDataDirection activeDirection = socketStreams == null
                    ? null : socketStreams.get(stream);
            if (activeDirection != null) {
                // ACKs belong to the opposite side of the data stream.  A
                // same-direction ACK is an invalid protocol ordering and
                // must not release the active metadata reservation, whether
                // the status is success or failure.
                if (activeDirection == ackDirection)
                    throw new GuacamoleException("FILE_TRANSFER_STREAM_NOT_STARTED");
                if (status != 0) {
                    socketStreams.remove(stream);
                    if (socketStreams.isEmpty())
                        metadataStreams.remove(socket);
                    // A failed metadata handshake is terminal too. This
                    // absorbs the browser/guacd late blob/end pair instead of
                    // misclassifying it as an external file stream.
                    rememberMetadataTerminal(socket, stream, activeDirection);
                }
                return true;
            }
            MetadataTerminal terminal = metadataTerminals.get(
                    new MetadataTerminalKey(socket, stream));
            // A terminal metadata record is no longer an active transfer.
            // Any structurally valid late ACK is therefore consumed as a
            // harmless protocol duplicate; it must never fall through to a
            // transfer failure path merely because its direction differs.
            if (terminal != null)
                return true;
            return false;
        }
    }

    private MetadataDataDirection removeMetadata(LeaseTransferSocket socket, String stream) {
        synchronized (gate) {
            Map<String, MetadataDataDirection> socketStreams = metadataStreams.get(socket);
            if (socketStreams == null)
                return null;
            MetadataDataDirection removed = socketStreams.remove(stream);
            if (removed == null)
                return null;
            if (socketStreams.isEmpty())
                metadataStreams.remove(socket);
            // Errors terminate the metadata stream just like end. Keep a
            // bounded tombstone so subsequent protocol-terminal duplicates
            // are diagnosed and dropped without closing the tunnel.
            rememberMetadataTerminal(socket, stream, removed);
            return removed;
        }
    }

    private void clearMetadata(LeaseTransferSocket socket) {
        synchronized (gate) {
            Map<String, MetadataDataDirection> active = metadataStreams.remove(socket);
            if (active != null) {
                for (Map.Entry<String, MetadataDataDirection> entry : active.entrySet())
                    emitTerminal(socket, entry.getValue() == null ? "UNKNOWN"
                            : entry.getValue().name(), entry.getKey(), "METADATA", "CLEAR",
                            "SOCKET_CLEAR");
            }
            Iterator<Map.Entry<MetadataTerminalKey, MetadataTerminal>> terminals =
                    metadataTerminals.entrySet().iterator();
            while (terminals.hasNext()) {
                Map.Entry<MetadataTerminalKey, MetadataTerminal> entry = terminals.next();
                if (entry.getKey().socket == socket) {
                    terminals.remove();
                    emitTerminal(socket, entry.getValue().dataDirection == null ? "UNKNOWN"
                            : entry.getValue().dataDirection.name(), entry.getKey().stream,
                            "METADATA", "CLEAR", "SOCKET_CLEAR");
                }
            }
            Iterator<Map.Entry<TransferTerminalKey, TransferTerminal>> transferTerminalKeys =
                    transferTerminals.entrySet().iterator();
            while (transferTerminalKeys.hasNext()) {
                Map.Entry<TransferTerminalKey, TransferTerminal> entry =
                        transferTerminalKeys.next();
                if (entry.getKey().socket == socket) {
                    transferTerminalKeys.remove();
                    emitTerminal(socket, entry.getKey().direction == null ? "UNKNOWN"
                            : entry.getKey().direction.name(), entry.getKey().stream,
                            "FILE", "CLEAR", "SOCKET_CLEAR");
                }
            }
            admissions.remove(socket);
        }
    }

    private void forgetMetadataTerminal(LeaseTransferSocket socket, String stream) {
        purgeExpiredMetadataTerminals();
        MetadataTerminal terminal = metadataTerminals.remove(
                new MetadataTerminalKey(socket, stream));
        if (terminal != null)
            emitTerminal(socket, terminal.dataDirection == null ? "UNKNOWN"
                    : terminal.dataDirection.name(), stream, "METADATA", "CLEAR",
                    "STREAM_REUSED");
    }

    private void forgetTransferTerminal(LeaseTransferSocket socket,
            LeaseTransferEventBridge.Direction direction, String stream) {
        purgeExpiredTransferTerminals();
        TransferTerminal terminal = transferTerminals.remove(
                new TransferTerminalKey(socket, direction, stream));
        if (terminal != null)
            emitTerminal(socket, direction == null ? "UNKNOWN" : direction.name(), stream,
                    "FILE", "CLEAR", "STREAM_REUSED");
    }

    private void rememberMetadataTerminal(LeaseTransferSocket socket, String stream,
            MetadataDataDirection dataDirection) {
        purgeExpiredMetadataTerminals();
        MetadataTerminalKey terminalKey = new MetadataTerminalKey(socket, stream);
        MetadataTerminal previous = metadataTerminals.remove(terminalKey);
        if (previous != null)
            emitTerminal(socket, previous.dataDirection == null ? "UNKNOWN"
                    : previous.dataDirection.name(), stream, "METADATA", "CLEAR",
                    "TERMINAL_REPLACED");
        metadataTerminals.put(terminalKey,
                new MetadataTerminal(dataDirection, clockNanos.getAsLong()));
        emitTerminal(socket, dataDirection == null ? "UNKNOWN" : dataDirection.name(),
                stream, "METADATA", "CREATE", "METADATA_TERMINAL");
        while (metadataTerminals.size() > metadataTerminalCapacity)
            evictMetadataTerminal();
    }

    private void evictMetadataTerminal() {
        Iterator<Map.Entry<MetadataTerminalKey, MetadataTerminal>> iterator =
                metadataTerminals.entrySet().iterator();
        if (!iterator.hasNext())
            return;
        Map.Entry<MetadataTerminalKey, MetadataTerminal> entry = iterator.next();
        iterator.remove();
        MetadataTerminalKey key = entry.getKey();
        MetadataTerminal value = entry.getValue();
        emitTerminal(key.socket, value.dataDirection == null ? "UNKNOWN"
                : value.dataDirection.name(), key.stream, "METADATA", "EVICT",
                "TERMINAL_CAPACITY");
    }

    private void purgeExpiredMetadataTerminals() {
        long now = clockNanos.getAsLong();
        Iterator<Map.Entry<MetadataTerminalKey, MetadataTerminal>> terminals =
                metadataTerminals.entrySet().iterator();
        while (terminals.hasNext()) {
            Map.Entry<MetadataTerminalKey, MetadataTerminal> entry = terminals.next();
            MetadataTerminalKey key = entry.getKey();
            MetadataTerminal terminal = entry.getValue();
            long closedAt = terminal.closedAtNanos;
            if (now >= closedAt && now - closedAt >= metadataTerminalTtlNanos) {
                terminals.remove();
                emitTerminal(key.socket, terminal.dataDirection == null ? "UNKNOWN"
                        : terminal.dataDirection.name(), key.stream, "METADATA", "EXPIRE",
                        "TTL");
            }
        }
    }

    private boolean hasMetadata(LeaseTransferSocket socket, String stream) {
        Map<String, MetadataDataDirection> socketStreams = metadataStreams.get(socket);
        return socketStreams != null && socketStreams.containsKey(stream);
    }

    private boolean hasMetadata(LeaseTransferSocket socket, String stream,
            MetadataDataDirection direction) {
        Map<String, MetadataDataDirection> socketStreams = metadataStreams.get(socket);
        return socketStreams != null && socketStreams.get(stream) == direction;
    }

    private boolean hasAnyMetadataTerminal(LeaseTransferSocket socket, String stream) {
        return metadataTerminals.containsKey(new MetadataTerminalKey(socket, stream));
    }

    private static void validateBlobEncoding(String encoded) throws GuacamoleException {
        try {
            Base64.getDecoder().decode(encoded);
        }
        catch (IllegalArgumentException exception) {
            throw new GuacamoleException("INVALID_BLOB_BASE64", exception);
        }
    }

    private void purgeExpiredTransferTerminals() {
        long now = clockNanos.getAsLong();
        Iterator<Map.Entry<TransferTerminalKey, TransferTerminal>> terminals =
                transferTerminals.entrySet().iterator();
        while (terminals.hasNext()) {
            Map.Entry<TransferTerminalKey, TransferTerminal> entry = terminals.next();
            TransferTerminalKey key = entry.getKey();
            TransferTerminal terminal = entry.getValue();
            long closedAt = terminal.closedAtNanos;
            if (now >= closedAt && now - closedAt >= metadataTerminalTtlNanos) {
                terminals.remove();
                emitTerminal(key.socket, key.direction == null ? "UNKNOWN" : key.direction.name(),
                        key.stream, "FILE", "EXPIRE", "TTL");
            }
        }
    }

    private void purgeExpiredTerminals() {
        purgeExpiredMetadataTerminals();
        purgeExpiredTransferTerminals();
    }

    /** Must be called while holding {@link #gate}. */
    private boolean hasTransferTerminal(LeaseTransferSocket socket, String stream) {
        purgeExpiredTransferTerminals();
        for (TransferTerminalKey key : transferTerminals.keySet()) {
            if (key.socket == socket && key.stream.equals(stream))
                return true;
        }
        return false;
    }

    /** Must be called while holding {@link #gate}. */
    private boolean hasTransferTerminal(LeaseTransferSocket socket,
            LeaseTransferEventBridge.Direction direction, String stream) {
        if (direction == null)
            return false;
        purgeExpiredTransferTerminals();
        return transferTerminals.containsKey(new TransferTerminalKey(socket, direction, stream));
    }

    /** Must be called while holding {@link #gate}. */
    /** Must be called while holding {@link #gate}. */
    private boolean hasBlockingTransferTerminal(LeaseTransferSocket socket, String stream) {
        purgeExpiredTransferTerminals();
        for (Map.Entry<TransferTerminalKey, TransferTerminal> entry
                : transferTerminals.entrySet()) {
            TransferTerminalKey key = entry.getKey();
            if (key.socket == socket && key.stream.equals(stream)
                    && entry.getValue().outcome == TransferTerminalOutcome.BLOCKED)
                return true;
        }
        return false;
    }

    private void rememberTransferTerminal(TransferState state) {
        rememberTransferTerminal(state, TransferTerminalOutcome.BLOCKED);
    }

    private void rememberTransferTerminal(TransferState state,
            TransferTerminalOutcome outcome) {
        if (state != null)
            rememberTransferTerminal(state.socket, state.direction, state.streamId,
                    outcome, state);
    }

    private void rememberTransferTerminal(LeaseTransferSocket socket,
            LeaseTransferEventBridge.Direction direction, String stream) {
        rememberTransferTerminal(socket, direction, stream, TransferTerminalOutcome.BLOCKED);
    }

    private void rememberTransferTerminal(LeaseTransferSocket socket,
            LeaseTransferEventBridge.Direction direction, String stream,
            TransferTerminalOutcome outcome) {
        rememberTransferTerminal(socket, direction, stream, outcome, null);
    }

    private void rememberTransferTerminal(LeaseTransferSocket socket,
            LeaseTransferEventBridge.Direction direction, String stream,
            TransferTerminalOutcome outcome, TransferState sourceState) {
        purgeExpiredTransferTerminals();
        TransferTerminalKey terminalKey = new TransferTerminalKey(socket, direction, stream);
        TransferTerminal previous = transferTerminals.remove(terminalKey);
        if (previous != null)
            emitTerminal(socket, direction == null ? "UNKNOWN" : direction.name(), stream,
                    "FILE", "CLEAR", "TERMINAL_REPLACED");
        transferTerminals.put(terminalKey,
                new TransferTerminal(outcome, sourceState, clockNanos.getAsLong()));
        emitTerminal(socket, direction == null ? "UNKNOWN" : direction.name(), stream,
                "FILE", "CREATE", outcome == TransferTerminalOutcome.COMPLETED
                        ? "TRANSFER_COMPLETED" : "TRANSFER_BLOCKED");
        while (transferTerminals.size() > metadataTerminalCapacity)
            evictTransferTerminal();
    }

    private void evictTransferTerminal() {
        Iterator<Map.Entry<TransferTerminalKey, TransferTerminal>> iterator =
                transferTerminals.entrySet().iterator();
        if (!iterator.hasNext())
            return;
        TransferTerminalKey key = iterator.next().getKey();
        iterator.remove();
        emitTerminal(key.socket, key.direction == null ? "UNKNOWN" : key.direction.name(),
                key.stream, "FILE", "EVICT", "TERMINAL_CAPACITY");
    }

    private boolean addBlob(LeaseTransferSocket socket,
            LeaseTransferEventBridge.Direction direction,
            String streamValue, String encoded) throws GuacamoleException {
        String stream = streamId(streamValue);
        TransferState state;
        synchronized (gate) {
            state = transfers.get(key(socket, direction, stream));
            if (state == null || state.socket != socket)
                return true;
            if (state.terminal || state.startPending || state.endWriting || state.clientEnded)
                return false;
            try {
                state.byteCount += Base64.getDecoder().decode(encoded).length;
                state.sawBlob = true;
                state.serverSuccessAck = false;
            }
            catch (IllegalArgumentException exception) {
                transfers.remove(state.key, state);
                state.terminal = true;
                rememberTransferTerminal(state);
                boolean auditOk = true;
                try {
                    eventBridge.fail(state.context, "INVALID_BLOB_BASE64", state.byteCount);
                }
                catch (Exception auditException) {
                    auditOk = false;
                    socket.sendAbort(state.direction, state.streamId,
                            "TRANSFER_FAIL_AUDIT_FAILED");
                }
                if (!auditOk)
                    return false;
                throw new GuacamoleException("INVALID_BLOB_BASE64", exception);
            }
        }
        return true;
    }

    @FunctionalInterface
    interface FrameWrite {
        void forward() throws GuacamoleException;
    }

    void forwardEnd(LeaseTransferSocket socket, GuacamoleInstruction instruction, FrameWrite write)
            throws GuacamoleException {
        requireArgumentsExact(instruction.getArgs(), 1, "end");
        String stream = streamId(instruction.getArgs().get(0));
        TransferState state;
        synchronized (gate) {
            requireActiveSocket(socket);
            state = transfers.get(key(socket, LeaseTransferEventBridge.Direction.UPLOAD, stream));
            if (state == null) {
                if (!observeClientInstruction(socket, instruction))
                    return;
            }
            else {
                if (state.startPending || state.endWriting || state.clientEnded || state.terminal
                        || isTransferTerminal(socket, state.direction, stream))
                    return;
                state.endWriting = true;
            }
        }
        try {
            write.forward();
        }
        catch (GuacamoleException | RuntimeException failure) {
            if (state != null) {
                boolean removed;
                synchronized (gate) {
                    removed = transfers.remove(state.key, state);
                    if (removed) {
                        state.terminal = true;
                        rememberTransferTerminal(state);
                    }
                }
                if (removed)
                    failState(state, "TRANSFER_END_WRITE_FAILED");
            }
            throw failure;
        }
        if (state != null) {
            TransferState completed;
            synchronized (gate) {
                if (!socket.isActive() || transfers.get(state.key) != state)
                    return;
                state.endWriting = false;
                completed = finishUploadEnd(state);
            }
            complete(completed);
        }
    }

    private TransferState finishUploadEnd(TransferState state) {
        if (state.terminal || state.startPending || state.endWriting || state.clientEnded)
            return null;
        state.clientEnded = true;
        if (!state.serverSuccessAck)
            return null;
        transfers.remove(state.key, state);
        state.terminal = true;
        rememberTransferTerminal(state, TransferTerminalOutcome.COMPLETED);
        return state;
    }

    private void endUpload(LeaseTransferSocket socket, String streamValue)
            throws GuacamoleException {
        TransferState complete;
        String stream = streamId(streamValue);
        synchronized (gate) {
            TransferState state = transfers.get(key(socket,
                    LeaseTransferEventBridge.Direction.UPLOAD, stream));
            if (state == null || state.socket != socket)
                return;
            complete = finishUploadEnd(state);
        }
        complete(complete);
    }

    private void acknowledgeUpload(LeaseTransferSocket socket, String streamValue, int status)
            throws GuacamoleException {
        String stream = streamId(streamValue);
        if (status != 0) {
            if (!failAnyDirection(socket, stream, "GUAC_ACK_" + status))
                return;
            return;
        }
        TransferState complete = null;
        synchronized (gate) {
            TransferState state = transfers.get(key(socket,
                    LeaseTransferEventBridge.Direction.UPLOAD, stream));
            if (state == null || state.socket != socket)
                return;
            if (state.terminal || state.startPending)
                return;
            state.serverSuccessAck = true;
            if (state.clientEnded) {
                transfers.remove(state.key, state);
                state.terminal = true;
                rememberTransferTerminal(state, TransferTerminalOutcome.COMPLETED);
                complete = state;
            }
        }
        complete(complete);
    }

    private void acknowledgeDownload(LeaseTransferSocket socket,
            String streamValue, int status) throws GuacamoleException {
        if (status != 0 && !failDirection(socket,
                LeaseTransferEventBridge.Direction.DOWNLOAD,
                streamValue, "GUAC_ACK_" + status))
            throw new GuacamoleException("FILE_TRANSFER_STREAM_NOT_STARTED");
    }

    private void completeDownload(LeaseTransferSocket socket, String streamValue)
            throws GuacamoleException {
        String stream = streamId(streamValue);
        TransferState complete;
        synchronized (gate) {
            complete = transfers.get(key(socket,
                    LeaseTransferEventBridge.Direction.DOWNLOAD, stream));
            if (complete == null || complete.socket != socket)
                return;
            if (complete.terminal || complete.startPending)
                return;
            transfers.remove(complete.key, complete);
            complete.terminal = true;
            rememberTransferTerminal(complete, TransferTerminalOutcome.COMPLETED);
        }
        complete(complete);
    }

    private void complete(TransferState state) {
        if (state == null)
            return;
        try {
            eventBridge.complete(state.context, state.byteCount, state.sawBlob);
        }
        catch (Exception exception) {
            boolean ownsTerminal = false;
            synchronized (gate) {
                // Completion audit failure changes the terminal outcome from
                // a late-data-only marker to a blocked stream so retries do
                // not leak instructions after the per-stream abort. Do not
                // touch a newer transfer that legitimately reused the same
                // socket/stream while the audit callback was in flight.
                TransferTerminal terminal = transferTerminals.get(
                        new TransferTerminalKey(state.socket, state.direction, state.streamId));
                if (terminal != null && terminal.sourceState == state
                        && !transfers.containsKey(state.key)) {
                    rememberTransferTerminal(state, TransferTerminalOutcome.BLOCKED);
                    ownsTerminal = true;
                }
            }
            if (ownsTerminal)
                state.socket.sendAbort(state.direction, state.streamId,
                        "TRANSFER_COMPLETE_AUDIT_FAILED");
        }
    }

    private boolean failAnyDirection(LeaseTransferSocket socket, String streamValue,
            String reason) throws GuacamoleException {
        String stream = streamId(streamValue);
        TransferState state = null;
        synchronized (gate) {
            state = transfers.get(key(socket,
                    LeaseTransferEventBridge.Direction.UPLOAD, stream));
            if (state == null)
                state = transfers.get(key(socket,
                        LeaseTransferEventBridge.Direction.DOWNLOAD, stream));
            if (state == null || state.socket != socket)
                return false;
            transfers.remove(state.key, state);
            state.terminal = true;
            rememberTransferTerminal(state);
        }
        failState(state, reason);
        return true;
    }

    private boolean failDirection(LeaseTransferSocket socket,
            LeaseTransferEventBridge.Direction direction,
            String streamValue, String reason) throws GuacamoleException {
        String stream = streamId(streamValue);
        TransferState state;
        synchronized (gate) {
            state = transfers.get(key(socket, direction, stream));
            if (state == null || state.socket != socket)
                return false;
            transfers.remove(state.key, state);
            state.terminal = true;
            rememberTransferTerminal(state);
        }
        failState(state, reason);
        return true;
    }

    private void failSocket(LeaseTransferSocket socket, String reason)
            throws GuacamoleException {
        List<TransferState> failed = new ArrayList<TransferState>();
        synchronized (gate) {
            for (TransferState state : transfers.values()) {
                if (state.socket == socket && transfers.remove(state.key, state)) {
                    state.terminal = true;
                    rememberTransferTerminal(state);
                    failed.add(state);
                }
            }
        }
        for (TransferState state : failed)
            failState(state, reason);
    }

    private static String safeDownloadFilename(String objectPath) throws GuacamoleException {
        String normalizedPath = normalizeDownloadPath(objectPath);
        String[] segments = normalizedPath.split("/", -1);
        int first = normalizedPath.charAt(0) == '/' ? 1 : 0;
        if (first == segments.length)
            throw new GuacamoleException("FILE_TRANSFER_FILENAME_INVALID");
        String leaf = null;
        for (int index = first; index < segments.length; index++) {
            String segment = segments[index];
            validatePathSegment(segment, "FILE_TRANSFER_FILENAME_INVALID");
            leaf = segment;
        }
        if (leaf == null)
            throw new GuacamoleException("FILE_TRANSFER_FILENAME_INVALID");
        // Only the leaf is used to derive the local transfer context. The
        // object path is never passed to a filesystem writer.
        validateFilename(leaf);
        return leaf;
    }

    /**
     * Normalize the path spelling emitted by the RDP file browser.  RDP uses
     * backslashes for virtual-drive paths while the mounted transfer resolver
     * uses POSIX separators.  Normalize only this download input and retain
     * the existing segment/device/traversal checks.
     */
    private static String normalizeDownloadPath(String objectPath)
            throws GuacamoleException {
        if (objectPath == null || objectPath.length() == 0 || objectPath.length() > 4096)
            throw new GuacamoleException("FILE_TRANSFER_FILENAME_INVALID");
        if (objectPath.indexOf('\0') >= 0)
            throw new GuacamoleException("FILE_TRANSFER_FILENAME_INVALID");
        String normalized = objectPath.replace('\\', '/');
        String[] segments = normalized.split("/", -1);
        int first = normalized.charAt(0) == '/' ? 1 : 0;
        if (first == segments.length)
            throw new GuacamoleException("FILE_TRANSFER_FILENAME_INVALID");
        for (int index = first; index < segments.length; index++)
            validatePathSegment(segments[index], "FILE_TRANSFER_FILENAME_INVALID");
        return normalized;
    }

    private static String resolverPath(String value) throws GuacamoleException {
        if (value == null)
            throw new GuacamoleException("FILE_TRANSFER_FILENAME_INVALID");
        int first = 0;
        while (first < value.length() && value.charAt(first) == '/')
            first++;
        if (first == value.length())
            throw new GuacamoleException("FILE_TRANSFER_FILENAME_INVALID");
        return value.substring(first);
    }

    /**
     * Resolve an upload object path to the safe leaf used by the local
     * transfer context.  Guacamole emits one or more leading slash markers
     * for the virtual-drive root; those markers are not filesystem input.
     * Every remaining segment is validated so an internal empty segment or
     * traversal component cannot be smuggled into the guacd drive.
     */
    private static String safeUploadFilename(String objectPath) throws GuacamoleException {
        if (objectPath == null || objectPath.length() == 0 || objectPath.length() > 4096)
            throw new GuacamoleException("FILE_TRANSFER_FILENAME_INVALID");
        if (objectPath.indexOf('\\') >= 0 || objectPath.indexOf('\0') >= 0)
            throw new GuacamoleException("FILE_TRANSFER_FILENAME_INVALID");
        int first = 0;
        while (first < objectPath.length() && objectPath.charAt(first) == '/')
            first++;
        if (first == objectPath.length())
            throw new GuacamoleException("FILE_TRANSFER_FILENAME_INVALID");
        String[] segments = objectPath.substring(first).split("/", -1);
        String leaf = null;
        for (String segment : segments) {
            validatePathSegment(segment, "FILE_TRANSFER_FILENAME_INVALID");
            leaf = segment;
        }
        if (leaf == null)
            throw new GuacamoleException("FILE_TRANSFER_FILENAME_INVALID");
        // validateFilename retains the stricter historical leaf rules (for
        // example rejecting a double-dot filename and Windows device names).
        validateFilename(leaf);
        return leaf;
    }

    private static void validateMetadataPath(String path) throws GuacamoleException {
        if (path == null || path.length() == 0 || path.length() > 4096)
            throw new GuacamoleException("FILE_TRANSFER_METADATA_PATH_INVALID");
        if ("/".equals(path))
            return;
        if (path.indexOf('\\') >= 0 || path.indexOf('\0') >= 0)
            throw new GuacamoleException("FILE_TRANSFER_METADATA_PATH_INVALID");
        String[] segments = path.split("/", -1);
        int first = path.charAt(0) == '/' ? 1 : 0;
        if (first == segments.length)
            throw new GuacamoleException("FILE_TRANSFER_METADATA_PATH_INVALID");
        for (int index = first; index < segments.length; index++) {
            String segment = segments[index];
            validatePathSegment(segment, "FILE_TRANSFER_METADATA_PATH_INVALID");
        }
    }

    private static void validatePathSegment(String segment, String error)
            throws GuacamoleException {
        if (segment == null || segment.length() == 0 || segment.length() > 255
                || segment.trim().isEmpty() || ".".equals(segment) || "..".equals(segment)
                || segment.endsWith(" ") || segment.endsWith("."))
            throw new GuacamoleException(error);
        for (int index = 0; index < segment.length(); index++) {
            char character = segment.charAt(index);
            if (Character.isISOControl(character) || character == 0x7f
                    || character == '\\' || character == ':' || character == '"'
                    || character == '*' || character == '?' || character == '<'
                    || character == '>' || character == '|')
                throw new GuacamoleException(error);
        }
        String base = segment;
        int dot = base.indexOf('.');
        if (dot >= 0)
            base = base.substring(0, dot);
        base = base.replaceAll("[ .]+$", "");
        String upper = base.toUpperCase(Locale.ROOT);
        if ("CON".equals(upper) || "PRN".equals(upper) || "AUX".equals(upper)
                || "NUL".equals(upper) || upper.matches("COM[1-9]")
                || upper.matches("LPT[1-9]"))
            throw new GuacamoleException(error);
    }

    private void failState(TransferState state, String reason) {
        try {
            eventBridge.fail(state.context, reason, state.byteCount);
        }
        catch (Exception exception) {
            state.socket.sendAbort(state.direction, state.streamId,
                    "TRANSFER_FAIL_AUDIT_FAILED");
        }
    }

    private boolean hasDirection(LeaseTransferEventBridge.Direction direction) {
        for (TransferState state : transfers.values()) {
            if (state.direction == direction)
                return true;
        }
        return false;
    }

    private LeaseTransferEventBridge.EventContext context(
            LeaseTransferEventBridge.Direction direction, String transferId, String filename)
            throws GuacamoleException {
        String extension = "unknown";
        int dot = filename.lastIndexOf('.');
        if (dot >= 0 && dot + 1 < filename.length()) {
            String candidate = filename.substring(dot + 1).replaceAll("[^A-Za-z0-9]", "");
            if (!candidate.isEmpty() && candidate.length() <= 32)
                extension = candidate.toLowerCase(Locale.ROOT);
        }
        return new LeaseTransferEventBridge.EventContext(
                leaseId, operatorId, transferId, direction, extension, sha256(filename));
    }

    private String nextTransferId() throws GuacamoleException {
        final UUID generated;
        try {
            generated = transferIdGenerator.next();
        }
        catch (RuntimeException failure) {
            throw new GuacamoleException("FILE_TRANSFER_ID_UNAVAILABLE", failure);
        }
        if (generated == null)
            throw new GuacamoleException("FILE_TRANSFER_ID_UNAVAILABLE");
        return generated.toString();
    }

    /**
     * Lexical filename validation only.  Filesystem symlink/root escape is a
     * deploy/runtime realpath concern and is intentionally not claimed here.
     */
    static String validateFilename(String value) throws GuacamoleException {
        if (value == null || value.length() == 0 || value.length() > 255
                || value.trim().isEmpty() || value.endsWith(" ") || value.endsWith("."))
            throw new GuacamoleException("FILE_TRANSFER_FILENAME_INVALID");
        if (value.indexOf('\0') >= 0 || value.indexOf('/') >= 0
                || value.indexOf('\\') >= 0 || value.indexOf(':') >= 0
                || value.indexOf('"') >= 0 || value.indexOf('*') >= 0
                || value.indexOf('?') >= 0 || value.indexOf('<') >= 0
                || value.indexOf('>') >= 0 || value.indexOf('|') >= 0
                || value.contains(".."))
            throw new GuacamoleException("FILE_TRANSFER_FILENAME_INVALID");
        for (int index = 0; index < value.length(); index++) {
            if (Character.isISOControl(value.charAt(index)) || value.charAt(index) == 0x7f)
                throw new GuacamoleException("FILE_TRANSFER_FILENAME_INVALID");
        }
        String base = value;
        int dot = base.indexOf('.');
        if (dot >= 0)
            base = base.substring(0, dot);
        base = base.replaceAll("[ .]+$", "");
        String upper = base.toUpperCase(Locale.ROOT);
        if ("CON".equals(upper) || "PRN".equals(upper) || "AUX".equals(upper)
                || "NUL".equals(upper) || upper.matches("COM[1-9]")
                || upper.matches("LPT[1-9]"))
            throw new GuacamoleException("FILE_TRANSFER_FILENAME_INVALID");
        return value;
    }

    private static String sha256(String value) throws GuacamoleException {
        try {
            byte[] digest = MessageDigest.getInstance("SHA-256")
                    .digest(value.getBytes(StandardCharsets.UTF_8));
            StringBuilder result = new StringBuilder(64);
            for (byte item : digest)
                result.append(String.format("%02x", item & 0xff));
            return result.toString();
        }
        catch (NoSuchAlgorithmException exception) {
            throw new GuacamoleException("SHA-256 is unavailable", exception);
        }
    }

    private static String streamId(String value) throws GuacamoleException {
        if (value == null || !value.matches("[0-9]+"))
            throw new GuacamoleException("FILE_TRANSFER_STREAM_ID_INVALID");
        try {
            long number = Long.parseLong(value);
            if (number < 0 || number > Integer.MAX_VALUE)
                throw new NumberFormatException();
        }
        catch (NumberFormatException exception) {
            throw new GuacamoleException("FILE_TRANSFER_STREAM_ID_INVALID", exception);
        }
        return value;
    }

    private static String objectId(String value) throws GuacamoleException {
        if (value == null || value.trim().isEmpty())
            throw new GuacamoleException("FILE_TRANSFER_OBJECT_ID_INVALID");
        for (int index = 0; index < value.length(); index++) {
            if (Character.isISOControl(value.charAt(index)))
                throw new GuacamoleException("FILE_TRANSFER_OBJECT_ID_INVALID");
        }
        return value;
    }

    private static int parseStatus(String value, String name) throws GuacamoleException {
        try {
            return Integer.decode(value);
        }
        catch (Exception exception) {
            throw new GuacamoleException("Invalid " + name, exception);
        }
    }

    private static void requireInstruction(GuacamoleInstruction instruction)
            throws GuacamoleException {
        if (instruction == null)
            throw new GuacamoleException("formal protocol instruction is null");
    }

    private static void requireActiveSocket(LeaseTransferSocket socket)
            throws GuacamoleException {
        if (socket == null || !socket.isActive())
            throw new GuacamoleException("FILE_TRANSFER_SOCKET_NOT_REGISTERED");
    }

    private static void requireArgumentsExact(List<String> args, int count, String opcode)
            throws GuacamoleException {
        if (args == null || args.size() != count)
            throw new GuacamoleException("Invalid " + opcode + " instruction");
    }

    private static TransferKey key(LeaseTransferSocket socket,
            LeaseTransferEventBridge.Direction direction, String stream) {
        return new TransferKey(socket, direction, stream);
    }

    private static final class Admission {
        private final String result;
        private final String bridgeResult;

        private Admission(String result, String bridgeResult) {
            this.result = result;
            this.bridgeResult = bridgeResult;
        }
    }

    static final class TransferState {
        private final TransferKey key;
        private final LeaseTransferSocket socket;
        private final LeaseTransferEventBridge.Direction direction;
        private final String streamId;
        private final String objectId;
        private final LeaseTransferEventBridge.EventContext context;
        private final long transferEpoch;
        private long byteCount;
        private boolean sawBlob;
        private boolean endWriting;
        private boolean clientEnded;
        private boolean serverSuccessAck;
        private boolean terminal;
        private boolean startPending;

        private TransferState(TransferKey key, LeaseTransferSocket socket,
                LeaseTransferEventBridge.Direction direction, String streamId,
                String objectId, LeaseTransferEventBridge.EventContext context,
                long transferEpoch) {
            this.key = key;
            this.socket = socket;
            this.direction = direction;
            this.streamId = streamId;
            this.objectId = objectId;
            this.context = context;
            this.transferEpoch = transferEpoch;
        }

        String getObjectId() {
            return objectId;
        }
    }

    private static final class TransferKey {
        private final LeaseTransferSocket socket;
        private final LeaseTransferEventBridge.Direction direction;
        private final String stream;

        private TransferKey(LeaseTransferSocket socket,
                LeaseTransferEventBridge.Direction direction, String stream) {
            this.socket = socket;
            this.direction = direction;
            this.stream = stream;
        }

        @Override
        public boolean equals(Object value) {
            if (this == value)
                return true;
            if (!(value instanceof TransferKey))
                return false;
            TransferKey other = (TransferKey) value;
            return socket == other.socket && direction == other.direction
                    && stream.equals(other.stream);
        }

        @Override
        public int hashCode() {
            int result = System.identityHashCode(socket);
            result = 31 * result + direction.hashCode();
            return 31 * result + stream.hashCode();
        }
    }

    private static final class MetadataTerminalKey {
        private final LeaseTransferSocket socket;
        private final String stream;

        private MetadataTerminalKey(LeaseTransferSocket socket, String stream) {
            this.socket = socket;
            this.stream = stream;
        }

        @Override
        public boolean equals(Object value) {
            if (this == value)
                return true;
            if (!(value instanceof MetadataTerminalKey))
                return false;
            MetadataTerminalKey other = (MetadataTerminalKey) value;
            return socket == other.socket && stream.equals(other.stream);
        }

        @Override
        public int hashCode() {
            return 31 * System.identityHashCode(socket) + stream.hashCode();
        }
    }

    private static final class MetadataTerminal {
        private final MetadataDataDirection dataDirection;
        private final long closedAtNanos;

        private MetadataTerminal(MetadataDataDirection dataDirection, long closedAtNanos) {
            this.dataDirection = dataDirection;
            this.closedAtNanos = closedAtNanos;
        }
    }

    private static final class TransferTerminalKey {
        private final LeaseTransferSocket socket;
        private final LeaseTransferEventBridge.Direction direction;
        private final String stream;

        private TransferTerminalKey(LeaseTransferSocket socket,
                LeaseTransferEventBridge.Direction direction, String stream) {
            this.socket = socket;
            this.direction = direction;
            this.stream = stream;
        }

        @Override
        public boolean equals(Object value) {
            if (this == value)
                return true;
            if (!(value instanceof TransferTerminalKey))
                return false;
            TransferTerminalKey other = (TransferTerminalKey) value;
            return socket == other.socket && direction == other.direction
                    && stream.equals(other.stream);
        }

        @Override
        public int hashCode() {
            int result = System.identityHashCode(socket);
            result = 31 * result + direction.hashCode();
            return 31 * result + stream.hashCode();
        }
    }

    private static final class TransferTerminal {
        private final TransferTerminalOutcome outcome;
        private final TransferState sourceState;
        private final long closedAtNanos;

        private TransferTerminal(TransferTerminalOutcome outcome, TransferState sourceState,
                long closedAtNanos) {
            this.outcome = outcome;
            this.sourceState = sourceState;
            this.closedAtNanos = closedAtNanos;
        }
    }
}
