package org.apache.guacamole.remoteops;

import static org.junit.Assert.*;

import java.io.ByteArrayInputStream;
import java.io.InputStreamReader;
import java.io.OutputStreamWriter;
import java.lang.reflect.Proxy;
import java.net.InetAddress;
import java.net.ServerSocket;
import java.net.Socket;
import java.nio.charset.StandardCharsets;
import java.time.Instant;
import java.util.Arrays;
import java.util.Collections;
import java.util.HashMap;
import java.util.List;
import java.util.Map;
import java.util.UUID;
import java.util.concurrent.BlockingQueue;
import java.util.concurrent.CountDownLatch;
import java.util.concurrent.ExecutorService;
import java.util.concurrent.Executors;
import java.util.concurrent.LinkedBlockingQueue;
import java.util.concurrent.TimeUnit;
import java.util.concurrent.atomic.AtomicInteger;
import java.util.concurrent.atomic.AtomicLong;
import javax.servlet.http.Cookie;
import javax.servlet.http.HttpServletRequest;
import org.apache.guacamole.GuacamoleException;
import org.apache.guacamole.io.GuacamoleReader;
import org.apache.guacamole.io.GuacamoleWriter;
import org.apache.guacamole.io.ReaderGuacamoleReader;
import org.apache.guacamole.io.WriterGuacamoleWriter;
import org.apache.guacamole.net.DelegatingGuacamoleTunnel;
import org.apache.guacamole.net.GuacamoleTunnel;
import org.apache.guacamole.net.RequestDetails;
import org.apache.guacamole.net.SimpleGuacamoleTunnel;
import org.apache.guacamole.net.auth.Credentials;
import org.apache.guacamole.net.auth.UserContext;
import org.apache.guacamole.net.event.TunnelCloseEvent;
import org.apache.guacamole.net.event.TunnelConnectEvent;
import org.apache.guacamole.protocol.GuacamoleClientInformation;
import org.apache.guacamole.protocol.GuacamoleConfiguration;
import org.apache.guacamole.protocol.GuacamoleInstruction;
import org.apache.guacamole.protocol.GuacamoleStatus;
import org.apache.guacamole.protocol.ConfiguredGuacamoleSocket;
import org.junit.Test;

public class CollaborationRuntimeTest {

    private static final String EXISTING_DESKTOP = "$existing-connection";
    private static final CollaborationWire.Authorization VALID =
            new CollaborationWire.Authorization(true, true, 10000, 10000);
    private static final CollaborationWire.Authorization DENIED =
            new CollaborationWire.Authorization(false, false, 0, 0);
    private static final CookieClaims COOKIES = CookieClaims.fromCookies(
            Arrays.asList(new Cookie("ticket", "synthetic"), new Cookie("session", "synthetic")),
            "ticket", "session");

    @Test(timeout = 20000)
    public void existingDesktopRemainsAnchoredAcrossTransferAndExactStop() throws Exception {
        exerciseExactStop(false);
    }

    @Test(timeout = 90000)
    public void delayedRetirementRequiresPositiveEvidenceAfterAlert() throws Exception {
        exerciseExactStop(true);
    }

    private void exerciseExactStop(boolean delayed) throws Exception {
        TestGateway gateway = new TestGateway();
        CollaborationRuntime runtime = CollaborationRuntime.INSTANCE;
        CollaborationRuntime.Original original = runtime.reserveOriginal(
                gateway.original, gateway, COOKIES);
        ProductionTunnelEventListener listener = new ProductionTunnelEventListener(
                gateway, "ticket", "session");
        Credentials credentials = credentials();
        try (GuacdFixture guacd = new GuacdFixture()) {
            ConfiguredGuacamoleSocket first = original.open(guacd.configuration(),
                    new GuacamoleClientInformation());
            GuacamoleTunnel originalTunnel = new DelegatingGuacamoleTunnel(
                    new SimpleGuacamoleTunnel(first) {
                        @Override
                        public UUID getUUID() {
                            return gateway.original;
                        }
                    });
            Connected primary = guacd.nextConnection();
            assertEquals("rdp", primary.selected);

            gateway.command = gateway.command("prepare", 0, null, Arrays.asList(), VALID);
            listener.handleEvent(new TunnelConnectEvent(null, credentials, originalTunnel));
            Connected anchor = guacd.nextConnection();
            assertEquals(EXISTING_DESKTOP, anchor.selected);
            assertEquals(Arrays.asList("true", "true", "false"), anchor.parameters);
            assertEquals("sync", anchor.nextInput().getOpcode());
            gateway.witness("promoted", gateway.anchor, gateway.command.commandId);
            gateway.command = gateway.command("none", 0, null, Arrays.asList(), VALID);

            CollaborationWire.Grant observerGrant = gateway.grant(0, false);
            CollaborationRuntime.ParticipantTunnel observer = runtime.openParticipant(
                    observerGrant, COOKIES, new GuacamoleClientInformation());
            Connected observerSocket = guacd.nextConnection();
            GuacamoleTunnel wrappedObserver = new DelegatingGuacamoleTunnel(observer);
            listener.handleEvent(new TunnelConnectEvent(null, credentials, wrappedObserver));
            assertDisplayOnly(observer);
            assertEquals(EXISTING_DESKTOP, observerSocket.selected);
            assertEquals(Arrays.asList("true", "true", "false"), observerSocket.parameters);
            writeInput(observer);
            assertEquals("sync", observerSocket.nextInput().getOpcode());
            assertThrows(GuacamoleException.class, () -> runtime.openParticipant(observerGrant,
                    COOKIES, new GuacamoleClientInformation()));

            gateway.command = gateway.command("control", 0, null,
                    Arrays.asList(gateway.original), VALID);
            gateway.witness("closed", gateway.original, gateway.command.commandId);
            assertTrue(primary.closed.await(5, TimeUnit.SECONDS));
            listener.handleEvent(new TunnelCloseEvent(null, credentials, originalTunnel));
            assertFalse(anchor.closed.await(50, TimeUnit.MILLISECONDS));

            gateway.command = gateway.command("none", 1, null, Arrays.asList(), VALID);
            CollaborationWire.Grant writerGrant = gateway.grant(1, true);
            CollaborationRuntime.ParticipantTunnel writer = runtime.openParticipant(
                    writerGrant, COOKIES, new GuacamoleClientInformation());
            Connected writerSocket = guacd.nextConnection();
            GuacamoleTunnel wrappedWriter = new DelegatingGuacamoleTunnel(writer);
            listener.handleEvent(new TunnelConnectEvent(null, credentials, wrappedWriter));
            GuacamoleWriter joiningWriter = writer.getSocket().getWriter();
            joiningWriter.writeInstruction(new GuacamoleInstruction("key", "65", "1"));
            assertDisplayOnly(writer);
            assertEquals(EXISTING_DESKTOP, writerSocket.selected);
            assertEquals(Arrays.asList("false", "false", "false"), writerSocket.parameters);
            writeInput(writer);
            assertEquals("key", writerSocket.nextInput().getOpcode());
            assertEquals("mouse", writerSocket.nextInput().getOpcode());
            assertEquals("clipboard", writerSocket.nextInput().getOpcode());
            assertEquals("sync", writerSocket.nextInput().getOpcode());

            UUID pending = UUID.randomUUID();
            UUID stop = UUID.randomUUID();
            guacd.retirementReply = new GuacamoleInstruction("args", "still-registered");
            gateway.command = gateway.command("stop", 1, stop,
                    Arrays.asList(gateway.anchor, observerGrant.reservationId,
                            writerGrant.reservationId, pending), DENIED);
            UUID commandId = gateway.command.commandId;
            CollaborationWire.Receipt absent = gateway.witness("never_opened", pending, commandId);
            assertEquals(stop, absent.stopGeneration);
            assertTrue(anchor.closed.await(5, TimeUnit.SECONDS));
            assertTrue(observerSocket.closed.await(5, TimeUnit.SECONDS));
            assertTrue(writerSocket.closed.await(5, TimeUnit.SECONDS));
            assertEquals(EXISTING_DESKTOP, guacd.observedSelections.poll(5, TimeUnit.SECONDS));
            assertFalse(gateway.receipts.stream().anyMatch(receipt ->
                    "desktop_retired".equals(receipt.kind)));
            if (delayed) {
                guacd.retirementReply = new GuacamoleInstruction("error", "Unknown", "512");
                long alert = System.nanoTime() + TimeUnit.SECONDS.toNanos(30);
                while (System.nanoTime() < alert) {
                    assertEquals(EXISTING_DESKTOP, guacd.observedSelections.poll(36, TimeUnit.SECONDS));
                    assertFalse(gateway.receipts.stream().anyMatch(receipt ->
                            "desktop_retired".equals(receipt.kind)));
                }
            }
            guacd.retirementReply = new GuacamoleInstruction("error", "Not found",
                    Integer.toString(GuacamoleStatus.RESOURCE_NOT_FOUND.getGuacamoleStatusCode()));
            assertEquals(EXISTING_DESKTOP, guacd.observedSelections.poll(delayed ? 36 : 5, TimeUnit.SECONDS));
            CollaborationWire.Receipt retired = gateway.witness("desktop_retired", gateway.original,
                    commandId);
            assertEquals(stop, retired.stopGeneration);
            assertTrue(guacd.observationUnexpectedInstructions.isEmpty());
            listener.handleEvent(new TunnelCloseEvent(null, credentials, wrappedObserver));
            listener.handleEvent(new TunnelCloseEvent(null, credentials, wrappedWriter));
            assertEquals("connect", gateway.legacyEvents.poll());
            assertTrue(gateway.legacyEvents.isEmpty());
        }
        finally {
            original.close();
            gateway.command = gateway.command("finished", 1, null, Arrays.asList(), DENIED);
        }
    }

