package org.apache.guacamole.remoteops;

import java.util.ArrayList;
import java.util.Collections;
import java.util.List;
import java.util.Queue;
import java.util.UUID;
import java.util.concurrent.ConcurrentLinkedQueue;
import java.util.concurrent.CountDownLatch;
import java.util.concurrent.TimeUnit;
import java.util.function.LongSupplier;
import java.nio.charset.StandardCharsets;
import org.apache.guacamole.GuacamoleException;
import org.apache.guacamole.io.GuacamoleReader;
import org.apache.guacamole.io.GuacamoleWriter;
import org.apache.guacamole.net.GuacamoleSocket;
import org.apache.guacamole.net.GuacamoleTunnel;
import org.apache.guacamole.protocol.GuacamoleClientInformation;
import org.apache.guacamole.protocol.GuacamoleConfiguration;
import org.apache.guacamole.protocol.GuacamoleInstruction;
import org.apache.guacamole.protocol.GuacamoleProtocolVersion;
import org.junit.Assert;
import org.junit.Test;

/** Contract tests for the opt-in production connect/decorator diagnostics seam. */
public final class LeaseTransferDiagnosticsSeamTest {

    private static final String LEASE = "lease-diagnostic";
    private static final String DRIVE =
            "/transfer/0123456789abcdef0123456789abcdef";
    private static final String INDEX_MIME =
            "application/vnd.glyptodon.guacamole.stream-index+json";

    @Test
    public void defaultProductionDiagnosticsAreDisabled() {
        String previous = System.getProperty("remoteops.transfer.diagnostics");
        try {
            System.clearProperty("remoteops.transfer.diagnostics");
            Assert.assertSame(LeaseTransferDiagnostics.disabled(),
                    LeaseTransferDiagnostics.defaultSink());
        }
        finally {
            if (previous == null)
                System.clearProperty("remoteops.transfer.diagnostics");
            else
                System.setProperty("remoteops.transfer.diagnostics", previous);
        }
    }

    @Test
    public void disabledModeHasNoDiagnosticSideEffects() throws Exception {
        RecordingSink sink = new RecordingSink();
        MutableClock clock = new MutableClock();
        ProtocolFactory factory = new ProtocolFactory(
                LeaseTransferDiagnostics.disabled(), clock, 1, 10L);
        LeaseTransferConnection connection = connection(factory);
        LeaseTransferRegistry.setTransfersEnabled(true);
        LeaseTransferRegistry.initializeLease(LEASE, true);
        GuacamoleTunnel tunnel = null;
        try {
            tunnel = connection.connect(new GuacamoleClientInformation(),
                    Collections.<String, String>emptyMap());
            GuacamoleWriter writer = tunnel.getSocket().getWriter();
            writer.writeInstruction(new GuacamoleInstruction(
                    "file", "0", "text/plain", "file.txt"));
            writer.writeInstruction(new GuacamoleInstruction("blob", "0", "aGk="));
            writer.writeInstruction(new GuacamoleInstruction("end", "0"));
            Assert.assertTrue(tunnel.getSocket().isOpen());
            Assert.assertTrue(sink.events.isEmpty());
        }
        finally {
            close(tunnel);
            LeaseTransferRegistry.setTransfersEnabled(true);
        }
    }

