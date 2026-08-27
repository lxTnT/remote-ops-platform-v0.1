/* FE012-04 POC ONLY. */
package org.apache.guacamole.remoteops.poc;

import org.apache.guacamole.GuacamoleException;
import org.apache.guacamole.form.Form;
import org.apache.guacamole.net.auth.AbstractUserContext;
import org.apache.guacamole.net.auth.AuthenticationProvider;
import org.apache.guacamole.net.auth.Connection;
import org.apache.guacamole.net.auth.Directory;
import org.apache.guacamole.net.auth.User;
import org.apache.guacamole.net.auth.UserContext;
import org.apache.guacamole.net.auth.simple.SimpleDirectory;

import java.util.Collection;
import java.util.Collections;

/**
 * POC user context.  Unlike SimpleUserContext this directory contains the
 * connection implementation that decorates the real guacd socket.
 */
public final class Fe01204UserContext extends AbstractUserContext {

    private final AuthenticationProvider authenticationProvider;
    private final User user;
    private final Directory<Connection> connectionDirectory;

    Fe01204UserContext(
            AuthenticationProvider authenticationProvider,
            User user,
            Connection connection) {
        if (authenticationProvider == null || user == null || connection == null)
            throw new IllegalArgumentException("POC user context arguments are required");
        this.authenticationProvider = authenticationProvider;
        this.user = user;
        this.connectionDirectory = new SimpleDirectory<Connection>(connection);
    }

    @Override
    public User self() {
        return user;
    }

    @Override
    public Object getResource() throws GuacamoleException {
        return null;
    }

    @Override
    public AuthenticationProvider getAuthenticationProvider() {
        return authenticationProvider;
    }

    @Override
    public Directory<Connection> getConnectionDirectory() throws GuacamoleException {
        return connectionDirectory;
    }

    @Override
    public Collection<Form> getUserAttributes() {
        return Collections.emptyList();
    }

    @Override
    public Collection<Form> getUserGroupAttributes() {
        return Collections.emptyList();
    }

    @Override
    public Collection<Form> getConnectionAttributes() {
        return Collections.emptyList();
    }

    @Override
    public Collection<Form> getConnectionGroupAttributes() {
        return Collections.emptyList();
    }

    @Override
    public Collection<Form> getSharingProfileAttributes() {
        return Collections.emptyList();
    }

    @Override
    public UserContext getPrivileged() {
        return this;
    }
}
