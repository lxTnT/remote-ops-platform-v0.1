package org.apache.guacamole.remoteops;

import java.io.ByteArrayInputStream;
import java.nio.charset.StandardCharsets;
import org.apache.guacamole.protocol.GuacamoleConfiguration;
import org.junit.Assert;
import org.junit.Test;

public class ConnectionCatalogTest {

    @Test
    public void exposesExactlyOneConfiguredConnection() throws Exception {
        ConnectionCatalog catalog = ConnectionCatalog.from(new ByteArrayInputStream(
                ("connection.conn-01.protocol=ssh\n"
                + "connection.conn-01.parameter.hostname=synthetic.invalid\n"
                + "connection.conn-01.parameter.port=22\n")
                .getBytes(StandardCharsets.UTF_8)));

        GuacamoleConfiguration configuration = catalog.configurationFor("conn-01");

        Assert.assertEquals("ssh", configuration.getProtocol());
        Assert.assertEquals("synthetic.invalid", configuration.getParameter("hostname"));
        Assert.assertEquals("22", configuration.getParameter("port"));
    }

    @Test
    public void missingOrIncompleteConnectionIsRejected() throws Exception {
        ConnectionCatalog catalog = ConnectionCatalog.from(new ByteArrayInputStream(
                "connection.conn-01.parameter.hostname=synthetic.invalid\n"
                .getBytes(StandardCharsets.UTF_8)));

        Assert.assertNull(catalog.configurationFor("unknown"));
        Assert.assertNull(catalog.configurationFor("conn-01"));
    }
}
