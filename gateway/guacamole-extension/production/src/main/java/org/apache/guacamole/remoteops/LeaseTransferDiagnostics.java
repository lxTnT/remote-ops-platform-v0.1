package org.apache.guacamole.remoteops;

import java.security.MessageDigest;
import java.security.NoSuchAlgorithmException;
import java.util.HashSet;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Map;
import java.util.Set;
import java.util.concurrent.ArrayBlockingQueue;
import java.util.concurrent.CountDownLatch;
import java.util.concurrent.atomic.AtomicBoolean;
import java.util.function.LongSupplier;
import org.apache.guacamole.GuacamoleException;
import org.apache.guacamole.protocol.GuacamoleInstruction;
import org.slf4j.Logger;
import org.slf4j.LoggerFactory;

/**
 * Opt-in, bounded diagnostics for the production transfer decorator. The
 * default production sink is disabled; controlled tests or a deliberately
 * enabled JVM may observe only fixed tokens, numbers, and short hashes.
 */
final class LeaseTransferDiagnostics {

    static final int DEFAULT_CAPACITY = 256;
    private static final Logger LOGGER = LoggerFactory.getLogger(LeaseTransferDiagnostics.class);
    private static final Set<String> OPCODES = immutableSet(
            "abort", "ack", "blob", "body", "connect", "disconnect", "end", "error",
            "file", "put", "terminal", "diagnostic");
    private static final Set<String> RESULTS = immutableSet(
            "CAP_REACHED", "CONNECTED", "DISCONNECTED", "DROPPED", "QUEUED", "REJECTED",
            "STARTED", "SUCCESS", "FAILED", "NOT_ATTEMPTED", "CREATE", "CLEAR", "EXPIRE",
            "EVICT", "CAPACITY", "UNKNOWN");
    private static final Set<String> SOURCES = immutableSet(
            "AUDIT", "CLIENT_DISCONNECT", "CLIENT_PROTOCOL_ERROR", "CONNECTION",
            "INTERPRETER", "READER_EOF", "READER_ERROR", "SERVER_DISCONNECT",
            "TUNNEL_CLOSE", "WRITER_ERROR", "CAPACITY", "UNKNOWN");
    /** Data direction is the single correlation key used by ADMISSION,
     * TERMINAL, REJECTION and ABORT events. */
    private static final Set<String> DIRECTIONS = immutableSet(
            "UPLOAD", "DOWNLOAD", "UNKNOWN");
    private static final Set<String> CLASSIFICATIONS = immutableSet("FILE", "METADATA", "UNKNOWN");
    private static final Set<String> TERMINAL_ACTIONS = immutableSet(
            "CREATE", "CLEAR", "EXPIRE", "EVICT", "CAPACITY", "NONE", "UNKNOWN");
    private static final Set<String> REASONS = immutableSet(
            "AUDIT_START_FAILURE_INJECTED", "FILE_TRANSFER_DIRECTION_BUSY",
            "FILE_TRANSFER_DIRECTION_DISABLED", "FILE_TRANSFER_FILENAME_INVALID",
            "FILE_TRANSFER_GLOBAL_DISABLED", "FILE_TRANSFER_ID_UNAVAILABLE",
            "FILE_TRANSFER_LEASE_DISABLED", "FILE_TRANSFER_STATUS_STALE",
            "FILE_TRANSFER_STATUS_UNAVAILABLE", "FILE_TRANSFER_VERSION_FENCE",
            "FILE_TRANSFER_METADATA_PATH_INVALID", "FILE_TRANSFER_OBJECT_ID_INVALID",
            "FILE_TRANSFER_PATH_UNAVAILABLE", "FILE_TRANSFER_STREAM_BUSY",
            "FILE_TRANSFER_STREAM_DIRECTION_INVALID", "FILE_TRANSFER_STREAM_ID_INVALID",
            "FILE_TRANSFER_STREAM_NOT_STARTED", "FILE_TRANSFER_SOCKET_NOT_REGISTERED",
            "FOREIGN_OR_LATE_STREAM_DROPPED",
            "GUAC_ERROR", "INVALID_BLOB_BASE64", "INSTRUCTION_BUFFER_LIMIT_EXCEEDED",
            "INVALID_INSTRUCTION", "CLIENT_DISCONNECT", "SERVER_DISCONNECT",
            "CLIENT_PROTOCOL_ERROR", "READER_EOF", "READER_ERROR", "WRITER_ERROR",
            "METADATA_STARTED", "METADATA_TERMINAL", "PROTOCOL_REJECTED", "SOCKET_CLEAR",
            "STREAM_REUSED", "TERMINAL_CAPACITY", "TERMINAL_REPLACED", "TRANSFER_BLOCKED",
            "TRANSFER_CANCELLED", "TRANSFER_COMPLETE_AUDIT_FAILED", "TRANSFER_COMPLETED",
            "TRANSFER_FAIL_AUDIT_FAILED", "TRANSFER_START_AUDIT_FAILED", "TRANSFER_STARTED",
            "TRANSFER_STATUS_HEALTHY", "TRANSFER_STATUS_STALE",
            "TRANSFER_STATUS_UNAVAILABLE", "TUNNEL_CLOSED", "TUNNEL_DISCONNECTED", "TTL",
            "UNKNOWN");
    private static volatile BoundedSink DEFAULT_ENABLED;
    private static final Sink DISABLED = new Sink() {
        @Override
        public void rejected(Event event) {
            // Diagnostics are disabled by default.
        }
    };