    @Test
    public void enabledEventsAreRedactedAndBounded() throws Exception {
        RecordingSink sink = new RecordingSink();
        MutableClock clock = new MutableClock();
        LeaseTransferDiagnostics.Sink diagnostics =
                LeaseTransferDiagnostics.controlled(sink, 32, clock);
        ProtocolFactory factory = new ProtocolFactory(diagnostics, clock, 1, 10L);
        LeaseTransferConnection connection = connection(factory);
        LeaseTransferRegistry.setTransfersEnabled(true);
        LeaseTransferRegistry.initializeLease(LEASE, true);
        GuacamoleTunnel tunnel = null;
        try {
            tunnel = connection.connect(new GuacamoleClientInformation(),
                    Collections.<String, String>emptyMap());
            try {
                tunnel.getSocket().getWriter().writeInstruction(new GuacamoleInstruction(
                        "file", "7", "text/plain", "ticket-secret/hospital-secret.txt"));
            }
            catch (GuacamoleException expected) {
                // The payload is intentionally invalid input for redaction coverage.
            }
            LeaseTransferDiagnostics.awaitIdle(diagnostics);
            Assert.assertFalse(sink.events.isEmpty());
            List<LeaseTransferDiagnostics.Event> snapshot;
            synchronized (sink.events) {
                snapshot = new ArrayList<LeaseTransferDiagnostics.Event>(sink.events);
            }
            for (LeaseTransferDiagnostics.Event event : snapshot) {
                Assert.assertNotNull(event.getEventType());
                Assert.assertNotNull(event.getReason());
                Assert.assertTrue(event.getRelativeMillis() >= 0L);
                Assert.assertTrue(event.getSocketGeneration().matches("UNKNOWN|[0-9a-f]{16}"));
                Assert.assertTrue(event.getConnectionGeneration().matches("UNKNOWN|[0-9a-f]{16}"));
                Assert.assertTrue(event.getProtocolGeneration().matches("UNKNOWN|[0-9a-f]{16}"));
                Assert.assertTrue(event.getInterpreterGeneration().matches("UNKNOWN|[0-9a-f]{16}"));
                String rendered = event.toString();
                Assert.assertFalse(rendered.contains("ticket-secret"));
                Assert.assertFalse(rendered.contains("hospital-secret"));
                Assert.assertFalse(rendered.contains("text/plain"));
            }
        }
        finally {
            close(tunnel);
            LeaseTransferDiagnostics.close(diagnostics);
            LeaseTransferRegistry.setTransfersEnabled(true);
        }
    }

    @Test
    public void terminalLifecycleUsesTheRealDecoratedReaderWriterSeam() throws Exception {
        RecordingSink sink = new RecordingSink();
        MutableClock clock = new MutableClock();
        LeaseTransferDiagnostics.Sink diagnostics =
                LeaseTransferDiagnostics.controlled(sink, 64, clock);
        ProtocolFactory factory = new ProtocolFactory(diagnostics, clock, 1, 10L);
        LeaseTransferConnection connection = connection(factory);
        LeaseTransferRegistry.setTransfersEnabled(true);
        LeaseTransferRegistry.initializeLease(LEASE, true);
        GuacamoleTunnel tunnel = null;
        try {
            tunnel = connection.connect(new GuacamoleClientInformation(),
                    Collections.<String, String>emptyMap());
            MemorySocket raw = factory.lastSocket;
            raw.offer(new GuacamoleInstruction("body", "object", "0", INDEX_MIME, "/"));
            raw.offer(new GuacamoleInstruction("end", "0"));
            GuacamoleReader reader = tunnel.getSocket().getReader();
            Assert.assertEquals("body", reader.readInstruction().getOpcode());
            Assert.assertEquals("end", reader.readInstruction().getOpcode());
            Assert.assertEquals(1, factory.lastProtocol.metadataTerminalCount());
            raw.offer(new GuacamoleInstruction("blob", "0", "aGk="));
            Assert.assertNull(reader.readInstruction());
            LeaseTransferDiagnostics.awaitIdle(diagnostics);
            Assert.assertTrue(sink.hasEventType("CONNECT"));
            Assert.assertTrue(sink.hasEventType("ADMISSION"));
            Assert.assertTrue(sink.hasResult("DROPPED"));
            Assert.assertTrue(sink.hasResult("CREATE"));
            LeaseTransferDiagnostics.Event rejection = sink.firstEventType("REJECTION");
            Assert.assertNotNull(rejection);
            Assert.assertEquals("STARTED", rejection.getAdmissionResult());
            Assert.assertEquals("NOT_ATTEMPTED", rejection.getBridgeResult());
            Assert.assertTrue(rejection.isTerminalHit());
            raw.offer(new GuacamoleInstruction("body", "object", "0", INDEX_MIME, "/"));
            raw.offer(new GuacamoleInstruction("end", "0"));
            Assert.assertEquals("body", reader.readInstruction().getOpcode());
            Assert.assertEquals("end", reader.readInstruction().getOpcode());
            LeaseTransferDiagnostics.awaitIdle(diagnostics);
            Assert.assertTrue(sink.hasResult("CLEAR"));
            clock.advance(11L);
            Assert.assertEquals(0, factory.lastProtocol.metadataTerminalCount());
            LeaseTransferDiagnostics.awaitIdle(diagnostics);
            Assert.assertTrue(sink.hasResult("EXPIRE"));
        }
        finally {
            close(tunnel);
            LeaseTransferDiagnostics.close(diagnostics);
            LeaseTransferRegistry.setTransfersEnabled(true);
        }
    }