    @Test(timeout = 18000)
    public void anchorAloneCannotKeepGuestActiveAndOwnerMustReturnWithinGrace() throws Exception {
        TestGateway gateway = new TestGateway();
        AtomicLong clock = new AtomicLong();
        CollaborationRuntime runtime = new CollaborationRuntime(clock::get);
        CollaborationRuntime.Original original = runtime.reserveOriginal(
                gateway.original, gateway, COOKIES);
        try (GuacdFixture guacd = new GuacdFixture()) {
            original.open(guacd.configuration(), new GuacamoleClientInformation());
            guacd.nextConnection();
            gateway.command = gateway.command("prepare", 1, null, Arrays.asList(), VALID);
            original.connected();
            Connected anchor = guacd.nextConnection();
            gateway.witness("promoted", gateway.anchor, gateway.command.commandId);
            gateway.command = gateway.command("none", 1, null, Arrays.asList(), VALID);
            CollaborationRuntime.ParticipantTunnel guest = runtime.openParticipant(
                    gateway.grant(1, false, true), COOKIES, new GuacamoleClientInformation());
            Connected guestPeer = guacd.nextConnection();
            assertDisplayOnly(guest);
            assertTrue(gateway.bothPresent.await(4, TimeUnit.SECONDS));
            original.close();
            assertTrue(guestPeer.closed.await(2, TimeUnit.SECONDS));
            assertFalse(runtime.owns(gateway.grant(1, false, true)));
            assertEquals(1, anchor.closed.getCount());
            clock.addAndGet(TimeUnit.SECONDS.toNanos(119));
            assertTrue(gateway.ownerGrace.await(4, TimeUnit.SECONDS));
            CollaborationRuntime.ParticipantTunnel owner = runtime.openParticipant(
                    gateway.grant(1, true), COOKIES, new GuacamoleClientInformation());
            guacd.nextConnection();
            assertFalse(runtime.owns(gateway.grant(1, false, true)));
            assertDisplayOnly(owner);
            clock.addAndGet(TimeUnit.MINUTES.toNanos(3));
            assertTrue(runtime.owns(gateway.grant(1, false, true)));
            owner.close();
            clock.addAndGet(TimeUnit.MINUTES.toNanos(2));
            assertFalse(runtime.owns(gateway.grant(1, true)));
            assertTrue(anchor.closed.await(2, TimeUnit.SECONDS));
            assertTrue(gateway.ownerTimeout.await(5, TimeUnit.SECONDS));
            assertFalse(gateway.receipts.stream().anyMatch(receipt ->
                    "desktop_retired".equals(receipt.kind)));
        }
        finally {
            gateway.command = gateway.command("finished", 1, null, Arrays.asList(), DENIED);
            original.close();
        }
    }

    @Test(timeout = 10000)
    public void originalCloseWinsOverPreparedAnchor() throws Exception {
        TestGateway gateway = new TestGateway();
        CollaborationRuntime.Original original = CollaborationRuntime.INSTANCE.reserveOriginal(
                gateway.original, gateway, COOKIES);
        try (GuacdFixture guacd = new GuacdFixture()) {
            original.open(guacd.configuration(), new GuacamoleClientInformation());
            Connected primary = guacd.nextConnection();
            assertTrue(original.beginClosing());
            gateway.command = gateway.command("prepare", 0, null, Arrays.asList(), VALID);
            original.close();
            gateway.witness("original_closed", gateway.original, gateway.command.commandId);
            assertTrue(primary.closed.await(5, TimeUnit.SECONDS));
            assertNull(guacd.connections.poll(100, TimeUnit.MILLISECONDS));
            assertFalse(original.isPromoted());
        }
        finally {
            gateway.command = gateway.command("finished", 0, null, Arrays.asList(), DENIED);
        }
    }

    @Test(timeout = 12000)
    public void shortGuestAuthorizationLeavesOwnerAndAnchorAlive() throws Exception {
        TestGateway gateway = new TestGateway();
        CollaborationRuntime runtime = CollaborationRuntime.INSTANCE;
        CollaborationRuntime.Original original = runtime.reserveOriginal(gateway.original,
                gateway, COOKIES);
        try (GuacdFixture guacd = new GuacdFixture()) {
            original.open(guacd.configuration(), new GuacamoleClientInformation());
            Connected primary = guacd.nextConnection();
            gateway.command = gateway.command("prepare", 0, null, Arrays.asList(), VALID);
            original.connected();
            Connected anchor = guacd.nextConnection();
            gateway.witness("promoted", gateway.anchor, gateway.command.commandId);
            gateway.command = gateway.command("none", 0, null, Arrays.asList(), VALID);

            CollaborationRuntime.ParticipantTunnel guest = runtime.openParticipant(
                    gateway.grant(0, false), COOKIES, new GuacamoleClientInformation());
            Connected guestSocket = guacd.nextConnection();
            assertDisplayOnly(guest);
            gateway.command = gateway.command("none", 0, null, Arrays.asList(),
                    new CollaborationWire.Authorization(true, true, 10000, 100));
            assertTrue("short guest authorization should close only its exact socket",
                    guestSocket.closed.await(4, TimeUnit.SECONDS));
            assertEquals(1, primary.closed.getCount());
            assertEquals(1, anchor.closed.getCount());

            gateway.command = gateway.command("none", 0, null, Arrays.asList(), DENIED);
            assertTrue(primary.closed.await(4, TimeUnit.SECONDS));
            assertTrue(anchor.closed.await(4, TimeUnit.SECONDS));
        }
        finally {
            original.close();
            gateway.command = gateway.command("finished", 0, null, Arrays.asList(), DENIED);
        }
    }

