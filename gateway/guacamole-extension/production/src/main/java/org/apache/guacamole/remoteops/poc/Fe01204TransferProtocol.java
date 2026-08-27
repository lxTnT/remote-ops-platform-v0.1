/* FE012-04 POC ONLY. */
package org.apache.guacamole.remoteops.poc;

import java.nio.charset.StandardCharsets;
import java.security.MessageDigest;
import java.security.NoSuchAlgorithmException;
import java.util.ArrayList;
import java.util.Base64;
import java.util.Collections;
import java.util.List;
import java.util.concurrent.ConcurrentHashMap;
import java.util.concurrent.ConcurrentMap;
import org.apache.guacamole.GuacamoleException;
import org.apache.guacamole.io.GuacamoleReader;
import org.apache.guacamole.io.GuacamoleWriter;
import org.apache.guacamole.net.DelegatingGuacamoleSocket;
import org.apache.guacamole.net.GuacamoleSocket;
import org.apache.guacamole.protocol.GuacamoleInstruction;
import org.apache.guacamole.protocol.GuacamoleParser;

/**
 * Exact protocol decorator for the POC.  The decorator is attached only
 * after ConfiguredGuacamoleSocket has completed the real guacd handshake.
 */
public final class Fe01204TransferProtocol {

    private static final java.util.Set<Fe01204TransferProtocol> ACTIVE_PROTOCOLS =
            Collections.newSetFromMap(
                    new ConcurrentHashMap<Fe01204TransferProtocol, Boolean>());

    private final Fe01204DrivePolicy policy;
    private final Fe01204TransferEventBridge eventBridge;
    private final String leaseId;
    private final String operatorId;
    private final ConcurrentMap<String, TransferState> transfers =
            new ConcurrentHashMap<String, TransferState>();
    private final Object gate = new Object();

    public Fe01204TransferProtocol(Fe01204DrivePolicy policy,
            Fe01204TransferEventBridge eventBridge, String leaseId, String operatorId) {
        if (policy == null || eventBridge == null || leaseId == null || operatorId == null)
            throw new IllegalArgumentException("POC transfer protocol arguments are required");
        this.policy = policy;
        this.eventBridge = eventBridge;
        this.leaseId = leaseId;
        this.operatorId = operatorId;
        ACTIVE_PROTOCOLS.add(this);
    }

    GuacamoleSocket decorate(GuacamoleSocket configuredSocket) {
        if (configuredSocket == null)
            throw new IllegalArgumentException("configured socket is required");
        return new Fe01204TransferSocket(configuredSocket, this);
    }

    public void cancelAll(String reason) {
        List<TransferState> active = new ArrayList<TransferState>(transfers.values());
        for (TransferState state : active) {
            if (transfers.remove(state.key, state)) {
                try {
                    eventBridge.cancel(state.context);
                }
                catch (Exception ignored) {
                    // Cancellation must not close the RDP socket or prevent the
                    // remaining active direction from being cancelled.
                }
            }
        }
    }

    /** Global POC kill switch; it cancels streams but never closes RDP sockets. */
    public static void cancelAllActive(String reason) {
        for (Fe01204TransferProtocol protocol : ACTIVE_PROTOCOLS)
            protocol.cancelAll(reason);
    }

    private void unregister() {
        ACTIVE_PROTOCOLS.remove(this);
    }

    private void observeClient(GuacamoleInstruction instruction) throws GuacamoleException {
        if (instruction == null)
            throw new GuacamoleException("POC protocol instruction is null");
        String opcode = instruction.getOpcode();
        List<String> args = instruction.getArgs();
        if ("put".equals(opcode)) {
            requireArgumentsExact(args, 4, "put");
            startTransfer(Fe01204TransferEventBridge.Direction.UPLOAD,
                    args.get(0), args.get(3), "put");
        }
        else if ("file".equals(opcode)) {
            requireArgumentsExact(args, 3, "file");
            startTransfer(Fe01204TransferEventBridge.Direction.UPLOAD,
                    args.get(0), args.get(2), "file");
        }
        else if ("blob".equals(opcode)) {
            requireArgumentsExact(args, 2, "blob");
            addBlob(Fe01204TransferEventBridge.Direction.UPLOAD, args.get(0), args.get(1));
        }
        else if ("end".equals(opcode)) {
            requireArgumentsExact(args, 1, "end");
            completeTransfer(Fe01204TransferEventBridge.Direction.UPLOAD, args.get(0));
        }
    }

