package org.apache.guacamole.remoteops;

import java.util.Collections;
import java.util.Date;
import java.util.Map;
import java.util.UUID;
import java.util.concurrent.atomic.AtomicInteger;
import java.util.concurrent.atomic.AtomicBoolean;
import org.apache.guacamole.GuacamoleException;
import org.apache.guacamole.net.GuacamoleSocket;
import org.apache.guacamole.net.GuacamoleTunnel;
import org.apache.guacamole.net.InetGuacamoleSocket;
import org.apache.guacamole.net.SimpleGuacamoleTunnel;
import org.apache.guacamole.net.auth.AbstractConnection;
import org.apache.guacamole.protocol.ConfiguredGuacamoleSocket;
import org.apache.guacamole.protocol.GuacamoleClientInformation;
import org.apache.guacamole.protocol.GuacamoleConfiguration;

/**
 * Production connection which performs the normal Guacamole configuration
 * handshake, then wraps the resulting socket with the lease transfer
 * protocol decorator.
 */
public final class LeaseTransferConnection extends AbstractConnection {

    @FunctionalInterface
    interface SocketFactory {
        GuacamoleSocket open(GuacamoleConfiguration configuration) throws GuacamoleException;
    }

    @FunctionalInterface
    interface ProtocolFactory {
        LeaseTransferProtocol create(UUID guacamoleSessionId);
    }

    private final SocketFactory socketFactory;
    private final ProtocolFactory protocolFactory;
    private final ExtensionGateway gateway;
    private final CookieClaims cookies;
    private final boolean trackCollaboration;
    private final LeaseTransferProtocol.Recipe productionTransfers;
    private final ConnectionCatalog catalog;
    private final String launchReference;
    private final String approvedId;
    private final AtomicInteger activeConnections = new AtomicInteger();
    private volatile Map<String, String> attributes = Collections.emptyMap();
    private volatile Date lastActive;

    LeaseTransferConnection(
            String identifier,
            String name,
            GuacamoleConfiguration configuration,
            LeaseTransferProtocol transferProtocol) {
        this(identifier, name, configuration, guacamoleSessionId -> transferProtocol,
                LeaseTransferConnection::openGuacdSocket);
    }

    LeaseTransferConnection(
            String identifier,
            String name,
            GuacamoleConfiguration configuration,
            LeaseTransferProtocol transferProtocol,
            SocketFactory socketFactory) {
        this(identifier, name, configuration, guacamoleSessionId -> transferProtocol,
                socketFactory);
    }

    LeaseTransferConnection(
            String identifier,
            String name,
            GuacamoleConfiguration configuration,
            ProtocolFactory protocolFactory) {
        this(identifier, name, configuration, protocolFactory,
                LeaseTransferConnection::openGuacdSocket);
    }

    LeaseTransferConnection(
            String identifier,
            String name,
            GuacamoleConfiguration configuration,
            ProtocolFactory protocolFactory,
            SocketFactory socketFactory) {
        this(identifier, name, configuration, protocolFactory, socketFactory, null, null,
                false, null, null, null);
    }

    LeaseTransferConnection(
            String identifier,
            String name,
            GuacamoleConfiguration configuration,
            LeaseTransferProtocol.Recipe productionTransfers,
            ExtensionGateway gateway,
            CookieClaims cookies,
            boolean trackCollaboration,
            ConnectionCatalog catalog,
            String launchReference) {
        this(identifier, name, configuration, transport -> productionTransfers.create(gateway,
                cookies, transport, null, productionTransfers.ownerId),
                LeaseTransferConnection::openGuacdSocket,
                gateway, cookies, trackCollaboration,
                productionTransfers, catalog, launchReference);
    }

    private LeaseTransferConnection(
            String identifier,
            String name,
            GuacamoleConfiguration configuration,
            ProtocolFactory protocolFactory,
            SocketFactory socketFactory,
            ExtensionGateway gateway,
            CookieClaims cookies,
            boolean trackCollaboration,
            LeaseTransferProtocol.Recipe productionTransfers,
            ConnectionCatalog catalog,
            String launchReference) {
        if (identifier == null || name == null || configuration == null || protocolFactory == null
                || socketFactory == null)
            throw new IllegalArgumentException("lease transfer connection arguments are required");
        setIdentifier(identifier);
        setName(name);
        // Guacamole's ConnectionGroupTree attaches a connection to the
        // requested group using this public parent identifier.  The formal
        // directory is flat, so its only visible connection belongs under
        // the standard ROOT group.
        setParentIdentifier("ROOT");
        setConfiguration(new GuacamoleConfiguration(configuration));
        this.protocolFactory = protocolFactory;
        this.socketFactory = socketFactory;
        this.gateway = gateway;
        this.cookies = cookies;
        this.trackCollaboration = trackCollaboration;
        this.productionTransfers = productionTransfers;
        this.catalog = catalog;
        this.launchReference = launchReference;
        this.approvedId = identifier;
    }

    @Override
    public Map<String, String> getAttributes() {
        return attributes;
    }

    @Override
    public void setAttributes(Map<String, String> attributes) {
        this.attributes = attributes == null
                ? Collections.<String, String>emptyMap()
                : Collections.unmodifiableMap(attributes);
    }