    @Test(timeout = 15000)
    public void stalledAnchorAllowsAuthorizationRefreshAndStopsWithoutAFrame() throws Exception {
        TestGateway gateway = new TestGateway();
        CollaborationRuntime.Original original = CollaborationRuntime.INSTANCE.reserveOriginal(
                gateway.original, gateway, COOKIES);
        try (GuacdFixture guacd = new GuacdFixture()) {
            guacd.holdJoinedFrames = true;
            original.open(guacd.configuration(), new GuacamoleClientInformation());
            Connected primary = guacd.nextConnection();
            gateway.command = gateway.command("prepare", 0, null, Arrays.asList(),
                    new CollaborationWire.Authorization(true, true, 3500, 3500));
            original.connected();
            Connected anchor = guacd.nextConnection();
            assertEquals(EXISTING_DESKTOP, anchor.selected);
            assertEquals("nop", anchor.nextInput().getOpcode());
            long waitUntil = System.nanoTime() + TimeUnit.SECONDS.toNanos(4);
            while (gateway.polls.get() < 3 && System.nanoTime() < waitUntil)
                Thread.sleep(20);
            assertTrue("authorization must refresh more than once before the first frame",
                    gateway.polls.get() >= 3);
            assertEquals(1, primary.closed.getCount());
            assertEquals(1, anchor.closed.getCount());
            assertFalse("READY without a display frame cannot promote", original.isPromoted());
            assertNull("the pending reservation must not be opened again",
                    guacd.connections.poll());

            UUID stop = UUID.randomUUID();
            gateway.command = gateway.command("stop", 0, stop,
                    Arrays.asList(gateway.original, gateway.anchor), DENIED);
            assertTrue(anchor.closed.await(4, TimeUnit.SECONDS));
            assertTrue(primary.closed.await(4, TimeUnit.SECONDS));
            CollaborationWire.Receipt receipt = gateway.witness("closed", gateway.anchor,
                    gateway.command.commandId);
            assertEquals(stop, receipt.stopGeneration);
            assertFalse(original.isPromoted());
        }
        finally {
            original.close();
            gateway.command = gateway.command("finished", 0, null, Arrays.asList(), DENIED);
        }
    }

    @Test(timeout = 15000)
    public void originalCloseAfterFirstFrameWaitsForExactPromotionAcknowledgement() throws Exception {
        TestGateway gateway = new TestGateway();
        gateway.losePromotionAcknowledgement = true;
        gateway.resumeAfterFirstPoll = new CountDownLatch(1);
        CollaborationRuntime.Original original = CollaborationRuntime.INSTANCE.reserveOriginal(
                gateway.original, gateway, COOKIES);
        ProductionTunnelEventListener listener = new ProductionTunnelEventListener(
                gateway, "ticket", "session");
        Credentials credentials = credentials();
        try (GuacdFixture guacd = new GuacdFixture()) {
            guacd.holdJoinedFrames = true;
            ConfiguredGuacamoleSocket raw = original.open(guacd.configuration(),
                    new GuacamoleClientInformation());
            GuacamoleTunnel tunnel = new DelegatingGuacamoleTunnel(new SimpleGuacamoleTunnel(raw) {
                @Override
                public UUID getUUID() {
                    return gateway.original;
                }
            });
            Connected primary = guacd.nextConnection();
            CollaborationWire.Command prepare = gateway.command("prepare", 0, null,
                    Arrays.asList(), VALID);
            gateway.command = prepare;
            listener.handleEvent(new TunnelConnectEvent(null, credentials, tunnel));
            Connected anchor = guacd.nextConnection();
            anchor.writer.writeInstruction(new GuacamoleInstruction("sync", "800"));
            long waitUntil = System.nanoTime() + TimeUnit.SECONDS.toNanos(3);
            while (!original.isPromoted() && System.nanoTime() < waitUntil)
                Thread.sleep(20);
            assertTrue("the first frame must win the local ordering", original.isPromoted());
            listener.handleEvent(new TunnelCloseEvent(null, credentials, tunnel));
            assertTrue(primary.closed.await(3, TimeUnit.SECONDS));
            assertEquals(1, anchor.closed.getCount());
            assertTrue(gateway.promotionOrder.isEmpty());

            gateway.resumeAfterFirstPoll.countDown();
            assertEquals("committed-reply-lost", gateway.promotionOrder.poll(4, TimeUnit.SECONDS));
            assertEquals("promotion-acknowledged", gateway.promotionOrder.poll(4, TimeUnit.SECONDS));
            assertEquals("original-closed", gateway.promotionOrder.poll(4, TimeUnit.SECONDS));
            CollaborationWire.Receipt promoted = gateway.witness("promoted", gateway.anchor,
                    prepare.commandId);
            assertEquals(prepare.epoch, promoted.epoch);
            assertEquals("connect", gateway.legacyEvents.poll());
            assertTrue("v1 close must never resume after the local first frame wins",
                    gateway.legacyEvents.isEmpty());
        }
        finally {
            gateway.resumeAfterFirstPoll.countDown();
            original.close();
            gateway.command = gateway.command("finished", 0, null, Arrays.asList(), DENIED);
        }
    }

    @Test(timeout = 10000)
    public void everyOpenUsesFreshHostAndNeverRetriesTheCatalogOnResolutionFailure() throws Exception {
        TestGateway gateway = new TestGateway();
        gateway.normalRedeem = new RedeemResult("ordinary", UUID.randomUUID(), "normal-launch",
                "RECONNECT", Instant.now().plusSeconds(30));
        try (GuacdFixture guacd = new GuacdFixture()) {
            guacd.captureAddress = true;
            GuacamoleConfiguration settings = guacd.configuration();
            String text = "connection.ordinary.protocol=rdp\n"
                    + "connection.ordinary.parameter.guacd-host="
                    + settings.getParameter("guacd-host") + "\n"
                    + "connection.ordinary.parameter.guacd-port="
                    + settings.getParameter("guacd-port") + "\n"
                    + "connection.ordinary.parameter.hostname=old.invalid\n"
                    + "connection.ordinary.parameter.username=operator\n"
                    + "connection.ordinary.parameter.port=3390\n"
                    + "connection.ordinary.parameter.security=nla\n";
            ConnectionCatalog catalog = ConnectionCatalog.from(new ByteArrayInputStream(
                    text.getBytes(StandardCharsets.UTF_8)));
            ProductionAuthenticationProvider provider = new ProductionAuthenticationProvider(
                    gateway, catalog, "ticket", "session", false);
            UserContext user = provider.getUserContext(provider.authenticateUser(credentials()));
            org.apache.guacamole.net.auth.Connection connection =
                    user.getConnectionDirectory().get("ordinary");
            for (String host : new String[]{"172.22.41.11", "172.22.41.53", ""}) {
                gateway.address = host;
                GuacamoleTunnel tunnel = connection.connect(new GuacamoleClientInformation(),
                        Collections.singletonMap("hostname", "untrusted.invalid"));
                Connected peer = guacd.nextConnection();
                try {
                    assertEquals("rdp", peer.selected);
                    assertEquals(Arrays.asList(host.isEmpty() ? "old.invalid" : host,
                            "3390", "operator", "nla"), peer.parameters);
                }
                finally {
                    tunnel.close();
                }
                assertTrue(peer.closed.await(2, TimeUnit.SECONDS));
            }
            gateway.address = null;
            assertThrows(GuacamoleException.class, () -> connection.connect(
                    new GuacamoleClientInformation(), Collections.emptyMap()));
            assertEquals(4, gateway.addressReads.get());
            assertEquals(3, guacd.accepted.get());
        }
    }