    @Test
    public void capacityIsBoundedOnTheRealDecoratedSeam() throws Exception {
        RecordingSink sink = new RecordingSink();
        MutableClock clock = new MutableClock();
        LeaseTransferDiagnostics.Sink diagnostics =
                LeaseTransferDiagnostics.controlled(sink, 4, clock);
        ProtocolFactory factory = new ProtocolFactory(diagnostics, clock, 1, 10L);
        LeaseTransferConnection connection = connection(factory);
        LeaseTransferRegistry.setTransfersEnabled(true);
        LeaseTransferRegistry.initializeLease(LEASE, true);
        GuacamoleTunnel tunnel = null;
        try {
            tunnel = connection.connect(new GuacamoleClientInformation(),
                    Collections.<String, String>emptyMap());
            factory.lastSocket.offer(new GuacamoleInstruction("body", "object", "0",
                    INDEX_MIME, "/"));
            Assert.assertEquals("body", tunnel.getSocket().getReader()
                    .readInstruction().getOpcode());
            tunnel.getSocket().getWriter().writeInstruction(
                    new GuacamoleInstruction("file", "1", "text/plain", "secret.txt"));
            LeaseTransferDiagnostics.awaitIdle(diagnostics);
            Assert.assertEquals(1, sink.countEventType("CAP_REACHED"));
            Assert.assertTrue(sink.events.size() <= 5);
        }
        finally {
            close(tunnel);
            LeaseTransferDiagnostics.close(diagnostics);
            LeaseTransferRegistry.setTransfersEnabled(true);
        }
    }

    @Test
    public void eachProductionConnectGetsDistinctGenerationSummaries() throws Exception {
        RecordingSink sink = new RecordingSink();
        MutableClock clock = new MutableClock();
        LeaseTransferDiagnostics.Sink diagnostics =
                LeaseTransferDiagnostics.controlled(sink, 32, clock);
        ProtocolFactory factory = new ProtocolFactory(diagnostics, clock, 1, 10L);
        LeaseTransferConnection connection = connection(factory);
        LeaseTransferRegistry.setTransfersEnabled(true);
        LeaseTransferRegistry.initializeLease(LEASE, true);
        GuacamoleTunnel first = null;
        GuacamoleTunnel second = null;
        try {
            first = connection.connect(new GuacamoleClientInformation(),
                    Collections.<String, String>emptyMap());
            second = connection.connect(new GuacamoleClientInformation(),
                    Collections.<String, String>emptyMap());
            LeaseTransferDiagnostics.awaitIdle(diagnostics);
            List<LeaseTransferDiagnostics.Event> connects = sink.eventsOfType("CONNECT");
            Assert.assertEquals(2, connects.size());
            Assert.assertNotEquals(connects.get(0).getConnectionGeneration(),
                    connects.get(1).getConnectionGeneration());
            Assert.assertNotEquals(connects.get(0).getProtocolGeneration(),
                    connects.get(1).getProtocolGeneration());
            Assert.assertNotEquals(connects.get(0).getInterpreterGeneration(),
                    connects.get(1).getInterpreterGeneration());
            Assert.assertNotEquals(connects.get(0).getSocketGeneration(),
                    connects.get(1).getSocketGeneration());
        }
        finally {
            close(first);
            close(second);
            LeaseTransferDiagnostics.close(diagnostics);
            LeaseTransferRegistry.setTransfersEnabled(true);
        }
    }

