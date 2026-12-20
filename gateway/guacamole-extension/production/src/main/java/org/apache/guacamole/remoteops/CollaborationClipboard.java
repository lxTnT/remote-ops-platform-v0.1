package org.apache.guacamole.remoteops;

import java.util.List;
import org.apache.guacamole.GuacamoleException;
import org.apache.guacamole.protocol.GuacamoleInstruction;

/** One text stream per direction on one confirmed participant socket. */
final class CollaborationClipboard {
    private final String[] streams = new String[2];

    private boolean disconnected;

    synchronized boolean accept(GuacamoleInstruction frame, boolean server,
            LeaseTransferSocket socket, LeaseTransferProtocol protocol) throws GuacamoleException {
        if ("disconnect".equals(frame.getOpcode()))
            disconnected = true;
        if (disconnected)
            return false;
        List<String> args = frame.getArgs();
        if (args.isEmpty())
            return false;
        String id = args.get(0);
        int side = server ? 1 : 0;
        switch (frame.getOpcode()) {
            case "clipboard":
                streams[side] = null;
                if (args.size() != 2 || !"text/plain".equalsIgnoreCase(args.get(1))
                        || !id.matches("0|[1-9][0-9]{0,8}")
                        || (protocol != null && protocol.knownFileDataStream(socket, id, server)))
                    return false;
                streams[side] = id;
                return true;
            case "ack":
                return args.size() == 3 && id.equals(streams[1 - side]);
            case "blob":
                return args.size() == 2 && id.equals(streams[side]);
            case "end":
                if (args.size() != 1 || !id.equals(streams[side]))
                    return false;
                streams[side] = null;
                return true;
            case "body": case "put":
                if (args.size() < 2)
                    return false;
                id = args.get(1);
                // fall through
            case "img": case "file": case "pipe": case "argv": case "audio": case "video":
                if (id.equals(streams[side]))
                    streams[side] = null;
                return false;
            default:
                return false;
        }
    }
}