    @Test(timeout = 10000)
    public void missingAddressConfirmsNeverOpenedForTrackedOwner() throws Exception {
        TestGateway gateway = new TestGateway();
        LeaseDrivePolicy policy = new LeaseDrivePolicy(false, false,
                LeaseDrivePolicy.DEFAULT_DRIVE_NAME, null, true);
        gateway.normalRedeem = new RedeemResult("ordinary", UUID.randomUUID(), "normal-launch",
                "INITIAL_REDEEM", Instant.now().plusSeconds(30), policy, true, true);
        gateway.address = null;
        gateway.command = new CollaborationWire.Command(
                null, null, null, null, 0, "none", null, DENIED, Collections.emptyList());
        try (GuacdFixture guacd = new GuacdFixture()) {
            GuacamoleConfiguration settings = guacd.configuration();
            String text = "connection.ordinary.protocol=rdp\n"
                    + "connection.ordinary.parameter.guacd-host="
                    + settings.getParameter("guacd-host") + "\n"
                    + "connection.ordinary.parameter.guacd-port="
                    + settings.getParameter("guacd-port") + "\n"
                    + "connection.ordinary.parameter.hostname=old.invalid\n";
            ConnectionCatalog catalog = ConnectionCatalog.from(new ByteArrayInputStream(
                    text.getBytes(StandardCharsets.UTF_8)));
            ProductionAuthenticationProvider provider = new ProductionAuthenticationProvider(
                    gateway, catalog, "ticket", "session", true);
            UserContext user = provider.getUserContext(provider.authenticateUser(credentials()));
            assertThrows(GuacamoleException.class, () -> user.getConnectionDirectory()
                    .get("ordinary").connect(new GuacamoleClientInformation(), Collections.emptyMap()));
            assertEquals("ordinary-end", gateway.terminalOrder.poll(3, TimeUnit.SECONDS));
            assertEquals("never_opened", gateway.closedProof);
            assertEquals(1, gateway.addressReads.get());
            assertEquals(0, guacd.accepted.get());
        }
    }

    @Test(timeout = 10000)
    public void unrelatedLegacyReconnectDoesNotTouchCollaborationEndpoints() throws Exception {
        TestGateway gateway = new TestGateway();
        gateway.normalRedeem = new RedeemResult("ordinary", UUID.randomUUID(), "normal-launch",
                "RECONNECT", Instant.now().plusSeconds(30));
        try (GuacdFixture guacd = new GuacdFixture()) {
            GuacamoleConfiguration settings = guacd.configuration();
            String catalogText = "connection.ordinary.protocol=rdp\n"
                    + "connection.ordinary.parameter.guacd-host="
                    + settings.getParameter("guacd-host") + "\n"
                    + "connection.ordinary.parameter.guacd-port="
                    + settings.getParameter("guacd-port") + "\n";
            ConnectionCatalog catalog = ConnectionCatalog.from(new ByteArrayInputStream(
                    catalogText.getBytes(StandardCharsets.UTF_8)));
            ProductionAuthenticationProvider provider = new ProductionAuthenticationProvider(
                    gateway, catalog, "ticket", "session", true);
            UserContext user = provider.getUserContext(provider.authenticateUser(credentials()));
            assertNotNull(user);
            GuacamoleTunnel tunnel = user.getConnectionDirectory().get("ordinary").connect(
                    new GuacamoleClientInformation(), Collections.emptyMap());
            Connected original = guacd.nextConnection();
            try {
                assertEquals("rdp", original.selected);
                assertNull(runtimeOriginal(tunnel));
            }
            finally {
                tunnel.close();
            }
            assertTrue(original.closed.await(4, TimeUnit.SECONDS));
        }
    }

    @Test(timeout = 10000)
    public void optedInLegacyCloseWaitsForItsPhysicalWitness() throws Exception {
        TestGateway gateway = new TestGateway();
        CollaborationRuntime.Original original = CollaborationRuntime.INSTANCE.reserveOriginal(
                gateway.original, gateway, COOKIES);
        ProductionTunnelEventListener listener = new ProductionTunnelEventListener(
                gateway, "ticket", "session");
        Credentials credentials = credentials();
        try (GuacdFixture guacd = new GuacdFixture()) {
            ConfiguredGuacamoleSocket raw = original.open(guacd.configuration(),
                    new GuacamoleClientInformation());
            GuacamoleTunnel tunnel = new DelegatingGuacamoleTunnel(new SimpleGuacamoleTunnel(raw) {
                @Override
                public UUID getUUID() {
                    return gateway.original;
                }
            });
            Connected peer = guacd.nextConnection();
            listener.handleEvent(new TunnelConnectEvent(null, credentials, tunnel));
            gateway.failOrdinaryEnd = true;
            listener.handleEvent(new TunnelCloseEvent(null, credentials, tunnel));
            assertTrue(peer.closed.await(3, TimeUnit.SECONDS));
            assertTrue(gateway.terminalOrder.isEmpty());
            gateway.failOrdinaryEnd = false;
            assertEquals("ordinary-end", gateway.terminalOrder.poll(4, TimeUnit.SECONDS));
            assertEquals("legacy-disconnect", gateway.terminalOrder.poll(4, TimeUnit.SECONDS));
            listener.handleEvent(new TunnelCloseEvent(null, credentials, tunnel));
            assertTrue(gateway.terminalOrder.isEmpty());
        }
        finally {
            original.close();
        }
    }

    private static CollaborationRuntime.Original runtimeOriginal(GuacamoleTunnel tunnel) {
        return CollaborationRuntime.INSTANCE.originalForEvent(tunnel.getUUID());
    }

    @Test
    public void aFencedReservationCannotOpenLater() {
        CollaborationRuntime.Transport reservation = new CollaborationRuntime.Transport(
                UUID.randomUUID(), true, 0);
        assertTrue(reservation.close());
        assertEquals("never_opened", reservation.proof());
        assertThrows(GuacamoleException.class, reservation::begin);
    }

    @Test(timeout = 10000)
    public void fileCapableTransportRequiresAnExplicitGuacdHandshakeArgument() throws Exception {
        try (GuacdFixture guacd = new GuacdFixture()) {
            GuacamoleConfiguration configuration = guacd.configuration();
            configuration.setParameter(CollaborationGuacdSocket.SHARED_DRIVE_ARGUMENT, "true");
            CollaborationGuacdSocket stock = new CollaborationGuacdSocket();
            try {
                assertThrows(GuacamoleException.class,
                        () -> stock.open(configuration, new GuacamoleClientInformation()));
            }
            finally {
                stock.close();
            }
            guacd.supportsSharedDrive = true;
            CollaborationGuacdSocket patched = new CollaborationGuacdSocket();
            try {
                patched.open(configuration, new GuacamoleClientInformation());
                assertEquals("true", guacd.nextConnection().parameters.get(3));
            }
            finally {
                patched.close();
            }
        }
        assertEquals("true", CollaborationRuntime.joinConfiguration(EXISTING_DESKTOP, false, true)
                .getParameter(CollaborationGuacdSocket.SHARED_DRIVE_ARGUMENT));
        assertEquals("true", CollaborationRuntime.joinConfiguration(EXISTING_DESKTOP, true, true)
                .getParameter(CollaborationGuacdSocket.SHARED_DRIVE_ARGUMENT));
        assertNull(CollaborationRuntime.joinConfiguration(EXISTING_DESKTOP, false)
                .getParameter(CollaborationGuacdSocket.SHARED_DRIVE_ARGUMENT));
    }