    @Test
    public void auditStartFailureIsDiagnosedWithoutClosingTheTunnel() throws Exception {
        RecordingSink sink = new RecordingSink();
        MutableClock clock = new MutableClock();
        LeaseTransferDiagnostics.Sink diagnostics =
                LeaseTransferDiagnostics.controlled(sink, 32, clock);
        ProtocolFactory factory = new ProtocolFactory(diagnostics, clock, 1, 10L, true);
        LeaseTransferConnection connection = connection(factory);
        LeaseTransferRegistry.setTransfersEnabled(true);
        LeaseTransferRegistry.initializeLease(LEASE, true);
        GuacamoleTunnel tunnel = null;
        try {
            tunnel = connection.connect(new GuacamoleClientInformation(),
                    Collections.<String, String>emptyMap());
            tunnel.getSocket().getWriter().writeInstruction(
                    new GuacamoleInstruction("file", "2", "text/plain", "safe.txt"));
            LeaseTransferDiagnostics.awaitIdle(diagnostics);
            Assert.assertTrue(tunnel.getSocket().isOpen());
            LeaseTransferDiagnostics.Event admission = sink.firstEventType("ADMISSION");
            Assert.assertNotNull(admission);
            Assert.assertEquals("REJECTED", admission.getResult());
            Assert.assertEquals("FAILED", admission.getBridgeResult());
            Assert.assertTrue(sink.hasEventType("ABORT"));
            LeaseTransferDiagnostics.Event rejection = sink.firstEventType("REJECTION");
            Assert.assertNotNull(rejection);
            Assert.assertEquals("file", rejection.getOpcode());
            Assert.assertEquals("REJECTED", rejection.getAdmissionResult());
            Assert.assertEquals("FAILED", rejection.getBridgeResult());
            Assert.assertFalse(rejection.isTerminalHit());
            Assert.assertTrue(rejection.isBrowserAbortQueued());
        }
        finally {
            close(tunnel);
            LeaseTransferDiagnostics.close(diagnostics);
            LeaseTransferRegistry.setTransfersEnabled(true);
        }
    }

    @Test
    public void observerExceptionOnlyRecordsSourceAndLeavesTunnelOpen() throws Exception {
        RecordingSink sink = new RecordingSink();
        MutableClock clock = new MutableClock();
        LeaseTransferDiagnostics.Sink diagnostics =
                LeaseTransferDiagnostics.controlled(sink, 32, clock);
        ProtocolFactory factory = new ProtocolFactory(diagnostics, clock, 8, 100L);
        LeaseTransferConnection connection = connection(factory);
        LeaseTransferRegistry.setTransfersEnabled(true);
        LeaseTransferRegistry.initializeLease(LEASE, true);
        GuacamoleTunnel tunnel = null;
        try {
            tunnel = connection.connect(new GuacamoleClientInformation(),
                    Collections.<String, String>emptyMap());
            try {
                tunnel.getSocket().getWriter().writeInstruction(
                        new GuacamoleInstruction("file", "4", "text/plain", "../bad.txt"));
                Assert.fail("invalid file name should be rejected");
            }
            catch (GuacamoleException expected) {
                // The observer error remains the historical writer exception.
            }
            Assert.assertTrue("observer diagnostics must not close the tunnel",
                    tunnel.getSocket().isOpen());
            LeaseTransferDiagnostics.awaitIdle(diagnostics);
            LeaseTransferDiagnostics.Event disconnect = sink.firstEventType("DISCONNECT");
            Assert.assertNotNull(disconnect);
            Assert.assertEquals("WRITER_ERROR", disconnect.getSource());
        }
        finally {
            close(tunnel);
            LeaseTransferDiagnostics.close(diagnostics);
            LeaseTransferRegistry.setTransfersEnabled(true);
        }
    }

