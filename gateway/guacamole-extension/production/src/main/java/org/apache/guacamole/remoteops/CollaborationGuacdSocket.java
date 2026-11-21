package org.apache.guacamole.remoteops;

import java.io.IOException;
import java.io.InputStreamReader;
import java.io.OutputStreamWriter;
import java.net.InetAddress;
import java.net.InetSocketAddress;
import java.net.Socket;
import java.nio.charset.StandardCharsets;
import org.apache.guacamole.GuacamoleException;
import org.apache.guacamole.GuacamoleServerException;
import org.apache.guacamole.io.GuacamoleReader;
import org.apache.guacamole.io.GuacamoleWriter;
import org.apache.guacamole.io.ReaderGuacamoleReader;
import org.apache.guacamole.io.WriterGuacamoleWriter;
import org.apache.guacamole.net.GuacamoleSocket;
import org.apache.guacamole.protocol.ConfiguredGuacamoleSocket;
import org.apache.guacamole.protocol.GuacamoleClientInformation;
import org.apache.guacamole.protocol.GuacamoleConfiguration;
import org.apache.guacamole.protocol.GuacamoleInstruction;
import org.apache.guacamole.protocol.GuacamoleStatus;

/** Owns a tracked closeable handle before connecting or entering the guacd handshake. */
final class CollaborationGuacdSocket implements GuacamoleSocket {

    static final String SHARED_DRIVE_ARGUMENT = "remoteops-shared-drive";
    private final Socket transport = new Socket();
    private GuacamoleReader reader;
    private GuacamoleWriter writer;

    ConfiguredGuacamoleSocket open(GuacamoleConfiguration configuration,
            GuacamoleClientInformation information) throws GuacamoleException {
        try {
            String host = configuration.getParameter("guacd-host");
            if (host == null || host.trim().isEmpty())
                host = "guacd";
            String portSetting = configuration.getParameter("guacd-port");
            int port = portSetting == null || portSetting.trim().isEmpty()
                    ? 4822 : Integer.parseInt(portSetting.trim());
            return openAt(configuration, information, new InetSocketAddress(host, port), null);
        }
        catch (IllegalArgumentException failure) {
            throw new GuacamoleServerException("Invalid guacd address", failure);
        }
    }

    ConfiguredGuacamoleSocket open(GuacamoleConfiguration configuration,
            GuacamoleClientInformation information, Endpoint peer) throws GuacamoleException {
        return openAt(configuration, information, peer.remote, peer.local);
    }

    private ConfiguredGuacamoleSocket openAt(GuacamoleConfiguration configuration,
            GuacamoleClientInformation information, InetSocketAddress remote, InetAddress local)
            throws GuacamoleException {
        try {
            if (local != null)
                transport.bind(new InetSocketAddress(local, 0));
            transport.connect(remote, 15000);
            transport.setSoTimeout(15000);
            transport.setTcpNoDelay(true);
            InputStreamReader input = new InputStreamReader(
                    transport.getInputStream(), StandardCharsets.UTF_8);
            if ("true".equals(configuration.getParameter(SHARED_DRIVE_ARGUMENT))) {
                reader = new ReaderGuacamoleReader(input) {
                    private boolean checked;

                    @Override
                    public GuacamoleInstruction readInstruction() throws GuacamoleException {
                        GuacamoleInstruction instruction = super.readInstruction();
                        if (!checked) {
                            requireSharedDriveSupport(instruction);
                            checked = true;
                        }
                        return instruction;
                    }
                };
            }
            else {
                reader = new ReaderGuacamoleReader(input);
            }
            writer = new WriterGuacamoleWriter(new OutputStreamWriter(
                    transport.getOutputStream(), StandardCharsets.UTF_8));
        }
        catch (IOException | IllegalArgumentException failure) {
            throw new GuacamoleServerException("Unable to open the tracked guacd transport", failure);
        }
        return new ConfiguredGuacamoleSocket(this, configuration, information);
    }

    static void requireSharedDriveSupport(GuacamoleInstruction response)
            throws GuacamoleException {
        if (response == null || !"args".equals(response.getOpcode())
                || !response.getArgs().contains(SHARED_DRIVE_ARGUMENT))
            throw new GuacamoleServerException("Shared Drive support is unavailable on this peer");
    }

    Endpoint boundEndpoint() {
        return new Endpoint(transport.getLocalAddress(),
                (InetSocketAddress) transport.getRemoteSocketAddress());
    }

    void keepReadingUntilClose() throws GuacamoleException {
        try {
            transport.setSoTimeout(0);
        }
        catch (IOException failure) {
            throw new GuacamoleServerException("Could not retain the anchor transport", failure);
        }
    }

    /** Numeric pair captured from the original TCP socket. The Compose peer is direct guacd. */
    static final class Endpoint {
        enum DesktopState { MAPPED, NOT_FOUND, UNKNOWN }

        private static final int OBSERVATION_TIMEOUT_MILLIS = 800;

        private final InetAddress local;
        private final InetSocketAddress remote;

        private Endpoint(InetAddress local, InetSocketAddress remote) {
            this.local = local;
            this.remote = remote;
        }

        DesktopState observe(String desktop) {
            // guacd creates a new client for protocol names and looks up
            // existing clients only for '$' identifiers. Never allow the
            // retirement observation to start or join a desktop.
            if (!isDesktopIdentifier(desktop))
                return DesktopState.UNKNOWN;
            try (Socket probe = new Socket()) {
                probe.bind(new InetSocketAddress(local, 0));
                probe.connect(remote, OBSERVATION_TIMEOUT_MILLIS);
                probe.setSoTimeout(OBSERVATION_TIMEOUT_MILLIS);
                GuacamoleWriter requests = new WriterGuacamoleWriter(new OutputStreamWriter(
                        probe.getOutputStream(), StandardCharsets.UTF_8));
                GuacamoleReader responses = new ReaderGuacamoleReader(new InputStreamReader(
                        probe.getInputStream(), StandardCharsets.UTF_8));
                requests.writeInstruction(new GuacamoleInstruction("select", desktop));
                GuacamoleInstruction reply = responses.readInstruction();
                if (reply != null && "args".equals(reply.getOpcode()))
                    return DesktopState.MAPPED;
                // A previously mapped connection is removed after waitpid().
                if (reply != null && "error".equals(reply.getOpcode())
                        && reply.getArgs().size() == 2
                        && Integer.toString(GuacamoleStatus.RESOURCE_NOT_FOUND.getGuacamoleStatusCode())
                                .equals(reply.getArgs().get(1)))
                    return DesktopState.NOT_FOUND;
                return DesktopState.UNKNOWN;
            }
            catch (IOException | GuacamoleException unknown) {
                return DesktopState.UNKNOWN;
            }
        }
    }

    static boolean isDesktopIdentifier(String desktop) {
        return desktop != null && desktop.matches("\\$[a-zA-Z0-9-]{1,128}");
    }

    @Override
    public GuacamoleReader getReader() {
        return reader;
    }

    @Override
    public GuacamoleWriter getWriter() {
        return writer;
    }

    @Override
    public boolean isOpen() {
        return transport.isConnected() && !transport.isClosed();
    }

    @Override
    public void close() throws GuacamoleException {
        try {
            transport.close();
        }
        catch (IOException failure) {
            throw new GuacamoleServerException("Could not close the tracked guacd transport", failure);
        }
    }
}
