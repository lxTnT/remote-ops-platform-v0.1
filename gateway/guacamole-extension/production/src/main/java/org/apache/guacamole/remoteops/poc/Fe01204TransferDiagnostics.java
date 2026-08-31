/* FE012-04 POC ONLY. */
package org.apache.guacamole.remoteops.poc;

import java.security.MessageDigest;
import java.security.NoSuchAlgorithmException;
import java.util.List;
import org.apache.guacamole.GuacamoleException;
import org.apache.guacamole.protocol.GuacamoleInstruction;
import org.slf4j.Logger;
import org.slf4j.LoggerFactory;

/**
 * Bounded diagnostics for protocol rejections and late-stream drops. The
 * event deliberately has a
 * small, fixed field set so an exception path cannot accidentally log an
 * instruction argument, payload, path, or raw socket identity.
 */
final class Fe01204TransferDiagnostics {

    private static final Logger LOGGER = LoggerFactory.getLogger(Fe01204TransferDiagnostics.class);

    private Fe01204TransferDiagnostics() {
    }

    interface Sink {
        void rejected(Event event);

        default void auditStartFailure(String generationDigest) {
            // Optional POC-only diagnostic hook.
        }
    }

    static Sink loggingSink() {
        return new Sink() {
            @Override
            public void rejected(Event event) {
                LOGGER.warn("FE01204_TRANSFER_REJECT {}", event);
            }

            @Override
            public void auditStartFailure(String generationDigest) {
                LOGGER.warn("FE01204_TRANSFER_REJECT error_code=AUDIT_START_FAILURE_INJECTED"
                        + " generation={}", generationDigest);
            }
        };
    }

    static Event rejected(String direction, GuacamoleInstruction instruction,
            Fe01204TransferSocket socket, GuacamoleException failure,
            boolean active, boolean recentTerminal) {
        return new Event(
                safeToken(direction, "UNKNOWN"),
                safeOpcode(instruction),
                safeStream(instruction),
                socketDigest(socket),
                stableErrorCode(failure),
                active,
                recentTerminal);
    }

    static final class Event {
        private final String direction;
        private final String opcode;
        private final String stream;
        private final String socketDigest;
        private final String errorCode;
        private final boolean active;
        private final boolean recentTerminal;

        private Event(String direction, String opcode, String stream, String socketDigest,
                String errorCode, boolean active, boolean recentTerminal) {
            this.direction = direction;
            this.opcode = opcode;
            this.stream = stream;
            this.socketDigest = socketDigest;
            this.errorCode = errorCode;
            this.active = active;
            this.recentTerminal = recentTerminal;
        }

        String getDirection() {
            return direction;
        }

        String getOpcode() {
            return opcode;
        }

        String getStream() {
            return stream;
        }

        String getSocketDigest() {
            return socketDigest;
        }

        String getErrorCode() {
            return errorCode;
        }

        boolean isActive() {
            return active;
        }

        boolean isRecentTerminal() {
            return recentTerminal;
        }

        @Override
        public String toString() {
            return "direction=" + direction
                    + " opcode=" + opcode
                    + " stream=" + stream
                    + " socket=" + socketDigest
                    + " active=" + active
                    + " recent_terminal=" + recentTerminal
                    + " error_code=" + errorCode;
        }
    }

    static void emit(Sink sink, String direction, GuacamoleInstruction instruction,
            Fe01204TransferSocket socket, GuacamoleException failure,
            boolean active, boolean recentTerminal) {
        if (sink == null)
            return;
        try {
            sink.rejected(rejected(direction, instruction, socket, failure,
                    active, recentTerminal));
        }
        catch (RuntimeException ignored) {
            // Diagnostics must never replace the original protocol rejection.
        }
    }

    static void emitAuditStartFailure(Sink sink, String generationDigest) {
        if (sink == null || generationDigest == null
                || !generationDigest.matches("[0-9a-f]{16}"))
            return;
        try {
            sink.auditStartFailure(generationDigest);
        }
        catch (RuntimeException ignored) {
            // Diagnostics must never replace the protocol refusal.
        }
    }

    private static String safeOpcode(GuacamoleInstruction instruction) {
        if (instruction == null || instruction.getOpcode() == null)
            return "UNKNOWN";
        String opcode = instruction.getOpcode();
        return opcode.matches("[a-z][a-z0-9-]{0,31}") ? opcode : "UNKNOWN";
    }

    static String safeStream(GuacamoleInstruction instruction) {
        if (instruction == null)
            return "UNKNOWN";
        List<String> args = instruction.getArgs();
        if (args == null)
            return "UNKNOWN";
        String opcode = instruction.getOpcode();
        int[] candidates;
        if ("body".equals(opcode))
            candidates = new int[] { 1 };
        else if ("put".equals(opcode))
            candidates = new int[] { 1 };
        else
            candidates = new int[] { 0 };
        for (int index : candidates) {
            if (index < args.size() && args.get(index) != null
                    && args.get(index).matches("[0-9]{1,10}"))
                return args.get(index);
        }
        return "UNKNOWN";
    }

    private static String stableErrorCode(GuacamoleException failure) {
        String message = failure == null ? null : failure.getMessage();
        if ("FOREIGN_OR_LATE_STREAM_DROPPED".equals(message))
            return message;
        if ("INSTRUCTION_BUFFER_LIMIT_EXCEEDED".equals(message))
            return message;
        if (message != null && message.matches(
                "(?:FILE_TRANSFER|TRANSFER|GUAC_ERROR|GUAC_ACK)_[A-Z0-9_.:-]{1,80}"))
            return message;
        if (message != null && message.startsWith("Invalid "))
            return "INVALID_INSTRUCTION";
        return "PROTOCOL_REJECTED";
    }

    private static String safeToken(String value, String fallback) {
        return value != null && value.matches("[A-Z]{1,16}") ? value : fallback;
    }

    private static String socketDigest(Fe01204TransferSocket socket) {
        if (socket == null)
            return "UNKNOWN";
        String source = socket.getClass().getName() + ":"
                + Integer.toHexString(System.identityHashCode(socket));
        try {
            byte[] digest = MessageDigest.getInstance("SHA-256")
                    .digest(source.getBytes(java.nio.charset.StandardCharsets.UTF_8));
            StringBuilder result = new StringBuilder(16);
            for (int index = 0; index < 8; index++)
                result.append(String.format("%02x", digest[index] & 0xff));
            return result.toString();
        }
        catch (NoSuchAlgorithmException exception) {
            return "UNAVAILABLE";
        }
    }
}