    private LeaseTransferDiagnostics() {
    }

    interface Sink extends AutoCloseable {
        /** Existing rejection hook retained for compatibility. */
        void rejected(Event event);

        /** Structured lifecycle hook; old sinks may ignore it. */
        default void event(Event event) {
        }

        default void auditStartFailure(String generationDigest) {
        }

        @Override
        default void close() {
            // Most sinks are stateless or process-scoped.  Bounded test sinks
            // override this to stop their dispatcher thread.
        }
    }

    static Sink defaultSink() {
        return defaultSink("JVM");
    }

    /** Return the process-shared bounded sink scoped to one lease. */
    static Sink defaultSink(String leaseId) {
        if (!Boolean.getBoolean("remoteops.transfer.diagnostics"))
            return DISABLED;
        BoundedSink enabled = DEFAULT_ENABLED;
        if (enabled == null) {
            synchronized (LeaseTransferDiagnostics.class) {
                enabled = DEFAULT_ENABLED;
                if (enabled == null) {
                    enabled = new BoundedSink(loggingSink(), DEFAULT_CAPACITY,
                            System::currentTimeMillis);
                    DEFAULT_ENABLED = enabled;
                }
            }
        }
        return enabled.scoped(generationDigest(leaseId));
    }

    static Sink disabled() {
        return DISABLED;
    }

    static Sink controlled(Sink delegate, int capacity, LongSupplier clockMillis) {
        if (delegate == null || clockMillis == null || capacity < 1)
            throw new IllegalArgumentException("controlled diagnostics arguments are required");
        return new BoundedSink(delegate, capacity, clockMillis).scoped("TEST");
    }

    static Sink controlled(Sink delegate, int capacity, LongSupplier clockMillis,
            String scope) {
        if (delegate == null || clockMillis == null || capacity < 1)
            throw new IllegalArgumentException("controlled diagnostics arguments are required");
        return new BoundedSink(delegate, capacity, clockMillis).scoped(scope);
    }

    static Sink loggingSink() {
        return new Sink() {
            @Override
            public void rejected(Event event) {
                LOGGER.warn("LEASE_TRANSFER_TRANSFER_REJECT {}", event);
            }

            @Override
            public void event(Event event) {
                LOGGER.info("LEASE_TRANSFER_DIAGNOSTIC {}", event);
            }

            @Override
            public void auditStartFailure(String generationDigest) {
                LOGGER.warn("LEASE_TRANSFER_TRANSFER_REJECT error_code=AUDIT_START_FAILURE_INJECTED"
                        + " generation={}", generationDigest);
            }
        };
    }

    static Event rejected(String direction, GuacamoleInstruction instruction,
            LeaseTransferSocket socket, GuacamoleException failure,
            boolean active, boolean recentTerminal) {
        return rejected(direction, instruction, socket, failure, active, recentTerminal,
                "UNKNOWN", "UNKNOWN", false);
    }

