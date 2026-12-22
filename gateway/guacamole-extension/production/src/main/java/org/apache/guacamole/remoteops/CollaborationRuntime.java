package org.apache.guacamole.remoteops;

import java.util.ArrayList;
import java.util.HashMap;
import java.util.Map;
import java.util.UUID;
import java.util.concurrent.ConcurrentHashMap;
import java.util.concurrent.Executor;
import java.util.concurrent.ExecutorService;
import java.util.concurrent.Executors;
import java.util.concurrent.ScheduledExecutorService;
import java.util.concurrent.ScheduledFuture;
import java.util.concurrent.ThreadFactory;
import java.util.concurrent.TimeUnit;
import java.util.function.LongSupplier;
import org.apache.guacamole.GuacamoleException;
import org.apache.guacamole.net.GuacamoleSocket;
import org.apache.guacamole.net.SimpleGuacamoleTunnel;
import org.apache.guacamole.protocol.ConfiguredGuacamoleSocket;
import org.apache.guacamole.protocol.GuacamoleFilter;
import org.apache.guacamole.protocol.FilteredGuacamoleSocket;
import org.apache.guacamole.protocol.GuacamoleClientInformation;
import org.apache.guacamole.protocol.GuacamoleConfiguration;
import org.apache.guacamole.protocol.GuacamoleInstruction;
import org.slf4j.Logger;
import org.slf4j.LoggerFactory;

/** Process-local owner of the real sockets, independent of durable Gateway commands. */
final class CollaborationRuntime {

    private static final Logger LOGGER = LoggerFactory.getLogger(CollaborationRuntime.class);
    private static final long RETIREMENT_ALERT_NANOS = TimeUnit.SECONDS.toNanos(30);
    private static final long RETIREMENT_RECHECK_NANOS = TimeUnit.SECONDS.toNanos(30);
    private static final long ANCHOR_SETUP_SECONDS = 30;
    private static final long OWNER_GRACE_NANOS = TimeUnit.MINUTES.toNanos(2);
    static final CollaborationRuntime INSTANCE = new CollaborationRuntime(System::nanoTime);

    private final LongSupplier presenceClock;

    CollaborationRuntime(LongSupplier presenceClock) {
        this.presenceClock = presenceClock;
    }

    private final UUID runtimeId = UUID.randomUUID();
    private final Map<UUID, Group> groups = new ConcurrentHashMap<>();
    private final Map<UUID, ParticipantTunnel> memberTunnels = new ConcurrentHashMap<>();
    private final java.util.Set<UUID> closedEventIds = ConcurrentHashMap.newKeySet();
    private final ScheduledExecutorService poller = Executors.newScheduledThreadPool(4,
            daemon("remote-ops-collaboration-poll"));
    private final ScheduledExecutorService deadline = Executors.newSingleThreadScheduledExecutor(
            daemon("remote-ops-collaboration-expiry"));
    private final ExecutorService drain = Executors.newCachedThreadPool(
            daemon("remote-ops-collaboration-anchor"));
    private final ScheduledExecutorService pulses = Executors.newScheduledThreadPool(2,
            daemon("remote-ops-collaboration-anchor-pulse"));
    private final ExecutorService retirements = Executors.newFixedThreadPool(2,
            daemon("remote-ops-collaboration-retirement"));

    Original reserveOriginal(UUID id, ExtensionGateway gateway, CookieClaims cookies)
            throws GuacamoleException {
        return reserveOriginal(id, gateway, cookies, null);
    }

    Original reserveOriginal(UUID id, ExtensionGateway gateway, CookieClaims cookies,
            LeaseTransferProtocol.Recipe transfers) throws GuacamoleException {
        Group group = new Group(id, gateway, cookies, transfers);
        groups.put(id, group);
        try {
            gateway.collaborationOrdinaryOpen(cookies, runtimeId, id);
            return group.original;
        }
        catch (Exception failure) {
            // A reply can be lost after committing the reservation. This
            // runtime owns its ID and has not created a guacd socket.
            if (failure instanceof HttpGatewayClient.HttpStatusException
                    && !((HttpGatewayClient.HttpStatusException) failure).isRetryable()) {
                groups.remove(id, group);
            }
            else {
                group.original.transport.close();
                group.watch();
            }
            throw new GuacamoleException("Could not reserve the original transport", failure);
        }
    }

    boolean owns(CollaborationWire.Grant grant) {
        Group group = groups.get(grant.originalTunnelId);
        return runtimeId.equals(grant.runtimeId) && group != null
                && group.canAdmit(grant, System.nanoTime(), false);
    }

    Original originalForEvent(UUID id) {
        Group group = groups.get(id);
        return group == null ? null : group.original;
    }

    ParticipantTunnel participantForEvent(UUID id) {
        return memberTunnels.get(id);
    }

    boolean wasClosedForEvent(UUID id) {
        return closedEventIds.contains(id);
    }

    private void rememberTerminalEventId(UUID id) {
        if (closedEventIds.add(id))
            deadline.schedule(() -> closedEventIds.remove(id), 10, TimeUnit.MINUTES);
    }

    ParticipantTunnel openParticipant(CollaborationWire.Grant grant, CookieClaims cookies,
            GuacamoleClientInformation information) throws GuacamoleException {
        Group group = groups.get(grant.originalTunnelId);
        if (group == null || !runtimeId.equals(grant.runtimeId))
            throw new GuacamoleException("The original desktop is unavailable in this runtime");
        return group.openParticipant(grant, cookies, information);
    }