    @Test
    public void terminalCapacityEvictionIsObservableAndBounded() throws Exception {
        RecordingSink sink = new RecordingSink();
        MutableClock clock = new MutableClock();
        LeaseTransferDiagnostics.Sink diagnostics =
                LeaseTransferDiagnostics.controlled(sink, 64, clock);
        ProtocolFactory factory = new ProtocolFactory(diagnostics, clock, 1, 10L);
        LeaseTransferConnection connection = connection(factory);
        LeaseTransferRegistry.setTransfersEnabled(true);
        LeaseTransferRegistry.initializeLease(LEASE, true);
        GuacamoleTunnel tunnel = null;
        try {
            tunnel = connection.connect(new GuacamoleClientInformation(),
                    Collections.<String, String>emptyMap());
            MemorySocket raw = factory.lastSocket;
            GuacamoleReader reader = tunnel.getSocket().getReader();
            raw.offer(new GuacamoleInstruction("body", "object", "0", INDEX_MIME, "/"));
            raw.offer(new GuacamoleInstruction("end", "0"));
            Assert.assertEquals("body", reader.readInstruction().getOpcode());
            Assert.assertEquals("end", reader.readInstruction().getOpcode());
            raw.offer(new GuacamoleInstruction("body", "object", "1", INDEX_MIME, "/"));
            raw.offer(new GuacamoleInstruction("end", "1"));
            Assert.assertEquals("body", reader.readInstruction().getOpcode());
            Assert.assertEquals("end", reader.readInstruction().getOpcode());
            LeaseTransferDiagnostics.awaitIdle(diagnostics);
            Assert.assertTrue(sink.hasResult("EVICT"));
            Assert.assertEquals(1, factory.lastProtocol.metadataTerminalCount());
        }
        finally {
            close(tunnel);
            LeaseTransferDiagnostics.close(diagnostics);
            LeaseTransferRegistry.setTransfersEnabled(true);
        }
    }

    @Test
    public void disconnectSourceClearsActiveMetadataThroughTheDecoratedReader() throws Exception {
        RecordingSink sink = new RecordingSink();
        MutableClock clock = new MutableClock();
        LeaseTransferDiagnostics.Sink diagnostics =
                LeaseTransferDiagnostics.controlled(sink, 128, clock);
        ProtocolFactory factory = new ProtocolFactory(diagnostics, clock, 8, 100L);
        LeaseTransferConnection connection = connection(factory);
        LeaseTransferRegistry.setTransfersEnabled(true);
        LeaseTransferRegistry.initializeLease(LEASE, true);
        GuacamoleTunnel tunnel = null;
        try {
            tunnel = connection.connect(new GuacamoleClientInformation(),
                    Collections.<String, String>emptyMap());
            GuacamoleReader reader = tunnel.getSocket().getReader();
            factory.lastSocket.offer(new GuacamoleInstruction("body", "object", "3",
                    INDEX_MIME, "/"));
            Assert.assertEquals("body", reader.readInstruction().getOpcode());
            factory.lastSocket.offer(new GuacamoleInstruction("disconnect"));
            Assert.assertEquals("disconnect", reader.readInstruction().getOpcode());
            LeaseTransferDiagnostics.awaitIdle(diagnostics);
            LeaseTransferDiagnostics.Event disconnect = sink.firstEventType("DISCONNECT");
            Assert.assertNotNull(disconnect);
            Assert.assertEquals("SERVER_DISCONNECT", disconnect.getSource());
            Assert.assertTrue(sink.hasResult("CLEAR"));
            Assert.assertEquals(0, factory.lastProtocol.metadataStreamCount());
        }
        finally {
            close(tunnel);
            LeaseTransferDiagnostics.close(diagnostics);
            LeaseTransferRegistry.setTransfersEnabled(true);
        }
    }