    static Event rejected(String direction, GuacamoleInstruction instruction,
            LeaseTransferSocket socket, GuacamoleException failure,
            boolean active, boolean recentTerminal, String admissionResult,
            String bridgeResult, boolean browserAbortQueued) {
        return rejected(direction, instruction, socket, failure, active, recentTerminal,
                "UNKNOWN", "UNKNOWN", "UNKNOWN", admissionResult, bridgeResult,
                browserAbortQueued);
    }

    static Event rejected(String direction, GuacamoleInstruction instruction,
            LeaseTransferSocket socket, GuacamoleException failure,
            boolean active, boolean recentTerminal, String connectionGeneration,
            String protocolGeneration, String interpreterGeneration,
            String admissionResult, String bridgeResult, boolean browserAbortQueued) {
        String error = stableErrorCode(failure);
        return rejected(direction, safeOpcode(instruction), safeStream(instruction), socket,
                error, error, "UNKNOWN", active, recentTerminal, false,
                browserAbortQueued, connectionGeneration, protocolGeneration,
                interpreterGeneration, admissionResult, bridgeResult);
    }

    /** Build a rejection from already separated safe protocol fields. */
    static Event rejected(String direction, String opcode, String stream,
            LeaseTransferSocket socket, String errorCode, String reason,
            String classification, boolean active, boolean recentTerminal,
            boolean terminalHit, boolean browserAbortQueued,
            String connectionGeneration, String protocolGeneration,
            String interpreterGeneration, String admissionResult,
            String bridgeResult) {
        return new Event("REJECTION", "REJECTED", "INTERPRETER", "UNKNOWN",
                safeDirection(direction), safeOpcode(opcode), safeNumeric(stream),
                socketDigest(socket), safeGeneration(connectionGeneration),
                safeGeneration(protocolGeneration), safeGeneration(interpreterGeneration),
                safeReason(errorCode), safeReason(reason), safeClassification(classification),
                0L, active, recentTerminal, safeResult(admissionResult),
                safeResult(bridgeResult), terminalHit, browserAbortQueued);
    }

    static void connected(Sink sink, LeaseTransferSocket socket,
            String connectionGeneration, String protocolGeneration,
            String interpreterGeneration) {
        emitEvent(sink, new Event("CONNECT", "CONNECTED", "CONNECTION", "UNKNOWN",
                "UNKNOWN", "connect", "UNKNOWN", socketDigest(socket),
                safeGeneration(connectionGeneration), safeGeneration(protocolGeneration),
                safeGeneration(interpreterGeneration),
                "CONNECTED", "CONNECTED", "UNKNOWN", relativeMillis(sink), false, false,
                "UNKNOWN", "UNKNOWN", false, false));
    }

    static void disconnected(Sink sink, LeaseTransferSocket socket, String source,
            String connectionGeneration, String protocolGeneration,
            String interpreterGeneration) {
        emitEvent(sink, new Event("DISCONNECT", "DISCONNECTED", safeSource(source), "UNKNOWN",
                "UNKNOWN", "disconnect", "UNKNOWN", socketDigest(socket),
                safeGeneration(connectionGeneration), safeGeneration(protocolGeneration),
                safeGeneration(interpreterGeneration),
                "DISCONNECTED", "DISCONNECTED", "UNKNOWN", relativeMillis(sink), false, false,
                "UNKNOWN", "UNKNOWN", false, false));
    }

    static void admission(Sink sink, LeaseTransferSocket socket, String direction,
            String opcode, String stream, String classification, String result,
            String reason, String bridgeResult, String connectionGeneration,
            String protocolGeneration, String interpreterGeneration) {
        emitEvent(sink, new Event("ADMISSION", safeResult(result), "INTERPRETER", "UNKNOWN",
                safeDirection(direction), safeOpcode(opcode), safeNumeric(stream),
                socketDigest(socket), safeGeneration(connectionGeneration),
                safeGeneration(protocolGeneration), safeGeneration(interpreterGeneration),
                safeReason(reason), safeReason(reason), safeClassification(classification),
                relativeMillis(sink), false, false, "UNKNOWN", safeResult(bridgeResult), false,
                false));
    }

