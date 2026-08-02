package org.apache.guacamole.remoteops;

import org.junit.Assert;
import org.junit.Test;

public class JsonCodecTest {

    @Test
    public void encodesOpaqueValuesWithoutBuildingAUrl() {
        String body = JsonCodec.object(
                "browser_ticket", "ticket-\"value",
                "browser_session", "session-value");

        Assert.assertEquals(
                "{\"browser_ticket\":\"ticket-\\\"value\",\"browser_session\":\"session-value\"}",
                body);
        Assert.assertEquals("ticket-\"value",
                JsonCodec.stringField(body, "browser_ticket"));
    }
}