    @Test
    public void readerEofUsesAnIdempotentCloseSource() throws Exception {
        RecordingSink sink = new RecordingSink();
        MutableClock clock = new MutableClock();
        LeaseTransferDiagnostics.Sink diagnostics =
                LeaseTransferDiagnostics.controlled(sink, 128, clock);
        ProtocolFactory factory = new ProtocolFactory(diagnostics, clock, 8, 100L);
        LeaseTransferConnection connection = connection(factory);
        LeaseTransferRegistry.setTransfersEnabled(true);
        LeaseTransferRegistry.initializeLease(LEASE, true);
        GuacamoleTunnel tunnel = null;
        try {
            tunnel = connection.connect(new GuacamoleClientInformation(),
                    Collections.<String, String>emptyMap());
            factory.lastSocket.close();
            Assert.assertNull(tunnel.getSocket().getReader().readInstruction());
            LeaseTransferDiagnostics.awaitIdle(diagnostics);
            LeaseTransferDiagnostics.Event disconnect = sink.firstEventType("DISCONNECT");
            Assert.assertNotNull(disconnect);
            Assert.assertEquals("READER_EOF", disconnect.getSource());
            tunnel.close();
            LeaseTransferDiagnostics.awaitIdle(diagnostics);
            Assert.assertEquals(1, sink.countEventType("DISCONNECT"));
        }
        finally {
            close(tunnel);
            LeaseTransferDiagnostics.close(diagnostics);
            LeaseTransferRegistry.setTransfersEnabled(true);
        }
    }

    @Test
    public void directionAndStreamScopeKeepUnrelatedAbortOutOfLateRejection() throws Exception {
        RecordingSink sink = new RecordingSink();
        MutableClock clock = new MutableClock();
        LeaseTransferDiagnostics.Sink diagnostics =
                LeaseTransferDiagnostics.controlled(sink, 128, clock);
        ProtocolFactory factory = new ProtocolFactory(diagnostics, clock, 8, 100L);
        LeaseTransferConnection connection = connection(factory);
        LeaseTransferRegistry.setTransfersEnabled(true);
        LeaseTransferRegistry.initializeLease(LEASE, false);
        GuacamoleTunnel tunnel = null;
        try {
            tunnel = connection.connect(new GuacamoleClientInformation(),
                    Collections.<String, String>emptyMap());
            GuacamoleWriter writer = tunnel.getSocket().getWriter();
            GuacamoleReader reader = tunnel.getSocket().getReader();
            writer.writeInstruction(new GuacamoleInstruction(
                    "file", "7", "text/plain", "upload.txt"));
            Assert.assertEquals("ack", reader.readInstruction().getOpcode());
            factory.lastSocket.offer(new GuacamoleInstruction(
                    "body", "object", "8", "text/plain", "download.txt"));
            Assert.assertEquals("end", reader.readInstruction().getOpcode());
            writer.writeInstruction(new GuacamoleInstruction("blob", "7", "aGk="));
            LeaseTransferDiagnostics.awaitIdle(diagnostics);
            LeaseTransferDiagnostics.Event rejection = sink.lastEvent("REJECTION", "UPLOAD", "7");
            Assert.assertNotNull(rejection);
            Assert.assertFalse(rejection.isBrowserAbortQueued());
            Assert.assertTrue(rejection.isTerminalHit());
        }
        finally {
            close(tunnel);
            LeaseTransferDiagnostics.close(diagnostics);
            LeaseTransferRegistry.setTransfersEnabled(true);
        }
    }

