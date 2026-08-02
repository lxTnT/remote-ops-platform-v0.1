package org.apache.guacamole.remoteops;

import java.util.Arrays;
import javax.servlet.http.Cookie;
import org.junit.Assert;
import org.junit.Test;

public class CookieClaimsTest {

    @Test
    public void readsOnlyTheTwoOpaqueCookies() {
        CookieClaims claims = CookieClaims.fromCookies(
                Arrays.asList(
                        new Cookie("remote_ops_guacamole_ticket", "ticket-value"),
                        new Cookie("remote_ops_browser_session", "session-value")),
                "remote_ops_guacamole_ticket",
                "remote_ops_browser_session");

        Assert.assertNotNull(claims);
        Assert.assertEquals("ticket-value", claims.getTicket());
        Assert.assertEquals("session-value", claims.getBrowserSession());
    }

    @Test
    public void missingOrBlankCookieFailsClosed() {
        Assert.assertNull(CookieClaims.fromCookies(
                Arrays.asList(new Cookie("remote_ops_guacamole_ticket", "")),
                "remote_ops_guacamole_ticket",
                "remote_ops_browser_session"));
    }
}
