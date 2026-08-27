package org.apache.guacamole.remoteops;

import org.junit.Assert;
import org.junit.Test;
import java.util.Map;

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

    @Test
    public void parsesQuotedAndFixedScalarEnvelopeValues() {
        Map<String, String> values = JsonCodec.parseObject(
                "{\"enabled\":true,\"count\":7,\"name\":\"quoted\\\"value\"}");
        Assert.assertEquals("true", values.get("enabled"));
        Assert.assertEquals("7", values.get("count"));
        Assert.assertEquals("quoted\"value", values.get("name"));
    }
}