    @Test
    public void blockingDiagnosticDelegateCannotHoldProtocolWriter() throws Exception {
        final CountDownLatch entered = new CountDownLatch(1);
        final CountDownLatch release = new CountDownLatch(1);
        LeaseTransferDiagnostics.Sink blocking = new LeaseTransferDiagnostics.Sink() {
            @Override
            public void rejected(LeaseTransferDiagnostics.Event event) {
                awaitRelease();
            }

            @Override
            public void event(LeaseTransferDiagnostics.Event event) {
                entered.countDown();
                awaitRelease();
            }

            private void awaitRelease() {
                try {
                    release.await(5L, TimeUnit.SECONDS);
                }
                catch (InterruptedException ignored) {
                    Thread.currentThread().interrupt();
                }
            }
        };
        MutableClock clock = new MutableClock();
        LeaseTransferDiagnostics.Sink diagnostics =
                LeaseTransferDiagnostics.controlled(blocking, 128, clock);
        ProtocolFactory factory = new ProtocolFactory(diagnostics, clock, 8, 100L);
        LeaseTransferConnection connection = connection(factory);
        LeaseTransferRegistry.setTransfersEnabled(true);
        LeaseTransferRegistry.initializeLease(LEASE, true);
        GuacamoleTunnel tunnel = null;
        try {
            tunnel = connection.connect(new GuacamoleClientInformation(),
                    Collections.<String, String>emptyMap());
            Assert.assertTrue(entered.await(1L, TimeUnit.SECONDS));
            long started = System.nanoTime();
            tunnel.getSocket().getWriter().writeInstruction(new GuacamoleInstruction(
                    "file", "9", "text/plain", "nonblocking.txt"));
            long elapsedMillis = TimeUnit.NANOSECONDS.toMillis(System.nanoTime() - started);
            Assert.assertTrue("diagnostic delegate blocked protocol writer: " + elapsedMillis,
                    elapsedMillis < 500L);
        }
        finally {
            release.countDown();
            close(tunnel);
            LeaseTransferDiagnostics.close(diagnostics);
            LeaseTransferRegistry.setTransfersEnabled(true);
        }
    }

    private static LeaseTransferConnection connection(ProtocolFactory factory) {
        GuacamoleConfiguration configuration = new GuacamoleConfiguration();
        configuration.setProtocol("rdp");
        return new LeaseTransferConnection("connection", "connection", configuration,
                factory::create, factory::open);
    }

    private static void close(GuacamoleTunnel tunnel) throws Exception {
        if (tunnel != null && tunnel.isOpen())
            tunnel.close();
    }

    private static final class ProtocolFactory {
        private final LeaseTransferDiagnostics.Sink diagnostics;
        private final MutableClock clock;
        private final int metadataCapacity;
        private final long ttlNanos;
        private final boolean auditFails;
        private int transferSequence;
        private MemorySocket lastSocket;
        private LeaseTransferProtocol lastProtocol;

        private ProtocolFactory(LeaseTransferDiagnostics.Sink diagnostics,
                MutableClock clock, int metadataCapacity, long ttlNanos) {
            this(diagnostics, clock, metadataCapacity, ttlNanos, false);
        }

        private ProtocolFactory(LeaseTransferDiagnostics.Sink diagnostics,
                MutableClock clock, int metadataCapacity, long ttlNanos, boolean auditFails) {
            this.diagnostics = diagnostics;
            this.clock = clock;
            this.metadataCapacity = metadataCapacity;
            this.ttlNanos = ttlNanos;
            this.auditFails = auditFails;
        }

        private LeaseTransferProtocol create(UUID ignoredSessionId) {
            lastProtocol = new LeaseTransferProtocol(
                    new LeaseDrivePolicy(true, true,
                            LeaseDrivePolicy.DEFAULT_DRIVE_NAME, DRIVE, true),
                    new LeaseTransferEventBridge((context, kind, byteCount, reason) -> {
                        if (auditFails && kind == LeaseTransferEventBridge.EventKind.START)
                            throw new Exception("audit unavailable");
                    }), LEASE, "operator-diagnostic", clock,
                     metadataCapacity, ttlNanos, diagnostics, null, null,
                     () -> UUID.nameUUIDFromBytes(("diagnostic-transfer-"
                             + transferSequence++).getBytes(StandardCharsets.UTF_8)));
            return lastProtocol;
        }

        private GuacamoleSocket open(GuacamoleConfiguration ignoredConfiguration) {
            lastSocket = new MemorySocket(
                    new GuacamoleInstruction("args", GuacamoleProtocolVersion.LATEST.toString()),
                    new GuacamoleInstruction("ready", "guac-connection"));
            return lastSocket;
        }
    }

    private static final class MutableClock implements LongSupplier {
        private long nanos;

        @Override
        public long getAsLong() {
            return nanos;
        }

        private void advance(long amount) {
            nanos += amount;
        }
    }

    private static final class RecordingSink implements LeaseTransferDiagnostics.Sink {
        private final List<LeaseTransferDiagnostics.Event> events =
                Collections.synchronizedList(new ArrayList<LeaseTransferDiagnostics.Event>());

