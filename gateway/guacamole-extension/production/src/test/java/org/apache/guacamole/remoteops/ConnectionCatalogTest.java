package org.apache.guacamole.remoteops;

import java.io.ByteArrayInputStream;
import java.nio.charset.StandardCharsets;
import java.security.MessageDigest;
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

    @Test
    public void isolatesMultipleConnectionIdsInOneCatalog() throws Exception {
        ConnectionCatalog catalog = ConnectionCatalog.from(new ByteArrayInputStream(
                ("connection.conn-a.protocol=rdp\n"
                + "connection.conn-a.parameter.hostname=synthetic-a.invalid\n"
                + "connection.conn-a.parameter.port=3389\n"
                + "connection.conn-b.protocol=rdp\n"
                + "connection.conn-b.parameter.hostname=synthetic-b.invalid\n"
                + "connection.conn-b.parameter.port=3390\n")
                .getBytes(StandardCharsets.UTF_8)));

        Assert.assertEquals("synthetic-a.invalid",
                catalog.configurationFor("conn-a").getParameter("hostname"));
        Assert.assertEquals("synthetic-b.invalid",
                catalog.configurationFor("conn-b").getParameter("hostname"));
        Assert.assertNull(catalog.configurationFor("conn-c"));
    }

    @Test
    public void preservesJavaPropertiesEscapesAndBindsExactBytes() throws Exception {
        byte[] bytes = (
                "connection.conn-01.protocol=rdp\n"
                + "connection.conn-01.parameter.hostname=host\\=name\\:rdp\\\\target\n"
                + "connection.conn-01.parameter.port=3389\n"
                + "connection.conn-01.parameter.username=\\ leading\\=user\\:ops\\\\name\n"
                + "connection.conn-01.parameter.password=S3cret\\:\\=\\\\value!\n"
                + "connection.conn-01.parameter.security=nla\n"
                + "connection.conn-01.parameter.ignore-cert=true\n")
                .getBytes(StandardCharsets.ISO_8859_1);
        ConnectionCatalog catalog = ConnectionCatalog.from(new ByteArrayInputStream(bytes));
        GuacamoleConfiguration configuration = catalog.configurationFor("conn-01");

        Assert.assertEquals("host=name:rdp\\target", configuration.getParameter("hostname"));
        Assert.assertEquals(" leading=user:ops\\name", configuration.getParameter("username"));
        Assert.assertEquals("S3cret:=\\value!", configuration.getParameter("password"));
        Assert.assertEquals("nla", configuration.getParameter("security"));
        Assert.assertEquals("true", configuration.getParameter("ignore-cert"));
        Assert.assertEquals(hex(MessageDigest.getInstance("SHA-256").digest(bytes)),
                catalog.getDigest());
    }

    private static String hex(byte[] bytes) {
        StringBuilder encoded = new StringBuilder(bytes.length * 2);
        for (byte value : bytes)
            encoded.append(String.format("%02x", value & 0xff));
        return encoded.toString();
    }
}