    static void terminal(Sink sink, LeaseTransferSocket socket, String direction,
            String stream, String classification, String action, String reason,
            String connectionGeneration, String protocolGeneration,
            String interpreterGeneration) {
        emitEvent(sink, new Event("TERMINAL", safeResult(action), "INTERPRETER",
                safeAction(action), safeDirection(direction), "terminal",
                safeNumeric(stream), socketDigest(socket), safeGeneration(connectionGeneration),
                safeGeneration(protocolGeneration), safeGeneration(interpreterGeneration),
                "NONE", safeReason(reason),
                safeClassification(classification), relativeMillis(sink), false, true,
                "UNKNOWN", "NOT_ATTEMPTED", false, false));
    }

    static void browserAbort(Sink sink, LeaseTransferSocket socket, String direction,
            String stream, String reason, String connectionGeneration,
            String protocolGeneration, String interpreterGeneration) {
        emitEvent(sink, new Event("ABORT", "QUEUED", "INTERPRETER", "UNKNOWN",
                safeDirection(direction), "abort", safeNumeric(stream),
                socketDigest(socket), safeGeneration(connectionGeneration),
                safeGeneration(protocolGeneration), safeGeneration(interpreterGeneration),
                "NONE", safeReason(reason),
                "FILE", relativeMillis(sink), false, false, "UNKNOWN", "NOT_ATTEMPTED",
                false, true));
    }

    /** Record one bounded status-poll outcome without request or endpoint data. */
    static void statusPoll(Sink sink, String monitorGeneration, String leaseDigest,
            String result, String reason) {
        emitEvent(sink, new Event("STATUS_POLL", safeResult(result), "CONNECTION", "NONE",
                "UNKNOWN", "diagnostic", "UNKNOWN", "UNKNOWN",
                safeGeneration(monitorGeneration), safeGeneration(leaseDigest), "UNKNOWN",
                safeReason(reason), safeReason(reason), "UNKNOWN", relativeMillis(sink),
                false, false, "UNKNOWN", "NOT_ATTEMPTED", false, false));
    }

    static void emit(Sink sink, String direction, GuacamoleInstruction instruction,
            LeaseTransferSocket socket, GuacamoleException failure,
            boolean active, boolean recentTerminal) {
        if (sink == null)
            return;
        Event event = rejected(direction, instruction, socket, failure, active, recentTerminal,
                "UNKNOWN", "UNKNOWN", false);
        try {
            sink.rejected(event);
        }
        catch (RuntimeException ignored) {
            // Diagnostics must never replace the original protocol rejection.
        }
    }

    static void emit(Sink sink, String direction, GuacamoleInstruction instruction,
            LeaseTransferSocket socket, GuacamoleException failure,
            boolean active, boolean recentTerminal, String admissionResult,
            String bridgeResult, boolean browserAbortQueued) {
        emit(sink, direction, instruction, socket, failure, active, recentTerminal,
                "UNKNOWN", "UNKNOWN", "UNKNOWN", admissionResult, bridgeResult,
                browserAbortQueued);
    }

    static void emit(Sink sink, String direction, GuacamoleInstruction instruction,
            LeaseTransferSocket socket, GuacamoleException failure,
            boolean active, boolean recentTerminal, String connectionGeneration,
            String protocolGeneration, String interpreterGeneration,
            String admissionResult, String bridgeResult, boolean browserAbortQueued) {
        if (sink == null)
            return;
        Event event = rejected(direction, instruction, socket, failure, active, recentTerminal,
                connectionGeneration, protocolGeneration, interpreterGeneration,
                admissionResult, bridgeResult, browserAbortQueued);
        try {
            sink.rejected(event);
        }
        catch (RuntimeException ignored) {
            // Diagnostics must never replace the original protocol rejection.
        }
    }