    private void observeServer(GuacamoleInstruction instruction) throws GuacamoleException {
        if (instruction == null)
            throw new GuacamoleException("POC protocol instruction is null");
        String opcode = instruction.getOpcode();
        List<String> args = instruction.getArgs();
        if ("body".equals(opcode)) {
            requireArgumentsExact(args, 3, "body");
            startTransfer(Fe01204TransferEventBridge.Direction.DOWNLOAD,
                    args.get(0), args.get(2), "body");
        }
        else if ("blob".equals(opcode)) {
            requireArgumentsExact(args, 2, "blob");
            addBlob(Fe01204TransferEventBridge.Direction.DOWNLOAD, args.get(0), args.get(1));
        }
        else if ("end".equals(opcode)) {
            requireArgumentsExact(args, 1, "end");
            completeTransfer(Fe01204TransferEventBridge.Direction.DOWNLOAD, args.get(0));
        }
        else if ("ack".equals(opcode)) {
            requireArgumentsExact(args, 3, "ack");
            int code = parseInteger(args.get(2), "ack code");
            if (code != 0)
                failAnyDirection(args.get(0), "GUAC_ACK_" + code);
        }
        else if ("error".equals(opcode)) {
            requireArgumentsExact(args, 2, "error");
            int code = parseInteger(args.get(1), "error code");
            failAll("GUAC_ERROR_" + code);
        }
    }

    private void startTransfer(Fe01204TransferEventBridge.Direction direction,
            String streamId, String filename, String opcode) throws GuacamoleException {
        String id = streamId(streamId);
        if ((direction == Fe01204TransferEventBridge.Direction.UPLOAD
                && !policy.isUploadEnabled())
                || (direction == Fe01204TransferEventBridge.Direction.DOWNLOAD
                && !policy.isDownloadEnabled()))
            throw new GuacamoleException("FILE_TRANSFER_DIRECTION_DISABLED");
        Fe01204TransferEventBridge.EventContext context = context(direction, id, filename);
        TransferState state = new TransferState(key(direction, id), direction, context);
        synchronized (gate) {
            if (hasDirection(direction))
                throw new GuacamoleException("FILE_TRANSFER_DIRECTION_BUSY");
            try {
                // This call is intentionally before the socket delegate write.
                eventBridge.start(context);
            }
            catch (Exception exception) {
                throw new GuacamoleException("TRANSFER_START_AUDIT_FAILED", exception);
            }
            transfers.put(state.key, state);
        }
    }

    private void addBlob(Fe01204TransferEventBridge.Direction direction,
            String streamId, String encoded) throws GuacamoleException {
        String id = streamId(streamId);
        TransferState state = transfers.get(key(direction, id));
        if (state == null)
            throw new GuacamoleException("FILE_TRANSFER_STREAM_NOT_STARTED");
        final int count;
        try {
            count = Base64.getDecoder().decode(encoded).length;
        }
        catch (IllegalArgumentException exception) {
            failAndRemove(state, "INVALID_BLOB_BASE64");
            throw new GuacamoleException("INVALID_BLOB_BASE64", exception);
        }
        synchronized (state) {
            if (state.terminal)
                throw new GuacamoleException("FILE_TRANSFER_STREAM_TERMINATED");
            state.byteCount += count;
        }
    }

    private void completeTransfer(Fe01204TransferEventBridge.Direction direction,
            String streamId) throws GuacamoleException {
        String id = streamId(streamId);
        TransferState state = transfers.remove(key(direction, id));
        if (state == null)
            throw new GuacamoleException("FILE_TRANSFER_STREAM_NOT_STARTED");
        synchronized (state) {
            if (state.terminal)
                throw new GuacamoleException("FILE_TRANSFER_STREAM_TERMINATED");
            state.terminal = true;
        }
        try {
            eventBridge.complete(state.context, state.byteCount);
        }
        catch (Exception exception) {
            throw new GuacamoleException("TRANSFER_COMPLETE_AUDIT_FAILED", exception);
        }
    }

    private void failTransfer(Fe01204TransferEventBridge.Direction direction,
            String streamId, String reason) throws GuacamoleException {
        TransferState state = transfers.remove(key(direction, streamId(streamId)));
        if (state != null)
            failState(state, reason);
    }

    private void failAnyDirection(String streamId, String reason) throws GuacamoleException {
        String id = streamId(streamId);
        TransferState upload = transfers.remove(key(
                Fe01204TransferEventBridge.Direction.UPLOAD, id));
        if (upload != null) {
            failState(upload, reason);
            return;
        }
        TransferState download = transfers.remove(key(
                Fe01204TransferEventBridge.Direction.DOWNLOAD, id));
        if (download != null)
            failState(download, reason);
    }

    private void failAll(String reason) throws GuacamoleException {
        List<TransferState> active = new ArrayList<TransferState>(transfers.values());
        GuacamoleException failure = null;
        for (TransferState state : active) {
            if (!transfers.remove(state.key, state))
                continue;
            try {
                failState(state, reason);
            }
            catch (GuacamoleException exception) {
                failure = exception;
            }
        }
        if (failure != null)
            throw failure;
    }

    private void failAndRemove(TransferState state, String reason) throws GuacamoleException {
        if (transfers.remove(state.key, state))
            failState(state, reason);
    }

    private void failState(TransferState state, String reason) throws GuacamoleException {
        synchronized (state) {
            state.terminal = true;
        }
        try {
            eventBridge.fail(state.context, reason);
        }
        catch (Exception exception) {
            throw new GuacamoleException("TRANSFER_FAIL_AUDIT_FAILED", exception);
        }
    }

