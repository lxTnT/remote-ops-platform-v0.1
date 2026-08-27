/* FE012-04 POC ONLY. */
package org.apache.guacamole.remoteops.poc;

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

/** Live Guacamole socket decorator used by the POC connection. */
final class Fe01204TransferSocket extends DelegatingGuacamoleSocket
        implements Fe01204TransferRegistry.Target {

    private final Fe01204TransferProtocol owner;
    private final Queue<GuacamoleInstruction> queuedServerAborts =
            new ConcurrentLinkedQueue<GuacamoleInstruction>();
    private final AtomicBoolean closed = new AtomicBoolean(false);
    private volatile GuacamoleReader reader;
    private volatile GuacamoleWriter writer;

    Fe01204TransferSocket(GuacamoleSocket delegate, Fe01204TransferProtocol owner) {
        super(delegate);
        this.owner = owner;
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

    void sendAbort(Fe01204TransferEventBridge.Direction direction, String streamId,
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
        if (direction == Fe01204TransferEventBridge.Direction.UPLOAD) {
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
        queuedServerAborts.offer(browserAbort);
    }

    GuacamoleInstruction pollQueuedAbort() {
        return queuedServerAborts.poll();
    }

    boolean hasQueuedAbort() {
        return !queuedServerAborts.isEmpty();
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
        private final Fe01204TransferSocket socket;
        private final GuacamoleParser parser = new GuacamoleParser();

        private Reader(GuacamoleReader delegate, Fe01204TransferSocket socket) {
            this.delegate = delegate;
            this.socket = socket;
        }

        @Override
        public boolean available() throws GuacamoleException {
            return socket.hasQueuedAbort() || delegate.available();
        }

        @Override
        public char[] read() throws GuacamoleException {
            GuacamoleInstruction abort = socket.pollQueuedAbort();
            if (abort != null)
                return abort.toString().toCharArray();
            char[] chars = delegate.read();
            if (chars != null) {
                parser.append(chars);
                while (parser.hasNext())
                    socket.owner.observeServer(socket, parser.next());
            }
            return chars;
        }

        @Override
        public GuacamoleInstruction readInstruction() throws GuacamoleException {
            GuacamoleInstruction abort = socket.pollQueuedAbort();
            if (abort != null)
                return abort;
            GuacamoleInstruction instruction = delegate.readInstruction();
            socket.owner.observeServer(socket, instruction);
            return instruction;
        }
    }

    private static final class Writer implements GuacamoleWriter {
        private final GuacamoleWriter delegate;
        private final Fe01204TransferSocket socket;
        private final GuacamoleParser parser = new GuacamoleParser();

        private Writer(GuacamoleWriter delegate, Fe01204TransferSocket socket) {
            this.delegate = delegate;
            this.socket = socket;
        }

        @Override
        public void write(char[] chars, int offset, int length) throws GuacamoleException {
            parser.append(chars, offset, length);
            while (parser.hasNext())
                socket.owner.observeClient(socket, parser.next());
            delegate.write(chars, offset, length);
        }

        @Override
        public void write(char[] chars) throws GuacamoleException {
            write(chars, 0, chars.length);
        }

        @Override
        public void writeInstruction(GuacamoleInstruction instruction)
                throws GuacamoleException {
            socket.owner.observeClient(socket, instruction);
            delegate.writeInstruction(instruction);
        }
    }
}
