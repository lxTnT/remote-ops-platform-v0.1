/* FE012-04 POC ONLY. */
package org.apache.guacamole.remoteops.poc;

import java.io.IOException;
import java.nio.charset.StandardCharsets;
import java.nio.ByteBuffer;
import java.nio.channels.SeekableByteChannel;
import java.nio.file.Files;
import java.nio.file.LinkOption;
import java.nio.file.NoSuchFileException;
import java.nio.file.Path;
import java.nio.file.StandardOpenOption;
import java.security.MessageDigest;
import java.security.NoSuchAlgorithmException;
import java.util.LinkedHashSet;
import java.util.Set;

/**
 * Consumes a narrow, operator-created ASCII generation marker without ever
 * writing it.  A marker generation is remembered in a bounded set so a
 * repeated START cannot keep failing after the one-shot arm is consumed.
 */
final class Fe01204AuditStartFaultInjector implements Fe01204AuditStartFault {

    private static final int MAX_GENERATION_BYTES = 64;
    private static final int MAX_REMEMBERED_GENERATIONS = 64;

    private final Path markerPath;
    private final Set<String> consumedGenerations = new LinkedHashSet<String>();

    Fe01204AuditStartFaultInjector(Path markerPath) {
        if (markerPath == null)
            throw new IllegalArgumentException("audit fault marker path is required");
        this.markerPath = markerPath.toAbsolutePath().normalize();
    }

    @Override
    public synchronized String consumeGeneration() throws IOException {
        if (!Files.exists(markerPath, LinkOption.NOFOLLOW_LINKS))
            return null;
        if (Files.isSymbolicLink(markerPath)
                || !Files.isRegularFile(markerPath, LinkOption.NOFOLLOW_LINKS)
                || !Files.isReadable(markerPath))
            throw new IOException("POC audit fault marker is not a readable regular file");
        byte[] bytes = new byte[MAX_GENERATION_BYTES + 1];
        int length = 0;
        try (SeekableByteChannel channel = Files.newByteChannel(markerPath,
                StandardOpenOption.READ, LinkOption.NOFOLLOW_LINKS)) {
            ByteBuffer buffer = ByteBuffer.wrap(bytes);
            while (buffer.hasRemaining()) {
                int read = channel.read(buffer);
                if (read < 0)
                    break;
            }
            length = buffer.position();
        }
        catch (NoSuchFileException exception) {
            // A concurrent disarm is equivalent to no armed generation.
            return null;
        }
        if (length == 0 || length > MAX_GENERATION_BYTES)
            throw new IOException("POC audit fault marker is invalid");
        byte[] generationBytes = java.util.Arrays.copyOf(bytes, length);
        String generation = new String(generationBytes, StandardCharsets.US_ASCII);
        if (!java.util.Arrays.equals(generationBytes,
                generation.getBytes(StandardCharsets.US_ASCII))
                || !generation.matches("[A-Za-z0-9._-]{1,64}"))
            throw new IOException("POC audit fault marker is invalid");
        if (consumedGenerations.contains(generation))
            return null;
        consumedGenerations.add(generation);
        while (consumedGenerations.size() > MAX_REMEMBERED_GENERATIONS)
            consumedGenerations.remove(consumedGenerations.iterator().next());
        return digest(generation);
    }

    private static String digest(String generation) throws IOException {
        try {
            byte[] value = MessageDigest.getInstance("SHA-256").digest(
                    generation.getBytes(StandardCharsets.US_ASCII));
            StringBuilder result = new StringBuilder(16);
            for (int index = 0; index < 8; index++)
                result.append(String.format("%02x", value[index] & 0xff));
            return result.toString();
        }
        catch (NoSuchAlgorithmException exception) {
            throw new IOException("SHA-256 is unavailable", exception);
        }
    }
}