    private boolean hasDirection(Fe01204TransferEventBridge.Direction direction) {
        for (TransferState state : transfers.values()) {
            if (state.direction == direction)
                return true;
        }
        return false;
    }

    private Fe01204TransferEventBridge.EventContext context(
            Fe01204TransferEventBridge.Direction direction, String streamId, String filename)
            throws GuacamoleException {
        String name = filename == null ? "" : filename;
        if (name.trim().isEmpty())
            throw new GuacamoleException("FILE_TRANSFER_FILENAME_MISSING");
        String extension = "unknown";
        int dot = name.lastIndexOf('.');
        if (dot >= 0 && dot + 1 < name.length()) {
            String candidate = name.substring(dot + 1).replaceAll("[^A-Za-z0-9]", "");
            if (!candidate.isEmpty() && candidate.length() <= 32)
                extension = candidate.toLowerCase(java.util.Locale.ROOT);
        }
        return new Fe01204TransferEventBridge.EventContext(
                leaseId, operatorId, streamId, direction, extension, sha256(name));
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

    private static int parseInteger(String value, String name) throws GuacamoleException {
        try {
            return Integer.parseInt(value);
        }
        catch (Exception exception) {
            throw new GuacamoleException("Invalid " + name, exception);
        }
    }

    private static void requireArgumentsExact(List<String> args, int count, String opcode)
            throws GuacamoleException {
        if (args == null || args.size() != count)
            throw new GuacamoleException("Invalid " + opcode + " instruction");
    }

    private static String key(Fe01204TransferEventBridge.Direction direction, String streamId) {
        return direction.name() + ":" + streamId;
    }

    private static final class TransferState {
        private final String key;
        private final Fe01204TransferEventBridge.Direction direction;
        private final Fe01204TransferEventBridge.EventContext context;
        private long byteCount;
        private boolean terminal;

        private TransferState(String key, Fe01204TransferEventBridge.Direction direction,
                Fe01204TransferEventBridge.EventContext context) {
            this.key = key;
            this.direction = direction;
            this.context = context;
        }
    }

    private static final class Fe01204TransferSocket extends DelegatingGuacamoleSocket {
        private final Fe01204TransferProtocol owner;
        private volatile GuacamoleReader reader;
        private volatile GuacamoleWriter writer;

        private Fe01204TransferSocket(GuacamoleSocket delegate,
                Fe01204TransferProtocol owner) {
            super(delegate);
            this.owner = owner;
        }

        @Override
        public synchronized GuacamoleReader getReader() {
            if (reader == null)
                reader = new Reader(getDelegateSocket().getReader(), owner);
            return reader;
        }

        @Override
        public synchronized GuacamoleWriter getWriter() {
            if (writer == null)
                writer = new Writer(getDelegateSocket().getWriter(), owner);
            return writer;
        }

        @Override
        public void close() throws GuacamoleException {
            owner.cancelAll("SOCKET_CLOSED");
            owner.unregister();
            super.close();
        }

        private static final class Reader implements GuacamoleReader {
            private final GuacamoleReader delegate;
            private final Fe01204TransferProtocol owner;
            private final GuacamoleParser parser = new GuacamoleParser();

            private Reader(GuacamoleReader delegate, Fe01204TransferProtocol owner) {
                this.delegate = delegate;
                this.owner = owner;
            }

            @Override
            public boolean available() throws GuacamoleException {
                return delegate.available();
            }

            @Override
            public char[] read() throws GuacamoleException {
                char[] chars = delegate.read();
                if (chars != null) {
                    parser.append(chars);
                    while (parser.hasNext())
                        owner.observeServer(parser.next());
                }
                return chars;
            }

            @Override
            public GuacamoleInstruction readInstruction() throws GuacamoleException {
                GuacamoleInstruction instruction = delegate.readInstruction();
                owner.observeServer(instruction);
                return instruction;
            }
        }

        private static final class Writer implements GuacamoleWriter {
            private final GuacamoleWriter delegate;
            private final Fe01204TransferProtocol owner;
            private final GuacamoleParser parser = new GuacamoleParser();

            private Writer(GuacamoleWriter delegate, Fe01204TransferProtocol owner) {
                this.delegate = delegate;
                this.owner = owner;
            }

            @Override
            public void write(char[] chars, int offset, int length) throws GuacamoleException {
                parser.append(chars, offset, length);
                while (parser.hasNext())
                    owner.observeClient(parser.next());
                delegate.write(chars, offset, length);
            }

            @Override
            public void write(char[] chars) throws GuacamoleException {
                write(chars, 0, chars.length);
            }

            @Override
            public void writeInstruction(GuacamoleInstruction instruction)
                    throws GuacamoleException {
                owner.observeClient(instruction);
                delegate.writeInstruction(instruction);
            }
        }
    }
}