    @Test(timeout = 15000)
    public void bothMembersShareDesktopAndGuestGetsConfirmedTextAndDrive()
            throws Exception {
        TestGateway gateway = new TestGateway();
        CollaborationRuntime runtime = CollaborationRuntime.INSTANCE;
        LeaseTransferProtocol.Recipe recipe = new LeaseTransferProtocol.Recipe(
                new LeaseDrivePolicy(true, true, LeaseDrivePolicy.DEFAULT_DRIVE_NAME,
                        "/transfer/0123456789abcdefghijklmn", false),
                gateway.lease, "synthetic-owner", 60000);
        CookieClaims guestCookies = CookieClaims.fromCookies(
                Arrays.asList(new Cookie("ticket", "guest-ticket"),
                        new Cookie("session", "guest-session")), "ticket", "session");
        CollaborationRuntime.Original original = runtime.reserveOriginal(
                gateway.original, gateway, COOKIES, recipe);
        try (GuacdFixture guacd = new GuacdFixture()) {
            guacd.supportsSharedDrive = true;
            ConfiguredGuacamoleSocket owner = original.open(
                    guacd.configuration(), new GuacamoleClientInformation());
            Connected ownerPeer = guacd.nextConnection();
            assertEquals("rdp", ownerPeer.selected);
            gateway.command = gateway.command("prepare", 0, null, Arrays.asList(), VALID);
            original.connected();
            Connected anchor = guacd.nextConnection();
            assertEquals(EXISTING_DESKTOP, anchor.selected);
            assertEquals(Arrays.asList("true", "true", "false", "true"), anchor.parameters);
            gateway.witness("promoted", gateway.anchor, gateway.command.commandId);
            gateway.command = gateway.command("none", 0, null, Arrays.asList(), VALID);

            guacd.holdJoinedFrames = true;
            CollaborationWire.Grant grant = gateway.grant(0, false, true);
            CollaborationRuntime.ParticipantTunnel guest = runtime.openParticipant(
                    grant, guestCookies, new GuacamoleClientInformation());
            try {
                Connected guestPeer = guacd.nextConnection();
                assertEquals(EXISTING_DESKTOP, guestPeer.selected);
                assertEquals(Arrays.asList("false", "false", "false", "true"), guestPeer.parameters);
                GuacamoleWriter guestWriter = guest.getSocket().getWriter();
                guestWriter.writeInstruction(new GuacamoleInstruction("key", "66", "1"));
                guestWriter.writeInstruction(new GuacamoleInstruction("mouse", "40", "50", "1"));
                guestWriter.writeInstruction(new GuacamoleInstruction("sync", "100"));
                assertEquals("sync", guestPeer.nextInput().getOpcode());
                assertTrue(gateway.fileWriterOrder.isEmpty());

                guestPeer.writer.writeInstruction(new GuacamoleInstruction(
                        "filesystem", "0", "Shared Drive"));
                guestPeer.writer.writeInstruction(new GuacamoleInstruction(
                        "file", "2", "text/plain", "not-visible.txt"));
                guestPeer.writer.writeInstruction(new GuacamoleInstruction("blob", "2", "aGk="));
                guestPeer.writer.writeInstruction(new GuacamoleInstruction("end", "2"));
                GuacdFixture.writeDisplayFrame(guestPeer.writer);
                assertDisplayOnly(guest);
                assertEquals("opened", gateway.fileWriterOrder.poll());
                assertEquals("status", gateway.fileWriterOrder.poll());
                GuacamoleReader reader = guest.getSocket().getReader();
                assertEquals("filesystem", reader.readInstruction().getOpcode());
                for (GuacamoleInstruction message : Arrays.asList(
                        new GuacamoleInstruction("clipboard", "4", "text/plain"),
                        new GuacamoleInstruction("blob", "4", "5Lit5paHCg=="),
                        new GuacamoleInstruction("end", "4"))) {
                    guestPeer.writer.writeInstruction(message);
                    assertEquals(message.toString(), reader.readInstruction().toString());
                }
                owner.getWriter().writeInstruction(new GuacamoleInstruction("key", "65", "1"));
                guestWriter.writeInstruction(new GuacamoleInstruction("get", "0", "/"));
                assertEquals("get", guestPeer.nextInput().getOpcode());
                guestWriter.writeInstruction(new GuacamoleInstruction("clipboard", "3", "image/png"));
                guestWriter.writeInstruction(new GuacamoleInstruction("blob", "3", "AAAA"));
                guestWriter.writeInstruction(new GuacamoleInstruction("argv", "3",
                        "text/plain", "read-only"));
                guestWriter.writeInstruction(new GuacamoleInstruction("clipboard", "4", "text/plain"));
                guestWriter.writeInstruction(new GuacamoleInstruction("blob", "4", "5Lit5paHCg=="));
                guestWriter.writeInstruction(new GuacamoleInstruction("end", "4"));
                guestWriter.writeInstruction(new GuacamoleInstruction("blob", "4", "AAAA"));
                assertEquals("clipboard", guestPeer.nextInput().getOpcode());
                assertEquals("blob", guestPeer.nextInput().getOpcode());
                assertEquals("end", guestPeer.nextInput().getOpcode());
                guestWriter.writeInstruction(new GuacamoleInstruction("key", "66", "1"));
                owner.getWriter().writeInstruction(new GuacamoleInstruction("mouse", "20", "30", "1"));
                guestWriter.writeInstruction(new GuacamoleInstruction("mouse", "40", "50", "1"));
                guestWriter.writeInstruction(new GuacamoleInstruction("sync", "800"));
                assertEquals(Arrays.asList("65", "1"), ownerPeer.nextInput().getArgs());
                assertEquals("mouse", ownerPeer.nextInput().getOpcode());
                assertEquals(Arrays.asList("66", "1"), guestPeer.nextInput().getArgs());
                assertEquals("mouse", guestPeer.nextInput().getOpcode());
                assertEquals("sync", guestPeer.nextInput().getOpcode());

                CollaborationWire.Authorization guestExpired =
                        new CollaborationWire.Authorization(true, false, 10000, 0);
                gateway.command = gateway.command("none", 0, null, Arrays.asList(), guestExpired);
                assertTrue(guestPeer.closed.await(5, TimeUnit.SECONDS));
                assertTrue(owner.isOpen());
                assertFalse(anchor.closed.await(50, TimeUnit.MILLISECONDS));
            }
            finally {
                guest.close();
            }
        }
        finally {
            original.close();
            gateway.command = gateway.command("finished", 0, null, Arrays.asList(), DENIED);
        }
    }

    @Test
    public void grantAcceptsOptionalInputAuthorityWithoutChangingFileAuthority() {
        Map<String, String> fields = new HashMap<>();
        for (String key : Arrays.asList("collaboration_id", "runtime_id", "reservation_id",
                "original_tunnel_id", "lease_id"))
            fields.put(key, UUID.randomUUID().toString());
        fields.put("actor", "guest");
        fields.put("epoch", "0");
        fields.put("expires_at", Instant.now().plusSeconds(10).toString());
        fields.put("writable", "false");
        assertFalse(CollaborationWire.Grant.parse(fields).inputAllowed);
        fields.put("input_allowed", "true");
        CollaborationWire.Grant sharedInput = CollaborationWire.Grant.parse(fields);
        assertTrue(sharedInput.inputAllowed);
        assertFalse(sharedInput.writable);
        fields.remove("input_allowed");
        fields.put("writable", "true");
        assertTrue(CollaborationWire.Grant.parse(fields).inputAllowed);
        fields.put("input_allowed", "false");
        CollaborationWire.Grant fileOnly = CollaborationWire.Grant.parse(fields);
        assertFalse(fileOnly.inputAllowed);
        assertTrue(fileOnly.writable);
        fields.put("input_allowed", "invalid");
        assertThrows(IllegalArgumentException.class, () -> CollaborationWire.Grant.parse(fields));
    }

    @Test(timeout = 15000)
    public void fileWriterChecksCurrentScopeAfterOpenedReceiptBeforeDriveAdvertisement()
            throws Exception {
        TestGateway gateway = new TestGateway();
        CollaborationRuntime runtime = CollaborationRuntime.INSTANCE;
        LeaseTransferProtocol.Recipe recipe = new LeaseTransferProtocol.Recipe(
                new LeaseDrivePolicy(true, true, LeaseDrivePolicy.DEFAULT_DRIVE_NAME,
                        "/transfer/0123456789abcdefghijklmn", false),
                gateway.lease, "synthetic-owner", 60000);
        CollaborationRuntime.Original original = runtime.reserveOriginal(
                gateway.original, gateway, COOKIES, recipe);
        try (GuacdFixture guacd = new GuacdFixture()) {
            guacd.supportsSharedDrive = true;
            original.open(guacd.configuration(), new GuacamoleClientInformation());
            guacd.nextConnection();
            gateway.command = gateway.command("prepare", 0, null, Arrays.asList(), VALID);
            original.connected();
            Connected anchor = guacd.nextConnection();
            assertEquals(Arrays.asList("true", "true", "false", "true"), anchor.parameters);
            gateway.witness("promoted", gateway.anchor, gateway.command.commandId);
            gateway.command = gateway.command("none", 0, null, Arrays.asList(), VALID);

            CollaborationWire.Grant grant = gateway.grant(0, true);
            CollaborationRuntime.ParticipantTunnel writer = runtime.openParticipant(
                    grant, COOKIES, new GuacamoleClientInformation());
            try {
                Connected joined = guacd.nextConnection();
                assertEquals(Arrays.asList("false", "false", "false", "true"), joined.parameters);
                assertTrue(gateway.fileWriterOrder.isEmpty());
                assertDisplayOnly(writer);
                assertEquals("filesystem", writer.getSocket().getReader().readInstruction().getOpcode());
                assertEquals("opened", gateway.fileWriterOrder.poll());
                assertEquals("status", gateway.fileWriterOrder.poll());
                writer.getSocket().getWriter().writeInstruction(new GuacamoleInstruction(
                        "get", "0", "/"));
                assertEquals("get", joined.nextInput().getOpcode());
            }
            finally {
                writer.close();
            }
        }
        finally {
            original.close();
            gateway.command = gateway.command("finished", 0, null, Arrays.asList(), DENIED);
        }
    }

