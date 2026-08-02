package org.apache.guacamole.remoteops;

import java.util.List;
import javax.servlet.http.Cookie;
import org.apache.guacamole.net.RequestDetails;
import org.apache.guacamole.net.auth.Credentials;

/** Extract the two opaque browser cookies without trusting URL parameters. */
public final class CookieClaims {

    private final String ticket;
    private final String browserSession;

    private CookieClaims(String ticket, String browserSession) {
        this.ticket = ticket;
        this.browserSession = browserSession;
    }

    public static CookieClaims fromCredentials(
            Credentials credentials, String ticketName, String sessionName) {
        if (credentials == null)
            return null;
        RequestDetails details = credentials.getRequestDetails();
        if (details == null)
            return null;
        return fromCookies(details.getCookies(), ticketName, sessionName);
    }

    public static CookieClaims fromCookies(
            List<Cookie> cookies, String ticketName, String sessionName) {
        if (cookies == null || ticketName == null || sessionName == null)
            return null;
        String ticket = null;
        String session = null;
        for (Cookie cookie : cookies) {
            if (cookie == null)
                continue;
            if (ticketName.equals(cookie.getName()))
                ticket = cookie.getValue();
            else if (sessionName.equals(cookie.getName()))
                session = cookie.getValue();
        }
        if (blank(ticket) || blank(session))
            return null;
        return new CookieClaims(ticket, session);
    }

    public String getTicket() {
        return ticket;
    }

    public String getBrowserSession() {
        return browserSession;
    }

    private static boolean blank(String value) {
        return value == null || value.trim().isEmpty();
    }
}
