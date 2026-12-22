package org.apache.guacamole.remoteops;

import java.util.Queue;
import java.util.concurrent.ConcurrentLinkedQueue;
import java.util.concurrent.atomic.AtomicBoolean;
import org.apache.guacamole.GuacamoleException;
import org.apache.guacamole.io.GuacamoleReader;
import org.apache.guacamole.io.GuacamoleWriter;
import org.apache.guacamole.net.DelegatingGuacamoleSocket;
import org.apache.guacamole.net.GuacamoleSocket;
import org.apache.guacamole.protocol.GuacamoleInstruction;
import org.apache.guacamole.protocol.GuacamoleParser;

/** Live Guacamole socket decorator used by the formal lease connection. */
final class LeaseTransferSocket extends DelegatingGuacamoleSocket
        implements LeaseTransferRegistry.Target {

    /**
     * Bound an incomplete frame before parsing it.  Guacamole file chunks are
     * normally small, while an attacker-controlled length prefix must not make
     * a tunnel retain an unbounded StringBuilder.
     */
    static final int MAX_INSTRUCTION_BUFFER_CHARS = 4 * 1024 * 1024;

    private final LeaseTransferProtocol owner;
    private final Queue<QueuedAbort> queuedServerAborts =
            new ConcurrentLinkedQueue<QueuedAbort>();
    private final AtomicBoolean closed = new AtomicBoolean(false);
    private final AtomicBoolean active = new AtomicBoolean(true);
    private final AtomicBoolean disconnectRecorded = new AtomicBoolean(false);
    private final CollaborationFileFilter collaborationFilter;
    private volatile GuacamoleReader reader;
    private volatile GuacamoleWriter writer;

    LeaseTransferSocket(GuacamoleSocket delegate, LeaseTransferProtocol owner) {
        this(delegate, owner, null);
    }

    LeaseTransferSocket(GuacamoleSocket delegate, LeaseTransferProtocol owner,
            CollaborationFileFilter collaborationFilter) {
        super(delegate);
        this.owner = owner;
        this.collaborationFilter = collaborationFilter;
    }

    @Override
    public synchronized GuacamoleReader getReader() {
        if (reader == null)
            reader = new Reader(getDelegateSocket().getReader(), this);
        return reader;
    }

    @Override
    public synchronized GuacamoleWriter getWriter() {
        if (writer == null)
            writer = new Writer(getDelegateSocket().getWriter(), this);
        return writer;
    }

    @Override
    public void cancelActive(String reason) {
        owner.cancelSocket(this, reason);
    }

    @Override
    public void cancelActive(String reason, long maxTransferEpoch) {
        owner.cancelSocket(this, reason, maxTransferEpoch);
    }

    @Override
    public String transferLeaseId() {
        return owner.leaseId();
    }

    void sendAbort(LeaseTransferEventBridge.Direction direction, String streamId,
            String reason) {
        String safeReason = reason == null ? "TRANSFER_CANCELLED" : reason;
        for (int index = 0; index < safeReason.length(); index++) {
            if (Character.isISOControl(safeReason.charAt(index))) {
                safeReason = "TRANSFER_CANCELLED";
                break;
            }
        }
        if (!safeReason.matches("[A-Za-z0-9_.:-]{1,96}"))
            safeReason = "TRANSFER_CANCELLED";
        GuacamoleInstruction guacdAbort;
        GuacamoleInstruction browserAbort;
        if (direction == LeaseTransferEventBridge.Direction.UPLOAD) {
            // Upload data flows browser -> guacd.  End only this guacd stream,
            // then make the browser observe a per-stream failed acknowledgement.
            guacdAbort = new GuacamoleInstruction("end", streamId);
            browserAbort = new GuacamoleInstruction("ack", streamId, safeReason, "1");
        }
        else {
            // Download data flows guacd -> browser.  Inject a failed ack for
            // this stream into guacd and end only this browser stream.  Never
            // synthesize a global error or close the RDP socket.
            guacdAbort = new GuacamoleInstruction("ack", streamId, safeReason, "1");
            browserAbort = new GuacamoleInstruction("end", streamId);
        }
        try {
            getDelegateSocket().getWriter().writeInstruction(guacdAbort);
        }
        catch (Exception ignored) {
            // The audit cancellation remains authoritative even if guacd has
            // already gone away; never close or poison the RDP socket here.
        }
        queuedServerAborts.offer(new QueuedAbort(direction, streamId, browserAbort));
        owner.diagnosticBrowserAbort(this, direction, streamId, safeReason);
    }

    GuacamoleInstruction pollQueuedAbort() {
        QueuedAbort abort = queuedServerAborts.poll();
        return abort == null ? null : abort.instruction;
    }

    boolean hasQueuedAbort() {
        return !queuedServerAborts.isEmpty();
    }

    boolean hasQueuedAbort(LeaseTransferEventBridge.Direction direction, String streamId) {
        if (direction == null || streamId == null)
            return false;
        for (QueuedAbort abort : queuedServerAborts) {
            if (abort.direction == direction && streamId.equals(abort.streamId))
                return true;
        }
        return false;
    }

    boolean markDisconnectRecorded() {
        return disconnectRecorded.compareAndSet(false, true);
    }

    /** Return whether this decorator generation can still admit instructions. */
    boolean isActive() {
        return active.get();
    }

    /** Invalidate this decorator generation before interpreter cleanup begins. */
    boolean retire() {
        return active.compareAndSet(true, false);
    }

    private boolean textFrame(GuacamoleInstruction frame, boolean server) throws GuacamoleException {
        if (collaborationFilter == null || !isActive()
                || !collaborationFilter.textFrame(frame, server, this, owner))
            return false;
        owner.requireOwnedSocket(this, server ? "SERVER" : "CLIENT", frame);
        return true;
    }

    private GuacamoleInstruction filterServer(GuacamoleInstruction instruction)
            throws GuacamoleException {
        return collaborationFilter == null ? instruction
                : collaborationFilter.fromServer(instruction, this, owner);
    }

    private GuacamoleInstruction filterClient(GuacamoleInstruction instruction)
            throws GuacamoleException {
        return collaborationFilter == null ? instruction
                : collaborationFilter.fromBrowser(instruction, this, owner);
    }

    private GuacamoleInstruction nextAnnouncement() {
        return collaborationFilter == null ? null : collaborationFilter.takeAnnouncement();
    }

    @Override
    public void close() throws GuacamoleException {
        if (!closed.compareAndSet(false, true))
            return;
        try {
            owner.closeSocket(this);
        }
        finally {
            super.close();
        }
    }

    private static final class Reader implements GuacamoleReader {
        private final GuacamoleReader delegate;
        private final LeaseTransferSocket socket;
        private final InstructionBuffer frames = new InstructionBuffer();

        private Reader(GuacamoleReader delegate, LeaseTransferSocket socket) {
            this.delegate = delegate;
            this.socket = socket;
        }

        @Override
        public boolean available() throws GuacamoleException {
            return socket.hasQueuedAbort()
                    || (socket.collaborationFilter != null
                        && socket.collaborationFilter.hasAnnouncement())
                    || delegate.available();
        }

        @Override
        public char[] read() throws GuacamoleException {
            GuacamoleInstruction abort = socket.pollQueuedAbort();
            if (abort != null)
                return abort.toString().toCharArray();
            GuacamoleInstruction announcement = socket.nextAnnouncement();
            if (announcement != null)
                return announcement.toString().toCharArray();
            char[] chars;
            try {
                chars = delegate.read();
            }
            catch (GuacamoleException failure) {
                // Diagnostics must not turn a parser/decorator exception into
                // a new tunnel lifecycle transition.  Preserve the existing
                // close path and only record the observed source here.
                socket.owner.recordDisconnect(socket, "READER_ERROR");
                throw failure;
            }
            if (chars == null)
                socket.owner.recordDisconnect(socket, "READER_EOF");
            if (chars == null)
                return null;
            try {
                StringBuilder forwarded = new StringBuilder(chars.length);
                frames.append(chars, 0, chars.length, (encoded, instruction) -> {
                    if (socket.textFrame(instruction, true)) {
                        forwarded.append(encoded);
                        return;
                    }
                    GuacamoleInstruction allowed = socket.filterServer(instruction);
                    if (allowed != null && socket.owner.observeServer(socket, allowed))
                        forwarded.append(allowed == instruction ? encoded : allowed.toString());
                    else if (allowed != null) {
                        GuacamoleInstruction replacement = socket.pollQueuedAbort();
                        if (replacement != null)
                            forwarded.append(replacement.toString());
                    }
                    GuacamoleInstruction drive = socket.nextAnnouncement();
                    if (drive != null)
                        forwarded.append(drive.toString());
                });
                return forwarded.toString().toCharArray();
            }
            catch (GuacamoleException failure) {
                socket.owner.recordDisconnect(socket, "READER_ERROR");
                throw failure;
            }
        }

        @Override
        public GuacamoleInstruction readInstruction() throws GuacamoleException {
            while (true) {
                GuacamoleInstruction abort = socket.pollQueuedAbort();
                if (abort != null)
                    return abort;
                GuacamoleInstruction announcement = socket.nextAnnouncement();
                if (announcement != null)
                    return announcement;
                GuacamoleInstruction instruction;
                try {
                    instruction = delegate.readInstruction();
                }
                catch (GuacamoleException failure) {
                    socket.owner.recordDisconnect(socket, "READER_ERROR");
                    throw failure;
                }
                if (instruction == null)
                    socket.owner.recordDisconnect(socket, "READER_EOF");
                if (instruction == null)
                    return null;
                try {
                    if (socket.textFrame(instruction, true))
                        return instruction;
                    GuacamoleInstruction allowed = socket.filterServer(instruction);
                    if (allowed == null)
                        continue;
                    if (socket.owner.observeServer(socket, allowed))
                        return allowed;
                    GuacamoleInstruction replacement = socket.pollQueuedAbort();
                    if (replacement != null)
                        return replacement;
                    // A terminal late frame is deliberately dropped without a
                    // synthetic abort. Continue to the next protocol frame.
                }
                catch (GuacamoleException failure) {
                    socket.owner.recordDisconnect(socket, "READER_ERROR");
                    throw failure;
                }
            }
        }
    }

    private static final class Writer implements GuacamoleWriter {
        private final GuacamoleWriter delegate;
        private final LeaseTransferSocket socket;
        private final InstructionBuffer frames = new InstructionBuffer();

        private Writer(GuacamoleWriter delegate, LeaseTransferSocket socket) {
            this.delegate = delegate;
            this.socket = socket;
        }

        @Override
        public void write(char[] chars, int offset, int length) throws GuacamoleException {
            try {
                frames.append(chars, offset, length, (encoded, instruction) -> {
                    if (socket.textFrame(instruction, false)) {
                        char[] data = encoded.toCharArray();
                        delegate.write(data, 0, data.length);
                        return;
                    }
                    GuacamoleInstruction allowed = socket.filterClient(instruction);
                    if (allowed != null)
                        socket.owner.forwardClient(socket, allowed, () -> {
                            char[] data = allowed == instruction ? encoded.toCharArray()
                                    : allowed.toString().toCharArray();
                            delegate.write(data, 0, data.length);
                        });
                });
            }
            catch (GuacamoleException failure) {
                socket.owner.recordDisconnect(socket, "WRITER_ERROR");
                throw failure;
            }
        }

        @Override
        public void write(char[] chars) throws GuacamoleException {
            write(chars, 0, chars.length);
        }

        @Override
        public void writeInstruction(GuacamoleInstruction instruction)
                throws GuacamoleException {
            try {
                if (socket.textFrame(instruction, false)) {
                    delegate.writeInstruction(instruction);
                    return;
                }
                GuacamoleInstruction allowed = socket.filterClient(instruction);
                if (allowed != null)
                    socket.owner.forwardClient(socket, allowed, () -> delegate.writeInstruction(allowed));
            }
            catch (GuacamoleException failure) {
                socket.owner.recordDisconnect(socket, "WRITER_ERROR");
                throw failure;
            }
        }
    }

    private static final class QueuedAbort {
        private final LeaseTransferEventBridge.Direction direction;
        private final String streamId;
        private final GuacamoleInstruction instruction;

        private QueuedAbort(LeaseTransferEventBridge.Direction direction, String streamId,
                GuacamoleInstruction instruction) {
            this.direction = direction;
            this.streamId = streamId;
            this.instruction = instruction;
        }
    }

    /**
     * Buffers raw Guacamole characters until complete length-prefixed
     * instructions are available.  The decorator must inspect complete
     * instructions to suppress a policy-rejected file/body frame, but it must
     * retain and later forward a partial frame exactly as received.
     */
    private static final class InstructionBuffer {
        private final StringBuilder pending = new StringBuilder();

        private void append(char[] chars, int offset, int length,
                InstructionConsumer consumer) throws GuacamoleException {
            if (chars == null)
                throw new GuacamoleException("Invalid null instruction buffer");
            if (offset < 0 || length < 0 || offset > chars.length - length)
                throw new GuacamoleException("Invalid instruction buffer range");
            if (length > MAX_INSTRUCTION_BUFFER_CHARS
                    || pending.length() > MAX_INSTRUCTION_BUFFER_CHARS - length)
                throw new GuacamoleException("INSTRUCTION_BUFFER_LIMIT_EXCEEDED");
            pending.append(chars, offset, length);
            while (true) {
                int frameLength = completeFrameLength();
                if (frameLength == 0)
                    return;
                String encoded = pending.substring(0, frameLength);
                pending.delete(0, frameLength);
                GuacamoleParser parser = new GuacamoleParser();
                char[] frame = encoded.toCharArray();
                int frameOffset = 0;
                while (frameOffset < frame.length) {
                    int consumed = parser.append(frame, frameOffset,
                            frame.length - frameOffset);
                    if (consumed < 1)
                        throw new GuacamoleException("Invalid complete instruction");
                    frameOffset += consumed;
                }
                GuacamoleInstruction instruction = parser.next();
                if (instruction == null)
                    throw new GuacamoleException("Invalid complete instruction");
                consumer.accept(encoded, instruction);
                if ("disconnect".equals(instruction.getOpcode())) {
                    pending.setLength(0);
                    return;
                }
            }
        }

        /** Return zero when the pending prefix is valid but incomplete. */
        private int completeFrameLength() throws GuacamoleException {
            int index = 0;
            while (true) {
                if (index >= pending.length())
                    return 0;
                int length = 0;
                boolean hasDigits = false;
                while (index < pending.length()) {
                    char current = pending.charAt(index);
                    if (current >= '0' && current <= '9') {
                        hasDigits = true;
                        if (length > (Integer.MAX_VALUE - (current - '0')) / 10)
                            throw new GuacamoleException("Instruction length is too large.");
                        length = length * 10 + current - '0';
                        index++;
                    }
                    else
                        break;
                }
                if (!hasDigits)
                    throw new GuacamoleException("Non-numeric character in element length.");
                if (index >= pending.length())
                    return 0;
                if (pending.charAt(index) != '.')
                    throw new GuacamoleException("Non-numeric character in element length.");
                index++;

                int codePoints = 0;
                while (codePoints < length) {
                    if (index >= pending.length())
                        return 0;
                    char current = pending.charAt(index);
                    if (Character.isHighSurrogate(current)) {
                        if (index + 1 >= pending.length())
                            return 0;
                        if (!Character.isLowSurrogate(pending.charAt(index + 1)))
                            throw new GuacamoleException("Invalid surrogate in instruction.");
                        index += 2;
                    }
                    else
                        index++;
                    codePoints++;
                }
                if (index >= pending.length())
                    return 0;
                char terminator = pending.charAt(index++);
                if (terminator == ';')
                    return index;
                if (terminator != ',')
                    throw new GuacamoleException(
                            "Element terminator of instruction was not ';' nor ','.");
            }
        }
    }

    @FunctionalInterface
    private interface InstructionConsumer {
        void accept(String encoded, GuacamoleInstruction instruction)
                throws GuacamoleException;
    }
}