    @Test(timeout = 10000)
    public void rawWriterClosesWithoutWaitingForTransferCancellationCallback() throws Exception {
        ExecutorService cleanup = Executors.newSingleThreadExecutor();
        CountDownLatch cancelling = new CountDownLatch(1);
        CountDownLatch acknowledge = new CountDownLatch(1);
        String lease = UUID.randomUUID().toString();
        LeaseTransferRegistry.setTransfersEnabled(true);
        LeaseTransferRegistry.initializeLease(lease, true);
        LeaseTransferProtocol protocol = new LeaseTransferProtocol(
                new LeaseDrivePolicy(true, false, LeaseDrivePolicy.DEFAULT_DRIVE_NAME,
                        "/transfer/0123456789abcdefghijklmn", false),
                new LeaseTransferEventBridge((context, kind, bytes, reason) -> {
                    if (kind == LeaseTransferEventBridge.EventKind.CANCEL) {
                        cancelling.countDown();
                        assertTrue(acknowledge.await(5, TimeUnit.SECONDS));
                    }
                }), lease, "synthetic-operator");
        CollaborationRuntime.Transport transport = new CollaborationRuntime.Transport(
                UUID.randomUUID(), true, 1);
        try (GuacdFixture guacd = new GuacdFixture()) {
            ConfiguredGuacamoleSocket raw = transport.begin().open(
                    guacd.configuration(), new GuacamoleClientInformation());
            Connected connected = guacd.nextConnection();
            LeaseTransferSocket socket = protocol.decorate(raw);
            assertTrue(transport.attachTransfers(socket, cleanup));
            assertTrue(protocol.observeClient(socket,
                    new GuacamoleInstruction("file", "1", "text/plain", "partial.txt")));
            assertEquals(1, protocol.activeTransferCount());
            assertTrue(transport.close());
            assertEquals("closed", transport.proof());
            assertTrue(connected.closed.await(2, TimeUnit.SECONDS));
            assertTrue(cancelling.await(2, TimeUnit.SECONDS));
            assertFalse(socket.isActive());
            assertThrows(GuacamoleException.class, () -> protocol.observeClient(socket,
                    new GuacamoleInstruction("blob", "1", "aGk=")));
        }
        finally {
            acknowledge.countDown();
            transport.close();
            cleanup.shutdown();
            assertTrue(cleanup.awaitTermination(5, TimeUnit.SECONDS));
        }
    }

    @Test(timeout = 10000)
    public void disconnectStopsClipboardInSameBufferBeforeTransportClose() throws Exception {
        LeaseTransferProtocol protocol = new LeaseTransferProtocol(
                new LeaseDrivePolicy(true, true, LeaseDrivePolicy.DEFAULT_DRIVE_NAME,
                        "/transfer/0123456789abcdefghijklmn", false),
                new LeaseTransferEventBridge((context, kind, bytes, reason) -> fail()),
                UUID.randomUUID().toString(), "guest");
        CollaborationRuntime.Transport transport = new CollaborationRuntime.Transport(
                UUID.randomUUID(), true, 1);
        try (GuacdFixture guacd = new GuacdFixture()) {
            ConfiguredGuacamoleSocket raw = transport.begin().open(
                    guacd.configuration(), new GuacamoleClientInformation());
            Connected peer = guacd.nextConnection();
            LeaseTransferSocket socket = protocol.decorate(raw,
                    new CollaborationFileFilter(() -> true, () -> true, true, () -> {}));
            char[] frames = (new GuacamoleInstruction("disconnect").toString()
                    + new GuacamoleInstruction("clipboard", "0", "text/plain")
                    + new GuacamoleInstruction("blob", "0", "YQ==")
                    + new GuacamoleInstruction("end", "0")).toCharArray();
            socket.getWriter().write(frames, 0, frames.length);
            assertFalse(socket.isActive());
            assertEquals("disconnect", peer.nextInput().getOpcode());
            socket.close();
            assertTrue(peer.closed.await(2, TimeUnit.SECONDS));
            assertTrue(peer.input.isEmpty());
        }
        finally {
            transport.close();
        }
    }

    @Test
    public void clipboardStreamsAreDirectionalAndCannotCarryFileFrames() throws Exception {
        CollaborationClipboard clipboard = new CollaborationClipboard();
        GuacamoleInstruction text = new GuacamoleInstruction("clipboard", "0", "text/plain");
        GuacamoleInstruction blob = new GuacamoleInstruction("blob", "0", "YQ==");
        GuacamoleInstruction ack = new GuacamoleInstruction("ack", "0", "OK", "0");
        assertTrue(clipboard.accept(text, false, null, null));
        assertTrue(clipboard.accept(ack, true, null, null));
        assertFalse(clipboard.accept(blob, true, null, null));
        assertTrue(clipboard.accept(text, true, null, null));
        assertFalse(clipboard.accept(new GuacamoleInstruction("put", "1", "0",
                "text/plain", "/file"), false, null, null));
        assertFalse(clipboard.accept(blob, false, null, null));
        assertTrue(clipboard.accept(blob, true, null, null));
        assertFalse(clipboard.accept(new GuacamoleInstruction("clipboard", "0", "text/html"),
                true, null, null));
        assertFalse(clipboard.accept(blob, true, null, null));
        assertFalse(clipboard.accept(new GuacamoleInstruction("disconnect"), true, null, null));
        assertFalse(clipboard.accept(text, false, null, null));
        assertEquals("false", CollaborationRuntime.joinConfiguration("id", true)
                .getParameter("disable-copy"));
        assertEquals("true", CollaborationRuntime.joinConfiguration("id", false)
                .getParameter("disable-copy"));
    }

    @Test
    public void guestStatusMonitorDoesNotReplaceOwnerGeneration() {
        String lease = UUID.randomUUID().toString();
        String owner = LeaseTransferProtocol.admissionKey(lease, "owner");
        String guest = LeaseTransferProtocol.admissionKey(lease, "guest");
        boolean enabled = LeaseTransferRegistry.transfersEnabled();
        LeaseTransferRegistry.setTransfersEnabled(true);
        long version = LeaseTransferRegistry.globalStateVersion() + 1;
        LeaseTransferRegistry.initializeLease(owner, false);
        LeaseTransferRegistry.initializeLease(guest, true);
        long a = LeaseTransferRegistry.activateStatusMonitor(owner);
        long b = LeaseTransferRegistry.activateStatusMonitor(guest);
        try {
            assertEquals(lease, owner);
            assertNotEquals(owner, guest);
            LeaseTransferRegistry.applyTransferStatus(owner, new TransferStatus(
                    false, version, true, "IN_USE", "TRANSFER_ALLOWED", Instant.now(), "LEASE"), a);
            LeaseTransferRegistry.applyTransferStatus(guest, new TransferStatus(
                    false, version, false, "IN_USE", "LEASE_DISABLED", Instant.now(), "LEASE"), b);
            assertTrue(LeaseTransferRegistry.isTransferAllowed(owner));
            assertFalse(LeaseTransferRegistry.isTransferAllowed(guest));
        }
        finally {
            LeaseTransferRegistry.deactivateStatusMonitor(guest, b);
            LeaseTransferRegistry.deactivateStatusMonitor(owner, a);
            LeaseTransferRegistry.setTransfersEnabled(enabled);
        }
    }