    private static ThreadFactory daemon(String name) {
        return task -> {
            Thread thread = new Thread(task, name);
            thread.setDaemon(true);
            return thread;
        };
    }

    @FunctionalInterface
    interface LegacyDisconnect {
        void deliver() throws Exception;
    }

    final class Original {
        private final Group group;
        private final Transport transport;

        private volatile boolean connected;
        private volatile boolean closing;
        // Protected by the group lock, which also serializes promotion.
        private Runnable cancelOrdinaryMonitor;
        private String guacdConnectionId;
        private CollaborationGuacdSocket.Endpoint peer;
        private GuacamoleClientInformation display;

        Original(Group group, UUID id) {
            this.group = group;
            this.transport = new Transport(id, false, 0);
        }

        ConfiguredGuacamoleSocket open(GuacamoleConfiguration configuration,
                GuacamoleClientInformation information) throws GuacamoleException {
            try {
                CollaborationGuacdSocket raw = transport.begin();
                ConfiguredGuacamoleSocket ready = raw.open(configuration, information);
                synchronized (group) {
                    String desktop = ready.getConnectionID();
                    if (CollaborationGuacdSocket.isDesktopIdentifier(desktop))
                        guacdConnectionId = desktop;
                    peer = raw.boundEndpoint();
                    display = displayInformation(information);
                }
                return ready;
            }
            catch (GuacamoleException | RuntimeException failure) {
                close();
                throw failure;
            }
        }

        void connected() {
            synchronized (group) {
                connected = !closing;
            }
            LOGGER.info("REMOTE_OPS_COLLABORATION phase=ORIGINAL_TRACKED");
            group.watch();
            group.observeInitialMap();
        }

        boolean beginClosing() {
            synchronized (group) {
                closing = true;
                group.checkOwnerPresence();
                if (!group.promoted && group.anchor != null)
                    group.anchor.close();
                return !group.promoted;
            }
        }

        boolean isPromoted() {
            return group.promoted;
        }

        void cancelOrdinaryMonitorOnPromotion(Runnable cancel) {
            synchronized (group) {
                if (!group.promoted) {
                    cancelOrdinaryMonitor = cancel;
                    return;
                }
            }
            cancel.run();
        }

        boolean beginOrdinaryRevocation() {
            synchronized (group) {
                if (group.promoted)
                    return false;
                closing = true;
                return true;
            }
        }

        LeaseTransferProtocol createTransfers() {
            return group.transfers.create(group.gateway, group.cookies, transport.id, runtimeId,
                    group.transfers.ownerId);
        }

        void attachTransfers(LeaseTransferSocket decorated) throws GuacamoleException {
            attachTransferSocket(transport, decorated);
        }

        void close() throws GuacamoleException {
            beginClosing();
            if (!transport.close())
                throw new GuacamoleException("Original transport close could not be confirmed");
            group.watch();
        }

        void closeBeforeLegacyEvent(LegacyDisconnect terminalEvent) throws GuacamoleException {
            group.queueLegacyDisconnect(terminalEvent);
            close();
            try {
                group.reportOrdinaryClose();
            }
            catch (Exception pending) {
                LOGGER.warn("REMOTE_OPS_COLLABORATION phase=ORDINARY_CLOSE_PENDING reason={}",
                        safeFailure(pending));
            }
        }
    }

    final class ParticipantTunnel extends SimpleGuacamoleTunnel {
        private final Group group;
        private final Transport transport;

        ParticipantTunnel(Group group, Transport transport, GuacamoleSocket socket) {
            super(socket);
            this.group = group;
            this.transport = transport;
        }

        @Override
        public UUID getUUID() {
            return transport.id;
        }

        void connected() throws GuacamoleException {
            if (!group.mayForward(transport)) {
                close();
                throw new GuacamoleException("Collaboration authorization ended");
            }
        }

        @Override
        public void close() throws GuacamoleException {
            boolean closed = transport.close();
            if (!transport.guest)
                group.checkOwnerPresence();
            if (!closed)
                throw new GuacamoleException("Participant transport close could not be confirmed");
        }
    }

    private void attachTransferSocket(Transport transport, LeaseTransferSocket decorated)
            throws GuacamoleException {
        if (transport.attachTransfers(decorated, drain))
            return;
        decorated.close();
        throw new GuacamoleException("Transfer transport is already closed");
    }

    private static GuacamoleFilter displayFilter(Group group, Transport transport,
            CollaborationClipboard clipboard, boolean inputAllowed) {
        CollaborationDisplayFilter display = new CollaborationDisplayFilter();
        return instruction -> {
            if (!group.mayForward(transport))
                throw new GuacamoleException("Collaboration authorization ended");
            if ("sync".equals(instruction.getOpcode()) && !transport.frameConfirmed)
                group.confirmParticipant(transport);
            GuacamoleInstruction drawing = display.filter(instruction);
            if (inputAllowed && (transport.frameConfirmed || "disconnect".equals(instruction.getOpcode()))
                    && clipboard.accept(instruction, true, null, null))
                return instruction;
            return drawing;
        };
    }

    static boolean allowedInput(String opcode, boolean inputAllowed) {
        switch (opcode) {
            case "sync":
            case "ack":
            case "nop":
            case "disconnect":
                return true;
            case "key":
            case "mouse":
                return inputAllowed;
            default:
                return false;
        }
    }