    static void emitRejection(Sink sink, String direction, String opcode, String stream,
            LeaseTransferSocket socket, String errorCode, String reason,
            String classification, boolean active, boolean recentTerminal,
            boolean terminalHit, boolean browserAbortQueued,
            String connectionGeneration, String protocolGeneration,
            String interpreterGeneration, String admissionResult,
            String bridgeResult) {
        if (sink == null)
            return;
        Event event = rejected(direction, opcode, stream, socket, errorCode, reason,
                classification, active, recentTerminal, terminalHit, browserAbortQueued,
                connectionGeneration, protocolGeneration, interpreterGeneration,
                admissionResult, bridgeResult);
        try {
            sink.rejected(event);
        }
        catch (RuntimeException ignored) {
            // Diagnostics must never replace the original protocol refusal.
        }
    }

    static void emitAuditStartFailure(Sink sink, String generationDigest) {
        if (sink == null || generationDigest == null
                || !generationDigest.matches("[0-9a-f]{16}"))
            return;
        Event event = new Event("AUDIT", "REJECTED", "AUDIT", "NONE",
                "UNKNOWN", "diagnostic", "UNKNOWN", "UNKNOWN", generationDigest,
                "UNKNOWN", "UNKNOWN", "AUDIT_START_FAILURE_INJECTED",
                "AUDIT_START_FAILURE_INJECTED", "FILE", relativeMillis(sink),
                false, false, "REJECTED", "FAILED", false, false);
        try {
            // Route through the rejection hook so a bounded/scoped sink applies
            // the same JVM/lease/socket quota as every other diagnostic event.
            sink.rejected(event);
        }
        catch (RuntimeException ignored) {
            // Diagnostics must never replace the original protocol refusal.
        }
    }

    private static void emitEvent(Sink sink, Event event) {
        if (sink == null)
            return;
        try {
            sink.event(event);
        }
        catch (RuntimeException ignored) {
            // Diagnostics are strictly best effort.
        }
    }

    static final class Event {
        private final String eventType;
        private final String result;
        private final String source;
        private final String terminalAction;
        private final String direction;
        private final String opcode;
        private final String stream;
        private final String socketDigest;
        private final String connectionGeneration;
        private final String protocolGeneration;
        private final String interpreterGeneration;
        private final String errorCode;
        private final String reason;
        private final String classification;
        private final long relativeMillis;
        private final boolean active;
        private final boolean recentTerminal;
        private final String admissionResult;
        private final String bridgeResult;
        private final boolean terminalHit;
        private final boolean browserAbortQueued;

        private Event(String eventType, String result, String source, String terminalAction,
                String direction, String opcode, String stream, String socketDigest,
                String connectionGeneration, String protocolGeneration,
                String interpreterGeneration, String errorCode,
                String reason, String classification, long relativeMillis, boolean active,
                boolean recentTerminal, String admissionResult, String bridgeResult,
                boolean terminalHit, boolean browserAbortQueued) {
            this.eventType = eventType;
            this.result = result;
            this.source = source;
            this.terminalAction = terminalAction;
            this.direction = direction;
            this.opcode = opcode;
            this.stream = stream;
            this.socketDigest = socketDigest;
            this.connectionGeneration = connectionGeneration;
            this.protocolGeneration = protocolGeneration;
            this.interpreterGeneration = interpreterGeneration;
            this.errorCode = errorCode;
            this.reason = reason;
            this.classification = classification;
            this.relativeMillis = Math.max(0L, relativeMillis);
            this.active = active;
            this.recentTerminal = recentTerminal;
            this.admissionResult = admissionResult;
            this.bridgeResult = bridgeResult;
            this.terminalHit = terminalHit;
            this.browserAbortQueued = browserAbortQueued;
        }

        String getEventType() { return eventType; }
        String getResult() { return result; }
        String getSource() { return source; }
        String getTerminalAction() { return terminalAction; }
        String getDirection() { return direction; }
        String getOpcode() { return opcode; }
        String getStream() { return stream; }
        String getSocketDigest() { return socketDigest; }
        String getSocketGeneration() { return socketDigest; }
        String getConnectionGeneration() { return connectionGeneration; }
        String getProtocolGeneration() { return protocolGeneration; }
        String getInterpreterGeneration() { return interpreterGeneration; }
        String getErrorCode() { return errorCode; }
        String getReason() { return reason; }
        String getClassification() { return classification; }
        long getRelativeMillis() { return relativeMillis; }
        boolean isActive() { return active; }
        boolean isRecentTerminal() { return recentTerminal; }
        String getAdmissionResult() { return admissionResult; }
        String getBridgeResult() { return bridgeResult; }
        boolean isAdmissionObserved() { return !"UNKNOWN".equals(admissionResult); }
        boolean isTerminalHit() { return terminalHit; }
        boolean isBrowserAbortQueued() { return browserAbortQueued; }