        @Override
        public void rejected(LeaseTransferDiagnostics.Event event) {
            events.add(event);
        }

        @Override
        public void event(LeaseTransferDiagnostics.Event event) {
            events.add(event);
        }

        private boolean hasEventType(String value) {
            synchronized (events) {
                for (LeaseTransferDiagnostics.Event event : events) {
                    if (value.equals(event.getEventType()))
                        return true;
                }
            }
            return false;
        }

        private boolean hasResult(String value) {
            synchronized (events) {
                for (LeaseTransferDiagnostics.Event event : events) {
                    if (value.equals(event.getResult()))
                        return true;
                }
            }
            return false;
        }

        private int countEventType(String value) {
            int count = 0;
            synchronized (events) {
                for (LeaseTransferDiagnostics.Event event : events) {
                    if (value.equals(event.getEventType()))
                        count++;
                }
            }
            return count;
        }

        private LeaseTransferDiagnostics.Event firstEventType(String value) {
            synchronized (events) {
                for (LeaseTransferDiagnostics.Event event : events) {
                    if (value.equals(event.getEventType()))
                        return event;
                }
            }
            return null;
        }

        private LeaseTransferDiagnostics.Event event(String eventType, String direction,
                String stream) {
            synchronized (events) {
                for (LeaseTransferDiagnostics.Event event : events) {
                    if (eventType.equals(event.getEventType())
                            && direction.equals(event.getDirection())
                            && stream.equals(event.getStream()))
                        return event;
                }
            }
            return null;
        }

        private LeaseTransferDiagnostics.Event lastEvent(String eventType, String direction,
                String stream) {
            LeaseTransferDiagnostics.Event match = null;
            synchronized (events) {
                for (LeaseTransferDiagnostics.Event event : events) {
                    if (eventType.equals(event.getEventType())
                            && direction.equals(event.getDirection())
                            && stream.equals(event.getStream()))
                        match = event;
                }
            }
            return match;
        }

        private List<LeaseTransferDiagnostics.Event> eventsOfType(String value) {
            List<LeaseTransferDiagnostics.Event> matches =
                    new ArrayList<LeaseTransferDiagnostics.Event>();
            synchronized (events) {
                for (LeaseTransferDiagnostics.Event event : events) {
                    if (value.equals(event.getEventType()))
                        matches.add(event);
                }
            }
            return matches;
        }
    }

    private static final class MemorySocket implements GuacamoleSocket {
        private final Queue<GuacamoleInstruction> reads =
                new ConcurrentLinkedQueue<GuacamoleInstruction>();
        private final List<GuacamoleInstruction> writes =
                Collections.synchronizedList(new ArrayList<GuacamoleInstruction>());
        private volatile boolean open = true;

        private MemorySocket(GuacamoleInstruction... initialReads) {
            if (initialReads != null)
                for (GuacamoleInstruction instruction : initialReads)
                    reads.offer(instruction);
        }

        private void offer(GuacamoleInstruction instruction) {
            reads.offer(instruction);
        }

        @Override
        public String getProtocol() {
            return "rdp";
        }

        @Override
        public GuacamoleReader getReader() {
            return new GuacamoleReader() {
                @Override
                public boolean available() {
                    return !reads.isEmpty();
                }

                @Override
                public char[] read() throws GuacamoleException {
                    GuacamoleInstruction instruction = readInstruction();
                    return instruction == null ? null : instruction.toString().toCharArray();
                }

                @Override
                public GuacamoleInstruction readInstruction() {
                    return reads.poll();
                }
            };
        }

        @Override
        public GuacamoleWriter getWriter() {
            return new GuacamoleWriter() {
                @Override
                public void write(char[] chars, int offset, int length) {
                }

                @Override
                public void write(char[] chars) {
                }

                @Override
                public void writeInstruction(GuacamoleInstruction instruction) {
                    writes.add(instruction);
                }
            };
        }

        @Override
        public void close() {
            open = false;
        }

        @Override
        public boolean isOpen() {
            return open;
        }
    }
}