    static GuacamoleConfiguration joinConfiguration(String guacdConnectionId, boolean inputAllowed) {
        return joinConfiguration(guacdConnectionId, inputAllowed, false);
    }

    static GuacamoleConfiguration joinConfiguration(String guacdConnectionId, boolean inputAllowed,
            boolean sharedDrive) {
        GuacamoleConfiguration configuration = new GuacamoleConfiguration();
        configuration.setConnectionID(guacdConnectionId);
        configuration.setParameter("read-only", Boolean.toString(!inputAllowed));
        configuration.setParameter("disable-copy", Boolean.toString(!inputAllowed));
        configuration.setParameter("disable-paste", Boolean.toString(!inputAllowed));
        configuration.setParameter("disable-audio", "true");
        configuration.setParameter("enable-audio-input", "false");
        configuration.setParameter("enable-drive", "false");
        configuration.setParameter("enable-printing", "false");
        configuration.setParameter("enable-sftp", "false");
        if (sharedDrive)
            configuration.setParameter(CollaborationGuacdSocket.SHARED_DRIVE_ARGUMENT, "true");
        return configuration;
    }

    private static GuacamoleClientInformation displayInformation(
            GuacamoleClientInformation browser) {
        GuacamoleClientInformation display = new GuacamoleClientInformation();
        display.setOptimalScreenWidth(browser.getOptimalScreenWidth());
        display.setOptimalScreenHeight(browser.getOptimalScreenHeight());
        display.setOptimalResolution(browser.getOptimalResolution());
        display.getImageMimetypes().addAll(browser.getImageMimetypes());
        return display;
    }

    /** Single-use reservation, with a positive close witness even during handshake. */
    static final class Transport {
        final UUID id;
        final boolean guest;
        final long epoch;
        private CollaborationGuacdSocket socket;
        private LeaseTransferSocket transferSocket;
        private Executor transferCleanup;
        private volatile boolean fenced;
        private volatile boolean frameConfirmed;
        private volatile boolean fileReady;
        private String proof;
        private volatile boolean reported;

        Transport(UUID id, boolean guest, long epoch) {
            this.id = id;
            this.guest = guest;
            this.epoch = epoch;
        }

        synchronized CollaborationGuacdSocket begin() throws GuacamoleException {
            if (fenced || socket != null)
                throw new GuacamoleException("Transport reservation is no longer openable");
            socket = new CollaborationGuacdSocket();
            return socket;
        }

        synchronized boolean isOpen() {
            return !fenced && socket != null && socket.isOpen();
        }

        synchronized boolean attachTransfers(LeaseTransferSocket decorated, Executor cleanup) {
            if (!isOpen() || transferSocket != null)
                return false;
            transferSocket = decorated;
            transferCleanup = cleanup;
            return true;
        }

        synchronized boolean close() {
            fenced = true;
            if (proof != null)
                return true;
            if (socket == null) {
                proof = "never_opened";
                return true;
            }
            if (transferSocket != null)
                transferSocket.retire();
            try {
                socket.close();
                proof = "closed";
                if (transferSocket != null) {
                    LeaseTransferSocket decorated = transferSocket;
                    transferSocket = null;
                    // Physical closure and the durable Gateway cancellation
                    // barrier do not depend on an in-process audit callback.
                    transferCleanup.execute(() -> {
                        try {
                            decorated.close();
                        }
                        catch (GuacamoleException failure) {
                            LOGGER.warn("REMOTE_OPS_COLLABORATION phase=TRANSFER_CLEANUP reason={}",
                                    safeFailure(failure));
                        }
                    });
                }
                return true;
            }
            catch (GuacamoleException failure) {
                return false;
            }
        }

        synchronized String proof() {
            return proof;
        }
    }

    private final class Group {
        final Original original;
        final ExtensionGateway gateway;
        final CookieClaims cookies;
        final LeaseTransferProtocol.Recipe transfers;
        final Map<UUID, Transport> participants = new HashMap<>();
        private final Object ordinaryDelivery = new Object();

        private UUID collaborationId;
        private long epoch;
        private CollaborationWire.Command currentCommand;
        private CollaborationWire.Command pendingPromotion;
        private Transport anchor;
        private volatile boolean promoted;
        private boolean frozen;
        private Long ownerAbsentSince;
        private boolean ownerTimedOut;
        private boolean timeoutAcknowledged;
        private long authObserved = Long.MIN_VALUE;
        private long ownerUntil;
        private long guestUntil;
        private ScheduledFuture<?> polling;
        private ScheduledFuture<?> expiring;
        private Retirement retirement;
        private boolean pollFailureLogged;
        private String lastCommandKind;
        private boolean anchorDeferredLogged;
        private boolean initialMapObservationStarted;
        private volatile boolean desktopWasMapped;
        private boolean legacyDisconnectSeen;
        private volatile boolean legacyDisconnectPublished;
        private volatile LegacyDisconnect pendingLegacyDisconnect;

        Group(UUID originalId, ExtensionGateway gateway, CookieClaims cookies,
                LeaseTransferProtocol.Recipe transfers) {
            this.gateway = gateway;
            this.cookies = cookies;
            this.transfers = transfers;
            this.original = new Original(this, originalId);
        }

        synchronized void watch() {
            if (polling == null)
                polling = poller.scheduleWithFixedDelay(this::poll, 0, 2000,
                        TimeUnit.MILLISECONDS);
        }