    @Override
    public int getActiveConnections() {
        return activeConnections.get();
    }

    GuacamoleConfiguration configurationForOpen() throws GuacamoleException {
        GuacamoleConfiguration selected = getConfiguration();
        if (catalog != null && catalog.dynamic()) {
            GuacamoleConfiguration current = catalog.configurationFor(approvedId);
            if (current == null)
                throw new GuacamoleException("Connection settings unavailable");
            productionTransfers.policy.apply(current);
            if (!current.getProtocol().equals(selected.getProtocol())
                    || !current.getParameters().equals(selected.getParameters()))
                throw new GuacamoleException("Connection settings changed");
            selected = current;
        }
        return selected;
    }

    @Override
    public GuacamoleTunnel connect(GuacamoleClientInformation clientInformation,
            Map<String, String> tokens) throws GuacamoleException {
        UUID guacamoleSessionId = UUID.randomUUID();
        GuacamoleClientInformation information = clientInformation == null
                ? new GuacamoleClientInformation() : clientInformation;
        CollaborationRuntime.Original original = !trackCollaboration ? null
                : CollaborationRuntime.INSTANCE.reserveOriginal(guacamoleSessionId,
                        gateway, cookies, productionTransfers);
        GuacamoleSocket socket = null;
        try {
            GuacamoleConfiguration selected;
            if (productionTransfers != null) {
                // Never mutate the redeemed catalog or use a caller-supplied host.
                // A failed lookup also retires a reserved collaboration transport.
                String host;
                try {
                    host = gateway.guestEndpoint(cookies, productionTransfers.leaseId, approvedId,
                            catalog.getDigest(), launchReference);
                }
                catch (Exception failure) {
                    throw new GuacamoleException("RDP endpoint unavailable");
                }
                selected = new GuacamoleConfiguration(configurationForOpen());
                if (host == null || !"rdp".equals(selected.getProtocol()))
                    throw new GuacamoleException("RDP endpoint unavailable");
                if (!host.isEmpty())
                    selected.setParameter("hostname", host);
            }
            else {
                selected = configurationForOpen();
            }
            if (original == null) {
                socket = socketFactory.open(selected);
                socket = new ConfiguredGuacamoleSocket(socket, selected, information);
            }
            else {
                socket = original.open(selected, information);
            }
            LeaseTransferProtocol transferProtocol = original == null
                    ? protocolFactory.create(guacamoleSessionId) : original.createTransfers();
            if (transferProtocol == null)
                throw new GuacamoleException("lease transfer protocol is unavailable");
            transferProtocol.setDiagnosticConnectionGeneration(
                    LeaseTransferDiagnostics.generationDigest(guacamoleSessionId.toString()));
            LeaseTransferSocket decoratedSocket = transferProtocol.decorate(socket);
            if (original != null)
                original.attachTransfers(decoratedSocket);
            activeConnections.incrementAndGet();
            lastActive = new Date();
            return new LeaseTransferTunnel(decoratedSocket, activeConnections, guacamoleSessionId,
                    original);
        }
        catch (GuacamoleException | RuntimeException failure) {
            if (original != null)
                original.close();
            else if (socket != null)
                socket.close();
            throw failure;
        }
    }

    @Override
    public Date getLastActive() {
        return lastActive == null ? null : new Date(lastActive.getTime());
    }

    private static GuacamoleSocket openGuacdSocket(GuacamoleConfiguration configuration)
            throws GuacamoleException {
        String host = configuration.getParameter("guacd-host");
        if (host == null || host.trim().isEmpty())
            // Guacamole and guacd run as separate Compose services.
            // A loopback fallback would point at the Guacamole container itself
            // and silently bypass the declared guacd service boundary.
            host = "guacd";
        String portValue = configuration.getParameter("guacd-port");
        int port = 4822;
        if (portValue != null && !portValue.trim().isEmpty()) {
            try {
                port = Integer.parseInt(portValue.trim());
            }
            catch (NumberFormatException exception) {
                throw new GuacamoleException("Invalid guacd port", exception);
            }
        }
        if (port < 1 || port > 65535)
            throw new GuacamoleException("Invalid guacd port");
        return new InetGuacamoleSocket(host, port);
    }

    private static final class LeaseTransferTunnel extends SimpleGuacamoleTunnel {
        private final AtomicInteger activeConnections;
        private final UUID guacamoleSessionId;
        private final CollaborationRuntime.Original original;
        private final AtomicBoolean counted = new AtomicBoolean(true);

        private LeaseTransferTunnel(GuacamoleSocket socket, AtomicInteger activeConnections,
                UUID guacamoleSessionId, CollaborationRuntime.Original original) {
            super(socket);
            this.activeConnections = activeConnections;
            this.guacamoleSessionId = guacamoleSessionId;
            this.original = original;
        }

        @Override
        public UUID getUUID() {
            return guacamoleSessionId;
        }

        @Override
        public void close() throws GuacamoleException {
            try {
                if (original == null)
                    super.close();
                else
                    original.close();
            }
            finally {
                if (counted.compareAndSet(true, false))
                    activeConnections.decrementAndGet();
            }
        }
    }
}
