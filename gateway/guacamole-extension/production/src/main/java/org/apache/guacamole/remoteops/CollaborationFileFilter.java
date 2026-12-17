package org.apache.guacamole.remoteops;

import java.util.HashSet;
import java.util.List;
import java.util.Set;
import java.util.function.BooleanSupplier;
import org.apache.guacamole.GuacamoleException;
import org.apache.guacamole.protocol.GuacamoleInstruction;

/** Adds authenticated Shared Drive frames to a writable participant's display stream. */
final class CollaborationFileFilter {

    interface Confirm {
        void run() throws GuacamoleException;
    }

    private static final int MAX_PENDING_GETS = 1024;
    private final CollaborationDisplayFilter display = new CollaborationDisplayFilter();
    private final CollaborationClipboard clipboard = new CollaborationClipboard();
    private final BooleanSupplier live;
    private final BooleanSupplier confirmed;
    private final boolean inputAllowed;
    private final Confirm confirm;
    private final Set<String> requestedPaths = new HashSet<>();
    private GuacamoleInstruction pendingDrive;
    private String object;

    CollaborationFileFilter(BooleanSupplier live, BooleanSupplier confirmed, boolean inputAllowed,
            Confirm confirm) {
        this.live = live;
        this.confirmed = confirmed;
        this.inputAllowed = inputAllowed;
        this.confirm = confirm;
    }

    // A newly opened clipboard may reuse a finished file stream index. Keep its
    // frames out of file terminal handling without bypassing live file checks.
    boolean textFrame(GuacamoleInstruction frame, boolean server, LeaseTransferSocket socket,
            LeaseTransferProtocol protocol) throws GuacamoleException {
        if (!inputAllowed || !confirmed.getAsBoolean() || !live.getAsBoolean())
            return false;
        if (server && "clipboard".equals(frame.getOpcode()))
            display.filter(frame);
        return clipboard.accept(frame, server, socket, protocol);
    }

    GuacamoleInstruction fromServer(GuacamoleInstruction frame, LeaseTransferSocket socket,
            LeaseTransferProtocol protocol) throws GuacamoleException {
        if (!live.getAsBoolean())
            throw new GuacamoleException("Collaboration authorization ended");
        String opcode = frame.getOpcode();
        List<String> args = frame.getArgs();
        if ("sync".equals(opcode) && !confirmed.getAsBoolean()) {
            confirm.run();
            if (!live.getAsBoolean())
                throw new GuacamoleException("Collaboration authorization ended");
        }
        if ("filesystem".equals(opcode)) {
            captureDrive(frame);
            return null;
        }
        GuacamoleInstruction drawing = display.filter(frame);
        if (drawing != null)
            return drawing;
        if (!confirmed.getAsBoolean())
            return null;
        if ("body".equals(opcode) && args.size() == 4 && consumeGet(args.get(0), args.get(3)))
            return frame;
        if ("undefine".equals(opcode) && args.size() == 1 && undefine(args.get(0)))
            return frame;
        if (args.isEmpty())
            return null;
        if (("blob".equals(opcode) || "end".equals(opcode))
                && protocol.knownFileDataStream(socket, args.get(0), true))
            return frame;
        if ("ack".equals(opcode) && protocol.knownFileDataStream(socket, args.get(0), false))
            return frame;
        return null;
    }

    GuacamoleInstruction fromBrowser(GuacamoleInstruction frame, LeaseTransferSocket socket,
            LeaseTransferProtocol protocol) throws GuacamoleException {
        if (!live.getAsBoolean())
            return null;
        String opcode = frame.getOpcode();
        List<String> args = frame.getArgs();
        boolean ready = confirmed.getAsBoolean();
        if (!"ack".equals(opcode) && CollaborationRuntime.allowedInput(opcode, ready && inputAllowed))
            return frame;
        if (!ready)
            return null;
        if ("get".equals(opcode) && args.size() == 2 && registerGet(args.get(0), args.get(1)))
            return frame;
        if (("put".equals(opcode) && args.size() == 4 && isDrive(args.get(0)))
                || ("file".equals(opcode) && args.size() == 3 && hasDrive()))
            return frame;
        if (args.isEmpty())
            return null;
        if (("blob".equals(opcode) || "end".equals(opcode))
                && protocol.knownFileDataStream(socket, args.get(0), false))
            return frame;
        if ("ack".equals(opcode) && protocol.knownFileDataStream(socket, args.get(0), true))
            return frame;
        return null;
    }

    private synchronized void captureDrive(GuacamoleInstruction frame) {
        List<String> args = frame.getArgs();
        if (pendingDrive == null && object == null && args.size() == 2
                && args.get(0).matches("[0-9]{1,10}") && "Shared Drive".equals(args.get(1)))
            pendingDrive = frame;
    }

    synchronized boolean hasAnnouncement() {
        return pendingDrive != null && confirmed.getAsBoolean();
    }

    GuacamoleInstruction takeAnnouncement() {
        if (!live.getAsBoolean())
            return null;
        synchronized (this) {
            if (!hasAnnouncement())
                return null;
            GuacamoleInstruction frame = pendingDrive;
            pendingDrive = null;
            object = frame.getArgs().get(0);
            return frame;
        }
    }

    private synchronized boolean hasDrive() {
        return object != null;
    }

    private synchronized boolean isDrive(String candidate) {
        return candidate.equals(object);
    }

    private synchronized boolean registerGet(String candidate, String path) {
        return isDrive(candidate) && requestedPaths.size() < MAX_PENDING_GETS
                && !path.isEmpty() && path.length() <= 4096 && requestedPaths.add(path);
    }

    private synchronized boolean consumeGet(String candidate, String path) {
        return isDrive(candidate) && requestedPaths.remove(path);
    }

    private synchronized boolean undefine(String candidate) {
        if (!isDrive(candidate))
            return false;
        object = null;
        requestedPaths.clear();
        return true;
    }
}