    @Test
    public void nestedDisplayStreamsKeepPixelsAndDropDataChannels() throws Exception {
        CollaborationDisplayFilter filter = new CollaborationDisplayFilter();
        String image = new GuacamoleInstruction("img", "3", "0", "0", "image/png", "0", "0")
                .toString();
        String pixels = new GuacamoleInstruction("blob", "3", "PIXELS").toString();
        String blocked = new GuacamoleInstruction("clipboard", "4", "text/plain").toString()
                + new GuacamoleInstruction("blob", "4", "BLOCKED").toString();
        assertNull(filter.filter(new GuacamoleInstruction("nest", "7", image.substring(0, 6))));
        assertEquals(Arrays.asList("7", image + pixels), filter.filter(new GuacamoleInstruction(
                "nest", "7", image.substring(6) + blocked + pixels)).getArgs());
    }

    private static void assertDisplayOnly(CollaborationRuntime.ParticipantTunnel tunnel)
            throws Exception {
        GuacamoleReader reader = tunnel.getSocket().getReader();
        assertEquals("img", reader.readInstruction().getOpcode());
        assertEquals(Arrays.asList("7", "PIXELS"), reader.readInstruction().getArgs());
        assertEquals("end", reader.readInstruction().getOpcode());
        assertEquals("sync", reader.readInstruction().getOpcode());
    }

    private static void writeInput(CollaborationRuntime.ParticipantTunnel tunnel) throws Exception {
        GuacamoleWriter writer = tunnel.getSocket().getWriter();
        writer.writeInstruction(new GuacamoleInstruction("key", "65", "1"));
        writer.writeInstruction(new GuacamoleInstruction("mouse", "20", "40", "1"));
        writer.writeInstruction(new GuacamoleInstruction("clipboard", "0", "text/plain"));
        writer.writeInstruction(new GuacamoleInstruction("file", "1", "application/octet-stream"));
        writer.writeInstruction(new GuacamoleInstruction("blob", "1", "AAAA"));
        writer.writeInstruction(new GuacamoleInstruction("sync", "123"));
    }

    private static Credentials credentials() {
        HttpServletRequest request = (HttpServletRequest) Proxy.newProxyInstance(
                CollaborationRuntimeTest.class.getClassLoader(), new Class<?>[]{HttpServletRequest.class},
                (proxy, method, args) -> "getCookies".equals(method.getName())
                        ? new Cookie[]{new Cookie("ticket", "synthetic"), new Cookie("session", "synthetic")}
                        : null);
        return new Credentials("synthetic", null, new RequestDetails(request));
    }

    private static final class TestGateway implements ExtensionGateway {
        UUID original = UUID.randomUUID();
        volatile String closedProof;
        final UUID anchor = UUID.randomUUID();
        final UUID collaboration = UUID.randomUUID();
        final UUID lease = UUID.randomUUID();
        private final BlockingQueue<CollaborationWire.Receipt> receipts = new LinkedBlockingQueue<>();
        private final AtomicInteger polls = new AtomicInteger();
        private final CountDownLatch ownerTimeout = new CountDownLatch(1);
        private final CountDownLatch bothPresent = new CountDownLatch(1);
        private final CountDownLatch ownerGrace = new CountDownLatch(1);
        private final BlockingQueue<String> promotionOrder = new LinkedBlockingQueue<>();
        private volatile boolean losePromotionAcknowledgement;
        private CountDownLatch resumeAfterFirstPoll;
        private final BlockingQueue<String> legacyEvents = new LinkedBlockingQueue<>();
        private final BlockingQueue<String> terminalOrder = new LinkedBlockingQueue<>();
        private final BlockingQueue<String> fileWriterOrder = new LinkedBlockingQueue<>();
        private volatile UUID openedTransport;
        private volatile boolean failOrdinaryEnd;
        private RedeemResult normalRedeem;
        private String address = "";
        private final AtomicInteger addressReads = new AtomicInteger();
        private UUID runtime;
        volatile CollaborationWire.Command command;

        @Override
        public String guestEndpoint(CookieClaims cookies, UUID leaseId, String connectionId,
                String catalogDigest, String launchReference) throws Exception {
            assertEquals(normalRedeem.getLeaseId(), leaseId);
            assertEquals(normalRedeem.getLaunchReference(), launchReference);
            assertEquals(normalRedeem.getConnectionId(), connectionId);
            assertNotNull(cookies);
            assertTrue(catalogDigest.matches("[0-9a-f]{64}"));
            addressReads.incrementAndGet();
            if (address == null)
                throw new java.io.IOException("synthetic unavailable");
            return address;
        }

        @Override
        public void collaborationOrdinaryOpen(CookieClaims cookies, UUID runtime, UUID transport) {
            if (normalRedeem != null && normalRedeem.isCollaborationTracking())
                original = transport;
            assertEquals(original, transport);
            this.runtime = runtime;
        }

        @Override
        public void collaborationOrdinaryEnd(CookieClaims cookies, UUID runtime, UUID transport,
                String kind) throws Exception {
            assertEquals(original, transport);
            if (failOrdinaryEnd)
                throw new java.io.IOException("synthetic ordinary-end outage");
            closedProof = kind;
            terminalOrder.add("ordinary-end");
        }

        @Override
        public CollaborationWire.Command collaborationPoll(UUID transport, UUID runtime,
                String presence, long epoch, long remainingMillis) throws Exception {
            if (epoch == 1 && "both".equals(presence))
                bothPresent.countDown();
            if (epoch == 1 && "away".equals(presence) && remainingMillis == 1000)
                ownerGrace.countDown();
            return collaborationPoll(transport, runtime);
        }

        @Override
        public CollaborationWire.Command collaborationPoll(UUID transport, UUID runtime)
                throws Exception {
            assertEquals(original, transport);
            assertEquals(this.runtime, runtime);
            if (polls.incrementAndGet() > 1 && resumeAfterFirstPoll != null)
                assertTrue(resumeAfterFirstPoll.await(5, TimeUnit.SECONDS));
            return command;
        }

        @Override
        public void collaborationReceipt(CollaborationWire.Receipt receipt) throws Exception {
            if ("owner_timeout".equals(receipt.kind)) {
                assertEquals(original, receipt.transportId);
                assertEquals(collaboration, receipt.collaborationId);
                assertEquals(runtime, receipt.runtimeId);
                assertEquals(1, receipt.epoch);
                ownerTimeout.countDown();
            }
            if ("promoted".equals(receipt.kind)) {
                if (losePromotionAcknowledgement) {
                    losePromotionAcknowledgement = false;
                    assertEquals(command.commandId, receipt.commandId);
                    command = command("none", command.epoch, null, Arrays.asList(), VALID);
                    promotionOrder.add("committed-reply-lost");
                    throw new java.io.IOException("synthetic lost promotion acknowledgement");
                }
                promotionOrder.add("promotion-acknowledged");
            }
            if ("closed".equals(receipt.kind) && original.equals(receipt.transportId)
                    && receipt.commandId == null)
                promotionOrder.add("original-closed");
            if ("opened".equals(receipt.kind)) {
                openedTransport = receipt.transportId;
                fileWriterOrder.add("opened");
            }
            receipts.add(receipt);
        }

        @Override
        public TransferStatus collaborationTransferStatus(CookieClaims cookies, UUID runtime,
                UUID transport) {
            assertEquals(this.runtime, runtime);
            assertEquals(openedTransport, transport);
            fileWriterOrder.add("status");
            return new TransferStatus(false, 0, true, "IN_USE", "TRANSFER_ALLOWED",
                    Instant.now(), "LEASE");
        }

