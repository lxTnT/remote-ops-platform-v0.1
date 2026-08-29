/* FE012-04 POC ONLY. */
package org.apache.guacamole.remoteops.poc;

import java.util.Collections;
import java.util.Date;
import java.util.Map;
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
 * POC connection which performs the normal Guacamole configuration handshake,
 * then wraps the resulting socket with the exact transfer protocol decorator.
 */
public final class Fe01204Connection extends AbstractConnection {

    @FunctionalInterface
    interface SocketFactory {
        GuacamoleSocket open(GuacamoleConfiguration configuration) throws GuacamoleException;
    }

    private final SocketFactory socketFactory;
    private final Fe01204TransferProtocol transferProtocol;
    private final AtomicInteger activeConnections = new AtomicInteger();
    private volatile Map<String, String> attributes = Collections.emptyMap();
    private volatile Date lastActive;

    Fe01204Connection(
            String identifier,
            String name,
            GuacamoleConfiguration configuration,
            Fe01204TransferProtocol transferProtocol) {
        this(identifier, name, configuration, transferProtocol, Fe01204Connection::openGuacdSocket);
    }

    Fe01204Connection(
            String identifier,
            String name,
            GuacamoleConfiguration configuration,
            Fe01204TransferProtocol transferProtocol,
            SocketFactory socketFactory) {
        if (identifier == null || name == null || configuration == null || transferProtocol == null
                || socketFactory == null)
            throw new IllegalArgumentException("POC connection arguments are required");
        setIdentifier(identifier);
        setName(name);
        // Guacamole's ConnectionGroupTree attaches a connection to the
        // requested group using this public parent identifier.  The POC
        // directory is flat, so its only visible connection belongs under
        // the standard ROOT group.
        setParentIdentifier("ROOT");
        setConfiguration(new GuacamoleConfiguration(configuration));
        this.transferProtocol = transferProtocol;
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
        GuacamoleSocket rawSocket = socketFactory.open(getConfiguration());
        ConfiguredGuacamoleSocket configuredSocket = new ConfiguredGuacamoleSocket(
                rawSocket, getConfiguration(), clientInformation == null
                        ? new GuacamoleClientInformation() : clientInformation);
        GuacamoleSocket decoratedSocket = transferProtocol.decorate(configuredSocket);
        activeConnections.incrementAndGet();
        lastActive = new Date();
        return new Fe01204Tunnel(decoratedSocket, activeConnections);
    }

    @Override
    public Date getLastActive() {
        return lastActive == null ? null : new Date(lastActive.getTime());
    }

    private static GuacamoleSocket openGuacdSocket(GuacamoleConfiguration configuration)
            throws GuacamoleException {
        String host = configuration.getParameter("guacd-host");
        if (host == null || host.trim().isEmpty())
            // The POC runs Guacamole and guacd as separate Compose services.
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
                throw new GuacamoleException("Invalid POC guacd port", exception);
            }
        }
        if (port < 1 || port > 65535)
            throw new GuacamoleException("Invalid POC guacd port");
        return new InetGuacamoleSocket(host, port);
    }

    private static final class Fe01204Tunnel extends SimpleGuacamoleTunnel {
        private final AtomicInteger activeConnections;
        private final AtomicBoolean counted = new AtomicBoolean(true);

        private Fe01204Tunnel(GuacamoleSocket socket, AtomicInteger activeConnections) {
            super(socket);
            this.activeConnections = activeConnections;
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