        @Override
        public String toString() {
            return "event=" + eventType + " result=" + result + " source=" + source
                    + " action=" + terminalAction + " direction=" + direction
                    + " opcode=" + opcode + " stream=" + stream + " socket=" + socketDigest
                    + " connection=" + connectionGeneration
                    + " protocol=" + protocolGeneration + " interpreter=" + interpreterGeneration
                    + " classification=" + classification + " reason=" + reason
                    + " error_code=" + errorCode + " relative_ms=" + relativeMillis
                    + " active=" + active + " recent_terminal=" + recentTerminal
                    + " admission_result=" + admissionResult + " bridge_result=" + bridgeResult
                    + " admission_observed=" + isAdmissionObserved()
                    + " terminal_hit=" + terminalHit
                    + " browser_abort_queued=" + browserAbortQueued;
        }
    }

    /**
     * Process-shared quota and asynchronous dispatcher.  The caller only
     * performs an offer into the bounded queue; an appender or custom sink can
     * therefore never hold the protocol gate or transfer admission lock.
     */
    private static final class BoundedSink {
        private final Sink delegate;
        private final int capacity;
        private final int perSocketCapacity;
        private final LongSupplier clockMillis;
        private final long originMillis;
        private final ArrayBlockingQueue<QueuedEvent> queue;
        private final LinkedHashMap<String, Integer> perLease =
                new LinkedHashMap<String, Integer>(16, 0.75f, true);
        private final LinkedHashMap<String, Integer> perSocket =
                new LinkedHashMap<String, Integer>(16, 0.75f, true);
        private final AtomicBoolean running = new AtomicBoolean(true);
        private final Thread worker;
        private int total;
        private boolean capEmitted;

        private BoundedSink(Sink delegate, int capacity, LongSupplier clockMillis) {
            this.delegate = delegate;
            this.capacity = capacity;
            this.perSocketCapacity = Math.max(1, capacity / 4);
            this.clockMillis = clockMillis;
            this.originMillis = clockMillis.getAsLong();
            // Reserve one queue slot for the single CAP_REACHED marker.  The
            // accepted event budget is still exactly {@code capacity}; a full
            // delegate queue cannot erase the marker that explains drops.
            // Reserve two slots: one for CAP_REACHED and one for the explicit
            // test flush barrier used by awaitIdle().
            this.queue = new ArrayBlockingQueue<QueuedEvent>(Math.max(16, capacity + 2));
            worker = new Thread(this::drain, "remoteops-transfer-diagnostics");
            worker.setDaemon(true);
            worker.start();
        }

        private Sink scoped(String scope) {
            return new ScopedSink(this, safeScope(scope));
        }

        private void record(String scope, Event event, boolean rejection) {
            if (event == null || !running.get())
                return;
            Event capEvent = null;
            boolean accepted = false;
            synchronized (this) {
                String leaseKey = safeScope(scope);
                String socketKey = leaseKey + ":" + event.getSocketDigest();
                int leaseCount = perLease.containsKey(leaseKey) ? perLease.get(leaseKey) : 0;
                int socketCount = perSocket.containsKey(socketKey) ? perSocket.get(socketKey) : 0;
                String capKey = total >= capacity ? "JVM" : leaseCount >= capacity
                        ? leaseKey : socketCount >= perSocketCapacity ? socketKey : null;
                if (capKey != null) {
                    if (!capEmitted) {
                        capEmitted = true;
                        capEvent = new Event("CAP_REACHED", "CAP_REACHED", "CAPACITY",
                                "CAPACITY", "UNKNOWN", "diagnostic", "UNKNOWN",
                                event.getSocketDigest(), event.getConnectionGeneration(),
                                event.getProtocolGeneration(), event.getInterpreterGeneration(),
                                "CAP_REACHED", "CAP_REACHED", "UNKNOWN", relativeMillis(),
                                false, false, "UNKNOWN", "UNKNOWN", false, false);
                    }
                }
                else {
                    boundPut(perLease, leaseKey, leaseCount + 1);
                    boundPut(perSocket, socketKey, socketCount + 1);
                    total++;
                    accepted = true;
                }
            }
            if (capEvent != null)
                enqueue(new QueuedEvent(capEvent, false));
            else if (accepted)
                enqueue(new QueuedEvent(event, rejection));
        }