        synchronized void observeInitialMap() {
            if (initialMapObservationStarted || original.peer == null || !original.connected)
                return;
            initialMapObservationStarted = true;
            retirements.execute(() -> {
                if (original.peer.observe(original.guacdConnectionId)
                        == CollaborationGuacdSocket.Endpoint.DesktopState.MAPPED)
                    desktopWasMapped = true;
            });
        }

        private synchronized void forget() {
            polling.cancel(false);
            if (expiring != null)
                expiring.cancel(false);
            if (promoted || legacyDisconnectPublished)
                rememberTerminalEventId(original.transport.id);
            for (UUID id : participants.keySet()) {
                if (memberTunnels.remove(id) != null)
                    rememberTerminalEventId(id);
            }
            groups.remove(original.transport.id, this);
        }

        private void poll() {
            try {
                checkOwnerPresence();
                reportClosed();
                long started = System.nanoTime();
                CollaborationWire.Command command = pollWithPresence();
                if (command != null)
                    handle(command, started);
                reportOwnerTimeout();
                pollFailureLogged = false;
            }
            catch (Exception failure) {
                // The deadline runs on a separate executor. Retry observation
                // and receipt delivery at the next fixed poll, never a socket open.
                if (!pollFailureLogged) {
                    LOGGER.warn("REMOTE_OPS_COLLABORATION phase=POLL_FAILED reason={}",
                            safeFailure(failure));
                    pollFailureLogged = true;
                }
            }
        }

        private CollaborationWire.Command pollWithPresence() throws Exception {
            String presence = null;
            long currentEpoch;
            long remaining = 0;
            synchronized (this) {
                currentEpoch = epoch;
                if (promoted && !frozen && !ownerTimedOut && currentEpoch > 0) {
                    if (checkOwnerPresence()) {
                        presence = participants.values().stream().anyMatch(item ->
                                item.guest && item.frameConfirmed && item.isOpen()
                                        && item.epoch == currentEpoch) ? "both" : "owner";
                    }
                    else if (!ownerTimedOut && ownerAbsentSince != null) {
                        presence = "away";
                        remaining = TimeUnit.NANOSECONDS.toMillis(Math.max(0,
                                OWNER_GRACE_NANOS - (presenceClock.getAsLong() - ownerAbsentSince)));
                    }
                }
            }
            if (presence == null)
                return gateway.collaborationPoll(original.transport.id, runtimeId);
            return gateway.collaborationPoll(original.transport.id, runtimeId,
                    presence, currentEpoch, remaining);
        }

        private void handle(CollaborationWire.Command command, long observed) throws Exception {
            synchronized (this) {
                if (command.collaborationId == null) {
                    currentCommand = null;
                    if (collaborationId == null && original.transport.reported
                            && pendingLegacyDisconnect == null)
                        forget();
                    return;
                }
                if (!original.transport.id.equals(command.originalTunnelId)
                        || (collaborationId != null && !collaborationId.equals(command.collaborationId))
                        || command.epoch < epoch)
                    return;
                collaborationId = command.collaborationId;
                epoch = command.epoch;
                currentCommand = command;
                if (!command.kind.equals(lastCommandKind)) {
                    LOGGER.info("REMOTE_OPS_COLLABORATION phase=COMMAND kind={} owner_valid={} guest_valid={}",
                            command.kind, command.authorization.ownerValid,
                            command.authorization.guestValid);
                    lastCommandKind = command.kind;
                }
                refreshAuthorization(command.authorization, observed);
            }
            acknowledgePromotion(command);
            switch (command.kind) {
                case "prepare":
                    promote(command);
                    break;
                case "stop":
                case "control":
                case "leave":
                    closeTargets(command);
                    break;
                case "finished":
                    stopLocal();
                    synchronized (this) {
                        forget();
                    }
                    break;
                default:
                    break;
            }
        }

        private void promote(CollaborationWire.Command command) throws Exception {
            boolean closedFirst;
            synchronized (this) {
                closedFirst = !promoted && original.closing;
                if (anchor == null && command.anchorId != null && canPrepare(command)) {
                    Transport reserved = new Transport(command.anchorId, false, command.epoch);
                    anchor = reserved;
                    ScheduledFuture<?> setupTimeout = deadline.schedule(() -> {
                        synchronized (this) {
                            if (anchor == reserved && !promoted)
                                reserved.close();
                        }
                    }, ANCHOR_SETUP_SECONDS, TimeUnit.SECONDS);
                    drain.execute(() -> openAnchor(command, reserved, setupTimeout));
                }
                else if (!closedFirst && !promoted && anchor == null && !anchorDeferredLogged) {
                    LOGGER.warn("REMOTE_OPS_COLLABORATION phase=ANCHOR_DEFERRED original_ready={} "
                                    + "owner_fresh={} frozen={}",
                            original.connected && original.transport.isOpen(),
                            ownerUntil > System.nanoTime(), frozen);
                    anchorDeferredLogged = true;
                }
            }
            if (closedFirst && original.transport.proof() != null)
                deliver(original.transport, command.commandId, "original_closed", command.epoch,
                        null);
        }

