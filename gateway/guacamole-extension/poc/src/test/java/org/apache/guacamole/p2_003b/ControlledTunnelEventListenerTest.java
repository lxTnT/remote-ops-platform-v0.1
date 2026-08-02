/* P2-003B LOCAL POC TESTS ONLY. */
package org.apache.guacamole.p2_003b;

import java.util.ArrayList;
import java.util.HashMap;
import java.util.HashSet;
import java.util.List;
import java.util.Map;
import java.util.Set;
import java.util.UUID;
import org.apache.guacamole.GuacamoleException;
import org.apache.guacamole.io.GuacamoleReader;
import org.apache.guacamole.io.GuacamoleWriter;
import org.apache.guacamole.net.GuacamoleSocket;
import org.apache.guacamole.net.GuacamoleTunnel;
import org.apache.guacamole.net.RequestDetails;
import org.apache.guacamole.net.auth.Credentials;
import org.apache.guacamole.net.event.TunnelCloseEvent;
import org.apache.guacamole.net.event.TunnelConnectEvent;
import org.apache.guacamole.p2_003b.ControlledTunnelEventListener.EventRecord;
import org.apache.guacamole.p2_003b.ControlledTunnelEventListener.EventSink;
import org.junit.Assert;
import org.junit.Test;

public class ControlledTunnelEventListenerTest {

    private static final String LAUNCH = "remote-launch:00000000-0000-4000-8000-000000000001";
    private static final String LEASE = "lease-synthetic-001";
    private static final String CONNECTION = "connection-synthetic-001";
    private static final UUID TUNNEL = UUID.fromString(
            "00000000-0000-4000-8000-000000000002");

    @Test
    public void mapsTunnelUuidAndClaimFieldsForConnectAndClose() throws Exception {
        RecordingSink sink = new RecordingSink();
        ControlledTunnelEventListener listener =
                new ControlledTunnelEventListener(sink);
        Credentials credentials = credentials();
        FakeTunnel tunnel = new FakeTunnel(TUNNEL);

        listener.handleEvent(new TunnelConnectEvent(null, credentials, tunnel));
        listener.handleEvent(new TunnelCloseEvent(null, credentials, tunnel));

        Assert.assertEquals(2, sink.events.size());
        EventRecord connect = sink.events.get(0);
        Assert.assertEquals("connect", connect.getType());
        Assert.assertEquals(TUNNEL, connect.getTunnelUuid());
        Assert.assertEquals(CONNECTION, connect.getConnectionId());
        Assert.assertEquals(LAUNCH, connect.getLaunchReference());
        Assert.assertEquals(LEASE, connect.getLeaseId());
        Assert.assertNull(connect.getReason());

        EventRecord disconnect = sink.events.get(1);
        Assert.assertEquals("disconnect", disconnect.getType());
        Assert.assertEquals(TUNNEL, disconnect.getTunnelUuid());
        Assert.assertNull(disconnect.getReason());
    }

    @Test
    public void aCallerProvidedReasonIsOnlyAnOptionalFallback() throws Exception {
        RecordingSink sink = new RecordingSink();
        Map<String, String> values = baseValues();
        values.put(ControlledTunnelEventListener.DISCONNECT_REASON,
                "synthetic-client-close");

        new ControlledTunnelEventListener(sink).handleEvent(
                new TunnelCloseEvent(null, credentialsWithValues(values),
                        new FakeTunnel(TUNNEL)));

        Assert.assertEquals("synthetic-client-close",
                sink.events.get(0).getReason());
    }

    @Test
    public void duplicateAndListenerRestartDependOnSinkIdempotency() throws Exception {
        RecordingSink sink = new RecordingSink();
        TunnelConnectEvent event = new TunnelConnectEvent(null,
                credentials(), new FakeTunnel(TUNNEL));

        new ControlledTunnelEventListener(sink).handleEvent(event);
        // A new listener instance represents an extension restart. It has no
        // durable state of its own, so the shared sink must deduplicate.
        new ControlledTunnelEventListener(sink).handleEvent(event);

        Assert.assertEquals(1, sink.events.size());
        Assert.assertEquals(2, sink.attempts);
    }

    @Test
    public void sinkFailureIsReportedAsGuacamoleException() {
        EventSink failingSink = new EventSink() {
            @Override
            public void send(EventRecord event) throws Exception {
                throw new IllegalStateException("synthetic send failure");
            }
        };

        try {
            new ControlledTunnelEventListener(failingSink).handleEvent(
                    new TunnelConnectEvent(null, credentials(),
                        new FakeTunnel(TUNNEL)));
            Assert.fail("expected GuacamoleException");
        }
        catch (GuacamoleException expected) {
            Assert.assertTrue(expected.getMessage().contains("event sink"));
        }
    }

    @Test
    public void missingClaimOrTunnelUuidFailsClosed() {
        try {
            new ControlledTunnelEventListener(new RecordingSink()).handleEvent(
                    new TunnelConnectEvent(null, null,
                            new FakeTunnel(TUNNEL)));
            Assert.fail("expected GuacamoleException");
        }
        catch (GuacamoleException expected) {
            Assert.assertTrue(expected.getMessage().contains("credentials"));
        }
    }

    private static Map<String, String> baseValues() {
        Map<String, String> values = new HashMap<String, String>();
        values.put(ControlledClaimAuthenticationProvider.LAUNCH_REFERENCE, LAUNCH);
        values.put(ControlledClaimAuthenticationProvider.LEASE_ID, LEASE);
        values.put(ControlledClaimAuthenticationProvider.CONNECTION_ID,
                CONNECTION);
        return values;
    }

    private static Credentials credentials() {
        return credentialsWithValues(baseValues());
    }

    private static Credentials credentialsWithValues(final Map<String, String> values) {
        return new Credentials("synthetic-poc-user", null,
                (RequestDetails) null) {
            @Override
            public String getParameter(String name) {
                return values.get(name);
            }
        };
    }

    private static final class RecordingSink implements EventSink {

        private final List<EventRecord> events = new ArrayList<EventRecord>();
        private final Set<String> keys = new HashSet<String>();
        private int attempts;

        @Override
        public void send(EventRecord event) {
            attempts++;
            if (keys.add(event.getEventKey()))
                events.add(event);
        }
    }

    private static final class FakeTunnel implements GuacamoleTunnel {

        private final UUID uuid;

        private FakeTunnel(UUID uuid) {
            this.uuid = uuid;
        }

        @Override
        public GuacamoleReader acquireReader() {
            return null;
        }

        @Override
        public void releaseReader() {
        }

        @Override
        public boolean hasQueuedReaderThreads() {
            return false;
        }

        @Override
        public GuacamoleWriter acquireWriter() {
            return null;
        }

        @Override
        public void releaseWriter() {
        }

        @Override
        public boolean hasQueuedWriterThreads() {
            return false;
        }

        @Override
        public UUID getUUID() {
            return uuid;
        }

        @Override
        public GuacamoleSocket getSocket() {
            return null;
        }

        @Override
        public void close() throws GuacamoleException {
        }

        @Override
        public boolean isOpen() {
            return true;
        }
    }

}