        @Override
        public CollaborationWire.Authorization collaborationReserve(CollaborationWire.Grant grant,
                CookieClaims cookies) {
            return VALID;
        }

        CollaborationWire.Command command(String kind, long epoch, UUID stop,
                List<UUID> targets, CollaborationWire.Authorization authorization) {
            UUID id = "none".equals(kind) || "finished".equals(kind) ? null : UUID.randomUUID();
            return new CollaborationWire.Command(collaboration, id, original, anchor,
                    epoch, kind, stop, authorization, targets);
        }

        CollaborationWire.Grant grant(long epoch, boolean writable) {
            return grant(epoch, writable, writable);
        }

        CollaborationWire.Grant grant(long epoch, boolean writable, boolean inputAllowed) {
            return new CollaborationWire.Grant(collaboration, runtime, epoch, UUID.randomUUID(),
                    !writable, writable, inputAllowed, original, Instant.now().plusSeconds(30), lease);
        }

        CollaborationWire.Receipt witness(String kind, UUID transport, UUID commandId)
                throws InterruptedException {
            long until = System.nanoTime() + TimeUnit.SECONDS.toNanos(7);
            while (System.nanoTime() < until) {
                CollaborationWire.Receipt receipt = receipts.poll(100, TimeUnit.MILLISECONDS);
                if (receipt != null && kind.equals(receipt.kind) && transport.equals(receipt.transportId)
                        && commandId.equals(receipt.commandId))
                    return receipt;
            }
            throw new AssertionError("Missing exact transport witness: " + kind);
        }

        @Override
        public RedeemResult redeem(String ticket, String browserSession, String catalogDigest) {
            assertNotNull("unexpected legacy redemption", normalRedeem);
            return normalRedeem;
        }

        @Override
        public String sessionStatus(String ticket, String browserSession) {
            return "ACTIVE";
        }

        @Override
        public void sendEvent(String ticket, String browserSession, String eventType,
                UUID guacamoleSessionId, String disconnectReason) {
            assertEquals(original, guacamoleSessionId);
            legacyEvents.add(eventType);
            if ("disconnect".equals(eventType))
                terminalOrder.add("legacy-disconnect");
        }
    }

    private static final class GuacdFixture implements AutoCloseable {
        final BlockingQueue<Connected> connections = new LinkedBlockingQueue<>();
        final BlockingQueue<String> observedSelections = new LinkedBlockingQueue<>();
        final BlockingQueue<GuacamoleInstruction> observationUnexpectedInstructions =
                new LinkedBlockingQueue<>();
        volatile GuacamoleInstruction retirementReply;
        volatile boolean holdJoinedFrames;
        volatile boolean supportsSharedDrive;
        volatile boolean captureAddress;
        final AtomicInteger accepted = new AtomicInteger();
        private final ServerSocket listener = new ServerSocket(0, 10, InetAddress.getLoopbackAddress());
        private final ExecutorService workers = Executors.newCachedThreadPool(task -> {
            Thread thread = new Thread(task, "loopback-guacd");
            thread.setDaemon(true);
            return thread;
        });

        GuacdFixture() throws Exception {
            workers.execute(() -> {
                while (!listener.isClosed()) {
                    try {
                        Socket client = listener.accept();
                        accepted.incrementAndGet();
                        workers.execute(() -> handshake(client));
                    }
                    catch (java.io.IOException ignored) {
                        return;
                    }
                }
            });
        }

        GuacamoleConfiguration configuration() {
            GuacamoleConfiguration configuration = new GuacamoleConfiguration();
            configuration.setProtocol("rdp");
            configuration.setParameter("guacd-host", listener.getInetAddress().getHostAddress());
            configuration.setParameter("guacd-port", Integer.toString(listener.getLocalPort()));
            return configuration;
        }

        Connected nextConnection() throws InterruptedException {
            Connected connected = connections.poll(5, TimeUnit.SECONDS);
            assertNotNull("Socket did not finish the guacd handshake", connected);
            return connected;
        }

        private void handshake(Socket client) {
            Connected connected = null;
            try (Socket owned = client) {
                GuacamoleReader reader = new ReaderGuacamoleReader(new InputStreamReader(
                        owned.getInputStream(), StandardCharsets.UTF_8));
                GuacamoleWriter writer = new WriterGuacamoleWriter(new OutputStreamWriter(
                        owned.getOutputStream(), StandardCharsets.UTF_8));
                GuacamoleInstruction selection = reader.readInstruction();
                String selected = selection.getArgs().get(0);
                GuacamoleInstruction observation = retirementReply;
                if (observation != null) {
                    writer.writeInstruction(observation);
                    GuacamoleInstruction extra = reader.readInstruction();
                    if (extra != null)
                        observationUnexpectedInstructions.add(extra);
                    observedSelections.add(selected);
                    return;
                }
                writer.writeInstruction(captureAddress
                        ? new GuacamoleInstruction("args", "hostname", "port", "username", "security")
                        : supportsSharedDrive
                        ? new GuacamoleInstruction("args", "read-only", "disable-paste",
                                "enable-drive", CollaborationGuacdSocket.SHARED_DRIVE_ARGUMENT)
                        : new GuacamoleInstruction("args", "read-only", "disable-paste",
                                "enable-drive"));
                GuacamoleInstruction message;
                do {
                    message = reader.readInstruction();
                } while (!"connect".equals(message.getOpcode()));
                connected = new Connected(selected, message.getArgs(), writer);
                writer.writeInstruction(new GuacamoleInstruction("ready", EXISTING_DESKTOP));
                if (supportsSharedDrive && Arrays.asList("false", "false", "false", "true")
                        .equals(message.getArgs()))
                    writer.writeInstruction(new GuacamoleInstruction("filesystem", "0", "Shared Drive"));
                if (!holdJoinedFrames || "rdp".equals(selected))
                    writeDisplayFrame(writer);
                connections.add(connected);
                while ((message = reader.readInstruction()) != null)
                    connected.input.add(message);
            }
            catch (Exception ignored) {
                // Real TCP close/EOF is independently checked on each fixture peer.
            }
            finally {
                if (connected != null)
                    connected.closed.countDown();
            }
        }

        private static void writeDisplayFrame(GuacamoleWriter writer) throws GuacamoleException {
            writer.writeInstruction(new GuacamoleInstruction("clipboard", "2", "text/plain"));
            writer.writeInstruction(new GuacamoleInstruction("blob", "2", "CLIPBOARD"));
            writer.writeInstruction(new GuacamoleInstruction("end", "2"));
            writer.writeInstruction(new GuacamoleInstruction("audio", "4", "audio/ogg"));
            writer.writeInstruction(new GuacamoleInstruction("blob", "4", "AUDIO"));
            writer.writeInstruction(new GuacamoleInstruction("end", "4"));
            writer.writeInstruction(new GuacamoleInstruction("img", "7", "0", "0", "image/png", "0", "0"));
            writer.writeInstruction(new GuacamoleInstruction("blob", "7", "PIXELS"));
            writer.writeInstruction(new GuacamoleInstruction("end", "7"));
            writer.writeInstruction(new GuacamoleInstruction("sync", "800"));
        }

        @Override
        public void close() throws Exception {
            listener.close();
            workers.shutdownNow();
        }
    }

    private static final class Connected {
        final String selected;
        final List<String> parameters;
        final GuacamoleWriter writer;
        final CountDownLatch closed = new CountDownLatch(1);
        final BlockingQueue<GuacamoleInstruction> input = new LinkedBlockingQueue<>();

        Connected(String selected, List<String> parameters, GuacamoleWriter writer) {
            this.selected = selected;
            this.parameters = parameters;
            this.writer = writer;
        }

        GuacamoleInstruction nextInput() throws InterruptedException {
            GuacamoleInstruction received = input.poll(3, TimeUnit.SECONDS);
            assertNotNull("Expected an allowed Guacamole instruction", received);
            return received;
        }
    }
}