        private void acknowledgePromotion(CollaborationWire.Command observed) throws Exception {
            CollaborationWire.Command pending;
            Transport attached;
            synchronized (this) {
                pending = pendingPromotion;
                if (pending == null || frozen || anchor == null || !anchor.isOpen()
                        || ownerUntil <= System.nanoTime()
                        || !pending.collaborationId.equals(observed.collaborationId)
                        || !pending.originalTunnelId.equals(observed.originalTunnelId)
                        || !anchor.id.equals(observed.anchorId)
                        || observed.epoch < pending.epoch || observed.stopGeneration != null)
                    return;
                // An accepted promotion may have lost its acknowledgement before
                // the next poll. Use the original command, never the new epoch
                // or a later control command, to obtain its idempotent receipt.
                if ("prepare".equals(observed.kind) ? !samePreparation(pending)
                        : !("none".equals(observed.kind) || "control".equals(observed.kind)
                                || "leave".equals(observed.kind)))
                    return;
                attached = anchor;
            }
            deliver(attached, pending.commandId, "promoted", pending.epoch, null);
            synchronized (this) {
                if (pendingPromotion == pending)
                    pendingPromotion = null;
            }
            LOGGER.info("REMOTE_OPS_COLLABORATION phase=PROMOTION_ACKNOWLEDGED");
            reportClosed();
        }

        private boolean samePreparation(CollaborationWire.Command expected) {
            return currentCommand != null && "prepare".equals(currentCommand.kind)
                    && expected.commandId != null && expected.commandId.equals(currentCommand.commandId)
                    && expected.collaborationId.equals(collaborationId)
                    && expected.epoch == epoch && expected.stopGeneration == null
                    && currentCommand.stopGeneration == null
                    && original.transport.id.equals(expected.originalTunnelId)
                    && groups.get(expected.originalTunnelId) == this
                    && java.util.Objects.equals(expected.anchorId, currentCommand.anchorId);
        }

        private boolean canPrepare(CollaborationWire.Command expected) {
            return samePreparation(expected) && !promoted && !frozen && !original.closing
                    && original.connected && original.transport.isOpen()
                    && original.guacdConnectionId != null && ownerUntil > System.nanoTime();
        }

        private void openAnchor(CollaborationWire.Command command, Transport reserved,
                ScheduledFuture<?> setupTimeout) {
            ScheduledFuture<?> pulse = null;
            boolean established = false;
            String phase = "ANCHOR_HANDSHAKE";
            try {
                String desktop;
                CollaborationGuacdSocket raw;
                synchronized (this) {
                    if (anchor != reserved || !canPrepare(command))
                        return;
                    desktop = original.guacdConnectionId;
                    raw = reserved.begin();
                }
                LOGGER.info("REMOTE_OPS_COLLABORATION phase=ANCHOR_HANDSHAKE_STARTED");
                ConfiguredGuacamoleSocket ready = raw.open(joinConfiguration(desktop, false,
                        transfers != null && transfers.enabled()),
                        original.display, original.peer);
                if (!desktop.equals(ready.getConnectionID()))
                    throw new GuacamoleException("Anchor ready binding differs");
                // SELECT on the bound endpoint found this exact desktop.
                desktopWasMapped = true;
                LOGGER.info("REMOTE_OPS_COLLABORATION phase=ANCHOR_HANDSHAKE_READY");
                phase = "ANCHOR_FIRST_FRAME";
                pulse = pulseAnchor(ready, reserved);
                raw.keepReadingUntilClose();
                awaitAnchorFrame(ready);
                Runnable cancelOrdinaryMonitor = null;
                synchronized (this) {
                    established = anchor == reserved && reserved.isOpen() && canPrepare(command);
                    if (established) {
                        pendingPromotion = command;
                        promoted = true;
                        cancelOrdinaryMonitor = original.cancelOrdinaryMonitor;
                        original.cancelOrdinaryMonitor = null;
                    }
                }
                if (cancelOrdinaryMonitor != null)
                    cancelOrdinaryMonitor.run();
                setupTimeout.cancel(false);
                LOGGER.info("REMOTE_OPS_COLLABORATION phase=ANCHOR_FIRST_FRAME established={}",
                        established);
                if (established) {
                    phase = "ANCHOR_DRAIN";
                    drainAnchor(ready);
                }
            }
            catch (GuacamoleException | RuntimeException failure) {
                if (reserved.proof() == null)
                    LOGGER.warn("REMOTE_OPS_COLLABORATION phase={} reason={}", phase,
                            safeFailure(failure));
            }
            finally {
                setupTimeout.cancel(false);
                if (pulse != null)
                    pulse.cancel(false);
                reserved.close();
                if (established)
                    stopLocal();
            }
        }

        private void awaitAnchorFrame(ConfiguredGuacamoleSocket socket) throws GuacamoleException {
            // guacd sends "ready" before adding a protocol user. A screen
            // sync is emitted only after the joined user receives a frame.
            GuacamoleInstruction instruction;
            while ((instruction = socket.getReader().readInstruction()) != null) {
                if ("sync".equals(instruction.getOpcode())) {
                    writeAnchorInstruction(socket, instruction);
                    return;
                }
                if ("error".equals(instruction.getOpcode())
                        || "disconnect".equals(instruction.getOpcode()))
                    break;
            }
            throw new GuacamoleException("The anchor ended before its first desktop frame");
        }

        private ScheduledFuture<?> pulseAnchor(ConfiguredGuacamoleSocket socket, Transport transport) {
            // The server can time out an idle user even during its first
            // display wait. Only harmless protocol NOPs are sent here.
            return pulses.scheduleWithFixedDelay(() -> {
                try {
                    writeAnchorInstruction(socket, new GuacamoleInstruction("nop"));
                }
                catch (GuacamoleException failure) {
                    transport.close();
                }
            }, 1, 3, TimeUnit.SECONDS);
        }