        private boolean enqueue(QueuedEvent event) {
            // offer() is deliberate: a saturated diagnostics queue is itself
            // a dropped observation, never a reason to stall or fail the tunnel.
            return queue.offer(event);
        }

        private void drain() {
            while (running.get() || !queue.isEmpty()) {
                QueuedEvent item = null;
                try {
                    item = queue.take();
                }
                catch (InterruptedException ignored) {
                    if (!running.get()) {
                        QueuedEvent discarded;
                        while ((discarded = queue.poll()) != null) {
                            if (discarded.barrier != null)
                                discarded.barrier.countDown();
                        }
                        break;
                    }
                    continue;
                }
                try {
                    if (item.barrier != null)
                        item.barrier.countDown();
                    else if (item.rejection)
                        delegate.rejected(item.event);
                    else
                        delegate.event(item.event);
                }
                catch (RuntimeException ignored) {
                    // Diagnostic sinks are untrusted and best effort.
                }
            }
        }

        private long relativeMillis() {
            return Math.max(0L, clockMillis.getAsLong() - originMillis);
        }

        private <T> void boundPut(LinkedHashMap<String, T> map, String key, T value) {
            if (!map.containsKey(key) && map.size() >= capacity)
                map.remove(map.keySet().iterator().next());
            map.put(key, value);
        }

        private void awaitIdle(long timeoutMillis) {
            if (!running.get())
                return;
            CountDownLatch barrier = new CountDownLatch(1);
            if (!enqueue(new QueuedEvent(barrier)))
                return;
            try {
                barrier.await(Math.max(1L, timeoutMillis),
                        java.util.concurrent.TimeUnit.MILLISECONDS);
            }
            catch (InterruptedException ignored) {
                Thread.currentThread().interrupt();
            }
        }

        private void close() {
            if (running.compareAndSet(true, false)) {
                worker.interrupt();
            }
        }
    }

    private static final class ScopedSink implements Sink {
        private final BoundedSink owner;
        private final String scope;

        private ScopedSink(BoundedSink owner, String scope) {
            this.owner = owner;
            this.scope = scope;
        }

        @Override
        public void rejected(Event event) {
            owner.record(scope, event, true);
        }

        @Override
        public void event(Event event) {
            owner.record(scope, event, false);
        }

        @Override
        public void auditStartFailure(String digest) {
            if (digest == null || !digest.matches("[0-9a-f]{16}"))
                return;
            owner.record(scope, new Event("AUDIT", "REJECTED", "AUDIT", "NONE",
                    "UNKNOWN", "diagnostic", "UNKNOWN", "UNKNOWN", digest,
                    "UNKNOWN", "UNKNOWN", "AUDIT_START_FAILURE_INJECTED",
                    "AUDIT_START_FAILURE_INJECTED", "FILE", owner.relativeMillis(),
                    false, false, "REJECTED", "FAILED", false, false), true);
        }

        private long relativeMillis() {
            return owner.relativeMillis();
        }

        private void awaitIdle(long timeoutMillis) {
            owner.awaitIdle(timeoutMillis);
        }

        @Override
        public void close() {
            owner.close();
        }
    }

    private static final class QueuedEvent {
        private final Event event;
        private final boolean rejection;
        private final CountDownLatch barrier;

        private QueuedEvent(Event event, boolean rejection) {
            this.event = event;
            this.rejection = rejection;
            this.barrier = null;
        }

        private QueuedEvent(CountDownLatch barrier) {
            this.event = null;
            this.rejection = false;
            this.barrier = barrier;
        }
    }

    private static long relativeMillis(Sink sink) {
        return sink instanceof ScopedSink ? ((ScopedSink) sink).relativeMillis() : 0L;
    }

