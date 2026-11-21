package org.apache.guacamole.remoteops;

import java.util.Arrays;
import java.util.HashMap;
import java.util.HashSet;
import java.util.List;
import java.util.Map;
import java.util.Set;
import org.apache.guacamole.GuacamoleException;
import org.apache.guacamole.protocol.GuacamoleFilter;
import org.apache.guacamole.protocol.GuacamoleInstruction;
import org.apache.guacamole.protocol.GuacamoleParser;

/** Forwards display data even when the original RDP owner has extra channels enabled. */
final class CollaborationDisplayFilter implements GuacamoleFilter {

    private static final Set<String> DRAWING = new HashSet<>(Arrays.asList(
            "arc", "cfill", "clip", "close", "copy", "cstroke", "cursor", "curve",
            "dispose", "distort", "identity", "jpeg", "lfill", "line", "lstroke",
            "mouse", "move", "png", "pop", "push", "rect", "reset", "set", "shade",
            "size", "start", "transfer", "transform", "webp"));
    private static final Set<String> LIFECYCLE = new HashSet<>(Arrays.asList(
            "disconnect", "error", "nop", "sync"));
    private static final int MAX_NESTED_STREAMS = 4096;

    private final Set<String> imageStreams = new HashSet<>();
    private final Map<String, GuacamoleParser> nested = new HashMap<>();

    @Override
    public GuacamoleInstruction filter(GuacamoleInstruction instruction) throws GuacamoleException {
        if ("nest".equals(instruction.getOpcode()))
            return filterNested(instruction.getArgs());
        return filterFrame(instruction);
    }

    private GuacamoleInstruction filterFrame(GuacamoleInstruction instruction) {
        String opcode = instruction.getOpcode();
        if (DRAWING.contains(opcode) || LIFECYCLE.contains(opcode))
            return instruction;
        List<String> args = instruction.getArgs();
        if (args.isEmpty())
            return null;
        String stream = args.get(0);
        switch (opcode) {
            case "img":
                if (args.size() == 6 && args.get(3).startsWith("image/")) {
                    imageStreams.add(stream);
                    return instruction;
                }
                imageStreams.remove(stream);
                return null;
            case "blob":
                return imageStreams.contains(stream) ? instruction : null;
            case "end":
                return imageStreams.remove(stream) ? instruction : null;
            case "audio":
            case "video":
            case "clipboard":
            case "file":
            case "pipe":
            case "argv":
                imageStreams.remove(stream);
                return null;
            case "body":
                if (args.size() > 1)
                    imageStreams.remove(args.get(1));
                return null;
            default:
                return null;
        }
    }

    private GuacamoleInstruction filterNested(List<String> args) throws GuacamoleException {
        if (args.size() != 2)
            throw new GuacamoleException("Invalid nested display instruction");
        String index = args.get(0);
        if (!nested.containsKey(index) && nested.size() >= MAX_NESTED_STREAMS)
            throw new GuacamoleException("Too many nested display streams");
        GuacamoleParser parser = nested.computeIfAbsent(index, key -> new GuacamoleParser());
        char[] data = args.get(1).toCharArray();
        StringBuilder display = new StringBuilder();
        int offset = 0;
        while (offset < data.length) {
            int consumed = parser.append(data, offset, data.length - offset);
            if (consumed == 0)
                throw new GuacamoleException("Invalid nested display instruction");
            offset += consumed;
            GuacamoleInstruction frame;
            while ((frame = parser.next()) != null) {
                GuacamoleInstruction allowed = filterFrame(frame);
                if (allowed != null)
                    display.append(allowed.toString());
            }
        }
        return display.length() == 0 ? null
                : new GuacamoleInstruction("nest", index, display.toString());
    }
}