        private void drainAnchor(ConfiguredGuacamoleSocket socket) throws GuacamoleException {
            GuacamoleInstruction instruction;
            while ((instruction = socket.getReader().readInstruction()) != null) {
                if ("sync".equals(instruction.getOpcode()))
                    writeAnchorInstruction(socket, instruction);
            }
        }

        private void writeAnchorInstruction(ConfiguredGuacamoleSocket socket,
                GuacamoleInstruction instruction) throws GuacamoleException {
            synchronized (socket.getWriter()) {
                socket.getWriter().writeInstruction(instruction);
            }
        }

        synchronized boolean canAdmit(CollaborationWire.Grant grant, long now,
                boolean alreadyReserved) {
            boolean ownerPresent = checkOwnerPresence();
            return promoted && !frozen && !ownerTimedOut && anchor != null && anchor.isOpen()
                    && grant.collaborationId.equals(collaborationId)
                    && (transfers == null || grant.leaseId.equals(transfers.leaseId))
                    && grant.epoch >= epoch && ownerUntil > now
                    && (!grant.guest || (ownerPresent && guestUntil > now))
                    && grant.expiresAt.isAfter(java.time.Instant.now())
                    && (alreadyReserved || !participants.containsKey(grant.reservationId));
        }

        ParticipantTunnel openParticipant(CollaborationWire.Grant grant, CookieClaims browser,
                GuacamoleClientInformation information) throws GuacamoleException {
            Transport participant;
            boolean sharedDrive = (grant.writable || (grant.guest && grant.inputAllowed))
                    && transfers != null && transfers.enabled();
            synchronized (this) {
                if (!canAdmit(grant, System.nanoTime(), false))
                    throw new GuacamoleException("Participant admission is unavailable");
                participant = new Transport(grant.reservationId, grant.guest, grant.epoch);
                participants.put(participant.id, participant);
            }
            try {
                long started = System.nanoTime();
                CollaborationWire.Authorization authorization = gateway.collaborationReserve(
                        grant, browser);
                CollaborationGuacdSocket raw;
                GuacamoleConfiguration configuration;
                String expected;
                synchronized (this) {
                    refreshAuthorization(authorization, started);
                    if (!canAdmit(grant, System.nanoTime(), true))
                        throw new GuacamoleException("Participant admission expired");
                    expected = original.guacdConnectionId;
                    configuration = joinConfiguration(expected, grant.inputAllowed, sharedDrive);
                    raw = participant.begin();
                }
                ConfiguredGuacamoleSocket socket = raw.open(configuration,
                        displayInformation(information), original.peer);
                if (!expected.equals(socket.getConnectionID()) || !mayForward(participant))
                    throw new GuacamoleException("Participant desktop binding is unavailable");
                deadline.schedule(() -> {
                    synchronized (participant) {
                        if (!participant.frameConfirmed)
                            participant.close();
                    }
                }, 10000, TimeUnit.MILLISECONDS);
                GuacamoleSocket decorated;
                if (sharedDrive) {
                    LeaseTransferProtocol protocol = transfers.create(gateway, browser,
                            participant.id, runtimeId, grant.guest ? "guest" : "owner");
                    protocol.setDiagnosticConnectionGeneration(
                            LeaseTransferDiagnostics.generationDigest(participant.id.toString()));
                    CollaborationFileFilter filter = new CollaborationFileFilter(
                            () -> mayForward(participant), () -> participant.fileReady,
                            grant.inputAllowed,
                            () -> {
                                confirmParticipant(participant);
                                protocol.startCollaborationStatusMonitor();
                                participant.fileReady = true;
                            });
                    LeaseTransferSocket decoratedTransfer = protocol.decorate(socket, filter);
                    attachTransferSocket(participant, decoratedTransfer);
                    decorated = decoratedTransfer;
                }
                else {
                    CollaborationClipboard clipboard = new CollaborationClipboard();
                    decorated = new FilteredGuacamoleSocket(socket,
                            displayFilter(this, participant, clipboard, grant.inputAllowed),
                            instruction -> mayForward(participant)
                                    && ((grant.inputAllowed && (participant.frameConfirmed
                                    || "disconnect".equals(instruction.getOpcode()))
                                    && clipboard.accept(instruction, false, null, null))
                                    || allowedInput(instruction.getOpcode(),
                                            grant.inputAllowed && participant.frameConfirmed))
                                    ? instruction : null);
                }
                ParticipantTunnel tunnel = new ParticipantTunnel(this, participant, decorated);
                synchronized (this) {
                    if (!mayForward(participant))
                        throw new GuacamoleException("Participant admission expired");
                    memberTunnels.put(participant.id, tunnel);
                }
                return tunnel;
            }
            catch (Exception failure) {
                participant.close();
                throw new GuacamoleException("Could not join the original desktop", failure);
            }
        }

        private void confirmParticipant(Transport transport) throws GuacamoleException {
            try {
                if (!mayForward(transport))
                    throw new GuacamoleException("Collaboration authorization ended");
                deliver(transport, null, "opened", transport.epoch, null);
                synchronized (this) {
                    if (!mayForward(transport))
                        throw new GuacamoleException("Collaboration authorization ended");
                    transport.frameConfirmed = true;
                    if (!transport.guest)
                        checkOwnerPresence();
                }
            }
            catch (Exception failure) {
                transport.close();
                throw new GuacamoleException("Could not confirm participant desktop frame", failure);
            }
        }