    static void awaitIdle(Sink sink) {
        if (sink instanceof ScopedSink)
            ((ScopedSink) sink).awaitIdle(1000L);
    }

    static void close(Sink sink) {
        if (sink == null)
            return;
        try {
            sink.close();
        }
        catch (RuntimeException ignored) {
            // Diagnostics teardown is best effort and must not affect tests or
            // the protocol owner.
        }
    }

    private static String safeOpcode(GuacamoleInstruction instruction) {
        return instruction == null ? "UNKNOWN" : safeOpcode(instruction.getOpcode());
    }

    private static String safeOpcode(String opcode) {
        return opcode != null && OPCODES.contains(opcode)
                ? opcode : "UNKNOWN";
    }

    static String safeStream(GuacamoleInstruction instruction) {
        if (instruction == null || instruction.getArgs() == null)
            return "UNKNOWN";
        List<String> args = instruction.getArgs();
        int index = "body".equals(instruction.getOpcode()) || "put".equals(instruction.getOpcode())
                ? 1 : 0;
        return index < args.size() ? safeNumeric(args.get(index)) : "UNKNOWN";
    }

    private static String safeNumeric(String value) {
        return value != null && value.matches("[0-9]{1,10}") ? value : "UNKNOWN";
    }

    private static String stableErrorCode(GuacamoleException failure) {
        String message = failure == null ? null : failure.getMessage();
        if (message != null && REASONS.contains(message))
            return message;
        if (message != null && message.matches("GUAC_(?:ERROR|ACK)_[0-9]{1,10}"))
            return message;
        if (message != null && message.startsWith("Invalid "))
            return "INVALID_INSTRUCTION";
        return "PROTOCOL_REJECTED";
    }

    private static String safeDirection(String value) {
        if ("CLIENT".equals(value))
            return "UPLOAD";
        if ("SERVER".equals(value))
            return "DOWNLOAD";
        return value != null && DIRECTIONS.contains(value) ? value : "UNKNOWN";
    }

    private static String safeResult(String value) {
        return value != null && RESULTS.contains(value) ? value : "UNKNOWN";
    }

    private static String safeReason(String value) {
        if (value == null)
            return "UNKNOWN";
        if (REASONS.contains(value) || value.matches("GUAC_(?:ERROR|ACK)_[0-9]{1,10}"))
            return value;
        return "UNKNOWN";
    }

    private static String safeSource(String value) {
        return value != null && SOURCES.contains(value) ? value : "UNKNOWN";
    }

    private static String safeClassification(String value) {
        return value != null && CLASSIFICATIONS.contains(value) ? value : "UNKNOWN";
    }

    private static String safeAction(String value) {
        return value != null && TERMINAL_ACTIONS.contains(value) ? value : "UNKNOWN";
    }

    private static String safeGeneration(String value) {
        return value != null && value.matches("[0-9a-f]{16}") ? value : "UNKNOWN";
    }

    private static String safeScope(String value) {
        return value != null && value.matches("[0-9a-f]{16}")
                ? value : generationDigest(value);
    }

    private static Set<String> immutableSet(String... values) {
        return java.util.Collections.unmodifiableSet(
                new HashSet<String>(java.util.Arrays.asList(values)));
    }

    static String generationDigest(Object value) {
        if (value == null)
            return "UNKNOWN";
        return digest(value.getClass().getName() + ":"
                + Integer.toHexString(System.identityHashCode(value)));
    }

    static String generationDigest(String value) {
        return value == null ? "UNKNOWN" : digest("value:" + value);
    }

    static String socketDigest(LeaseTransferSocket socket) {
        return generationDigest(socket);
    }

    private static String digest(String value) {
        try {
            byte[] bytes = MessageDigest.getInstance("SHA-256")
                    .digest(value.getBytes(java.nio.charset.StandardCharsets.UTF_8));
            StringBuilder result = new StringBuilder(16);
            for (int index = 0; index < 8; index++)
                result.append(String.format("%02x", bytes[index] & 0xff));
            return result.toString();
        }
        catch (NoSuchAlgorithmException exception) {
            return "UNAVAILABLE";
        }
    }
}
