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

    @Override
    public GuacamoleTunnel connect(GuacamoleClientInformation clientInformation,
            Map<String, String> tokens) throws GuacamoleException {
        UUID guacamoleSessionId = UUID.randomUUID();
        GuacamoleSocket rawSocket = socketFactory.open(getConfiguration());
        ConfiguredGuacamoleSocket configuredSocket = new ConfiguredGuacamoleSocket(
                rawSocket, getConfiguration(), clientInformation == null
                        ? new GuacamoleClientInformation() : clientInformation);
        LeaseTransferProtocol transferProtocol = protocolFactory.create(guacamoleSessionId);
        if (transferProtocol == null)
            throw new GuacamoleException("lease transfer protocol is unavailable");
        transferProtocol.setDiagnosticConnectionGeneration(
                LeaseTransferDiagnostics.generationDigest(guacamoleSessionId.toString()));
        GuacamoleSocket decoratedSocket = transferProtocol.decorate(configuredSocket);
        activeConnections.incrementAndGet();
        lastActive = new Date();
        return new LeaseTransferTunnel(decoratedSocket, activeConnections, guacamoleSessionId);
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
        private final AtomicBoolean counted = new AtomicBoolean(true);

        private LeaseTransferTunnel(GuacamoleSocket socket, AtomicInteger activeConnections,
                UUID guacamoleSessionId) {
            super(socket);
            this.activeConnections = activeConnections;
            this.guacamoleSessionId = guacamoleSessionId;
        }

        @Override
        public UUID getUUID() {
            return guacamoleSessionId;
        }

        @Override
        public void close() throws GuacamoleException {
            try {
                // SimpleGuacamoleTunnel closes only this decorated socket;
                // its owner removes this live registration without touching
                // sibling tunnels on the same protocol instance.
                super.close();
            }
            finally {
                if (counted.compareAndSet(true, false))
                    activeConnections.decrementAndGet();
            }
        }
    }
}