        private synchronized boolean checkOwnerPresence() {
            if (!promoted || frozen || ownerTimedOut)
                return false;
            long now = presenceClock.getAsLong();
            if (ownerAbsentSince != null && now - ownerAbsentSince >= OWNER_GRACE_NANOS) {
                ownerTimedOut = true;
                stopLocal();
                return false;
            }
            if (original.connected && !original.closing && original.transport.isOpen()) {
                ownerAbsentSince = null;
                return true;
            }
            for (Transport participant : participants.values()) {
                if (!participant.guest && participant.frameConfirmed && participant.isOpen()
                        && participant.epoch == epoch) {
                    ownerAbsentSince = null;
                    return true;
                }
            }
            if (ownerAbsentSince == null)
                ownerAbsentSince = now;
            for (Transport participant : participants.values()) {
                if (participant.guest)
                    participant.close();
            }
            return false;
        }

        private void reportOwnerTimeout() throws Exception {
            long currentEpoch;
            synchronized (this) {
                if (!ownerTimedOut || timeoutAcknowledged || currentCommand == null
                        || currentCommand.stopGeneration != null || "finished".equals(currentCommand.kind))
                    return;
                currentEpoch = epoch;
            }
            deliver(original.transport, null, "owner_timeout", currentEpoch, null);
            timeoutAcknowledged = true;
        }

        private synchronized boolean mayForward(Transport transport) {
            long now = System.nanoTime();
            boolean ownerPresent = checkOwnerPresence();
            return !frozen && !ownerTimedOut && transport.isOpen() && ownerUntil > now
                    && (!transport.guest || (ownerPresent && guestUntil > now));
        }

        private synchronized void refreshAuthorization(CollaborationWire.Authorization authorization,
                long observed) {
            if (frozen || observed <= authObserved)
                return;
            authObserved = observed;
            ownerUntil = observed + TimeUnit.MILLISECONDS.toNanos(
                    authorization.ownerValid ? authorization.ownerMaxAgeMillis : 0);
            guestUntil = observed + TimeUnit.MILLISECONDS.toNanos(
                    authorization.guestValid ? authorization.guestMaxAgeMillis : 0);
            if (expiring != null)
                expiring.cancel(false);
            long delay = Math.min(ownerUntil, guestUntil) - System.nanoTime();
            expiring = deadline.schedule(this::checkDeadlines, Math.max(0, delay),
                    TimeUnit.NANOSECONDS);
        }

        private synchronized void checkDeadlines() {
            long now = System.nanoTime();
            if (ownerUntil <= now) {
                stopLocal();
                return;
            }
            if (guestUntil <= now) {
                for (Transport participant : participants.values()) {
                    if (participant.guest)
                        participant.close();
                }
                expiring = deadline.schedule(this::checkDeadlines, ownerUntil - now,
                        TimeUnit.NANOSECONDS);
            }
        }

        private synchronized void stopLocal() {
            frozen = true;
            original.beginClosing();
            original.transport.close();
            if (anchor != null)
                anchor.close();
            for (Transport participant : participants.values())
                participant.close();
        }

        private void closeTargets(CollaborationWire.Command command) throws Exception {
            if ("stop".equals(command.kind))
                stopLocal();
            ArrayList<Transport> closing = new ArrayList<>();
            synchronized (this) {
                for (UUID id : command.closeTransports) {
                    Transport transport;
                    if (original.transport.id.equals(id)) {
                        original.beginClosing();
                        transport = original.transport;
                    }
                    else if (anchor != null && anchor.id.equals(id)) {
                        transport = anchor;
                    }
                    else {
                        transport = participants.computeIfAbsent(id,
                                key -> new Transport(key, false, command.epoch));
                    }
                    // Install a local fence for each reservation before making
                    // any network requests to report its closure.
                    transport.close();
                    closing.add(transport);
                }
            }
            Exception deliveryFailure = null;
            for (Transport transport : closing) {
                String proof = transport.proof();
                if (proof != null) {
                    try {
                        deliver(transport, command.commandId, proof, command.epoch,
                                command.stopGeneration);
                    }
                    catch (Exception failure) {
                        deliveryFailure = failure;
                    }
                }
            }
            if ("stop".equals(command.kind) && closing.stream().allMatch(item -> item.proof() != null))
                observeRetirement(command);
            if (deliveryFailure != null)
                throw deliveryFailure;
        }

        private synchronized void observeRetirement(CollaborationWire.Command command) {
            if (command.commandId == null || command.stopGeneration == null || original.peer == null
                    || original.transport.proof() == null || original.guacdConnectionId == null)
                return;
            if (retirement == null)
                retirement = new Retirement(command);
            Retirement observation = retirement;
            if (observation.matches(command) && !observation.inFlight && !observation.acknowledged) {
                if (!observation.proven) {
                    long now = System.nanoTime();
                    if (now - observation.alertAt >= 0 && !observation.alerted) {
                        LOGGER.warn("REMOTE_OPS_COLLABORATION phase=RETIREMENT_UNKNOWN last_state={}",
                                observation.lastState);
                        observation.alerted = true;
                    }
                    if (now - observation.nextCheck < 0)
                        return;
                    observation.nextCheck = now + observation.interval;
                    observation.interval = Math.min(RETIREMENT_RECHECK_NANOS, observation.interval * 2);
                }
                observation.inFlight = true;
                retirements.execute(() -> observeRetirement(observation));
            }
        }

