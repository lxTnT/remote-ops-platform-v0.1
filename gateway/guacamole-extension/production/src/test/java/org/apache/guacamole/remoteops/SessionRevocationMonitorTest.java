package org.apache.guacamole.remoteops;

import java.time.Instant;
import java.util.UUID;
import org.junit.Assert;
import org.junit.Test;

public final class SessionRevocationMonitorTest {

    @Test
    public void activeSessionRemainsOpen() {
        FakeGateway gateway = new FakeGateway("ACTIVE");
        FakeTunnel tunnel = new FakeTunnel();

        boolean closed = new SessionRevocationMonitor().checkOnce(
                gateway, "ticket-redacted", "session-redacted", tunnel);

        Assert.assertFalse(closed);
        Assert.assertFalse(tunnel.closed);
    }

    @Test
    public void revokedAndExpiredSessionsAreClosed() {
        for (String status : new String[] {"REVOKED", "EXPIRED"}) {
            FakeTunnel tunnel = new FakeTunnel();
            boolean closed = new SessionRevocationMonitor().checkOnce(
                    new FakeGateway(status), "ticket-redacted", "session-redacted", tunnel);
            Assert.assertTrue(closed);
            Assert.assertTrue(tunnel.closed);
        }
    }

    @Test
    public void statusFailureDoesNotInventAClosedSession() {
        FakeTunnel tunnel = new FakeTunnel();
        boolean closed = new SessionRevocationMonitor().checkOnce(
                new FailingGateway(), "ticket-redacted", "session-redacted", tunnel);

        Assert.assertFalse(closed);
        Assert.assertFalse(tunnel.closed);
    }

    @Test
    public void scopedSessionClosesWhenGatewayCannotProveActiveAuthorization() {
        FakeTunnel tunnel = new FakeTunnel();
        boolean closed = new SessionRevocationMonitor(true).checkOnce(
                new FailingGateway(), "ticket-redacted", "session-redacted", tunnel);
        Assert.assertTrue(closed);
        Assert.assertTrue(tunnel.closed);
    }

    @Test
    public void closeFailureDoesNotInventAClosedSession() {
        boolean closed = new SessionRevocationMonitor().checkOnce(
                new FakeGateway("REVOKED"),
                "ticket-redacted",
                "session-redacted",
                new SessionRevocationMonitor.TunnelControl() {
                    @Override
                    public void close() throws Exception {
                        throw new Exception("synthetic close failure");
                    }
                });

        Assert.assertFalse(closed);
    }

    private static final class FakeTunnel implements SessionRevocationMonitor.TunnelControl {
        private boolean closed;

        @Override
        public void close() {
            closed = true;
        }
    }

    private static class FakeGateway implements ExtensionGateway {
        private final String status;

        private FakeGateway(String status) {
            this.status = status;
        }

        @Override
        public String sessionStatus(String ticket, String browserSession) throws Exception {
            return status;
        }

        @Override
        public RedeemResult redeem(String ticket, String browserSession, String catalogDigest) {
            return new RedeemResult(
                    "connection-redacted", UUID.randomUUID(), "launch-redacted",
                    "INITIAL_REDEEM", Instant.now().plusSeconds(60));
        }

        @Override
        public void sendEvent(
                String ticket,
                String browserSession,
                String eventType,
                UUID guacamoleSessionId,
                String disconnectReason) {
        }
    }

    private static final class FailingGateway extends FakeGateway {
        private FailingGateway() {
            super("ACTIVE");
        }

        @Override
        public String sessionStatus(String ticket, String browserSession) throws Exception {
            throw new Exception("synthetic status failure");
        }
    }
}