        private void observeRetirement(Retirement observation) {
            try {
                if (!observation.proven) {
                    CollaborationGuacdSocket.Endpoint.DesktopState desktop =
                            original.peer.observe(original.guacdConnectionId);
                    synchronized (this) {
                        observation.lastState = desktop;
                        if (desktop == CollaborationGuacdSocket.Endpoint.DesktopState.MAPPED)
                            desktopWasMapped = true;
                        if (desktopWasMapped && desktop == CollaborationGuacdSocket.Endpoint.DesktopState.NOT_FOUND)
                            observation.proven = true;
                    }
                }
                synchronized (this) {
                    if (currentCommand == null || !"stop".equals(currentCommand.kind)
                            || !observation.matches(currentCommand) || groups.get(original.transport.id) != this)
                        return;
                }
                if (observation.proven) {
                    deliver(original.transport, observation.command.commandId, "desktop_retired",
                            observation.command.epoch, observation.command.stopGeneration);
                    observation.acknowledged = true;
                    LOGGER.info("REMOTE_OPS_COLLABORATION phase=RETIREMENT_ACKNOWLEDGED");
                }
            }
            catch (Exception failure) {
                LOGGER.warn("REMOTE_OPS_COLLABORATION phase=RETIREMENT_RECEIPT_PENDING reason={}",
                        safeFailure(failure));
            }
            finally {
                synchronized (this) {
                    observation.inFlight = false;
                }
            }
        }

        private void reportClosed() {
            ArrayList<Transport> closed;
            synchronized (this) {
                closed = new ArrayList<>(participants.values());
                if (anchor != null)
                    closed.add(anchor);
                closed.add(original.transport);
            }
            for (Transport transport : closed) {
                String proof = transport.proof();
                if (proof == null)
                    continue;
                boolean notifyLegacy = false;
                if (transport == original.transport) {
                    synchronized (this) {
                        // Preserve the first-frame/terminal-event order even
                        // when the original socket closed before the next poll.
                        // Exact stop commands can still collect this proof.
                        if (pendingPromotion != null)
                            continue;
                        notifyLegacy = !promoted;
                    }
                }
                try {
                    if (notifyLegacy) {
                        reportOrdinaryClose();
                    }
                    else if (!transport.reported) {
                        deliver(transport, null, proof, transport.epoch, null);
                        transport.reported = true;
                    }
                }
                catch (Exception ignored) {
                    // Another receipt, including the scoped stop command, may
                    // be possible even if this spontaneous receipt must wait.
                }
            }
        }

        private void queueLegacyDisconnect(LegacyDisconnect event) {
            synchronized (ordinaryDelivery) {
                if (!legacyDisconnectSeen) {
                    pendingLegacyDisconnect = event;
                    legacyDisconnectSeen = true;
                }
            }
        }

        private void reportOrdinaryClose() throws Exception {
            Transport transport = original.transport;
            synchronized (ordinaryDelivery) {
                String proof = transport.proof();
                if (proof == null)
                    return;
                if (!transport.reported) {
                    gateway.collaborationOrdinaryEnd(cookies, runtimeId, transport.id, proof);
                    transport.reported = true;
                }
                if (pendingLegacyDisconnect != null) {
                    // This is the actual browser's terminal event, held until
                    // the physical witness is acknowledged. Delivery uses the
                    // listener's existing bounded terminal retry contract.
                    try {
                        pendingLegacyDisconnect.deliver();
                        legacyDisconnectPublished = true;
                    }
                    finally {
                        pendingLegacyDisconnect = null;
                    }
                }
            }
        }

        void deliver(Transport transport, UUID command, String kind, long observedEpoch,
                UUID stop) throws Exception {
            UUID id;
            synchronized (this) {
                id = collaborationId;
            }
            if (id == null)
                return;
            gateway.collaborationReceipt(new CollaborationWire.Receipt(id, runtimeId, command,
                    observedEpoch, kind, transport.id, stop));
        }
    }

    private static String safeFailure(Exception failure) {
        if (failure instanceof HttpGatewayClient.HttpStatusException)
            return "HTTP_" + ((HttpGatewayClient.HttpStatusException) failure).statusCode();
        return failure.getClass().getSimpleName();
    }

    private static final class Retirement {
        final CollaborationWire.Command command;
        long nextCheck = System.nanoTime();
        final long alertAt = nextCheck + RETIREMENT_ALERT_NANOS;
        long interval = TimeUnit.SECONDS.toNanos(2);
        CollaborationGuacdSocket.Endpoint.DesktopState lastState =
                CollaborationGuacdSocket.Endpoint.DesktopState.UNKNOWN;
        boolean inFlight;
        boolean proven;
        boolean acknowledged;
        boolean alerted;

        Retirement(CollaborationWire.Command command) {
            this.command = command;
        }

        boolean matches(CollaborationWire.Command incoming) {
            return command.collaborationId.equals(incoming.collaborationId)
                    && command.originalTunnelId.equals(incoming.originalTunnelId)
                    && command.commandId.equals(incoming.commandId)
                    && command.stopGeneration.equals(incoming.stopGeneration)
                    && command.epoch == incoming.epoch
                    && command.closeTransports.equals(incoming.closeTransports);
        }
    }
}
