package org.apache.guacamole.remoteops;

import java.util.Map;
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

    @Test
    public void rejectsNonStringEnvelopeValues() {
        for (String json : new String[] {
                "{\"enabled\":true}",
                "{\"count\":7}",
                "{\"nested\":{}}"
        }) {
            try {
                Map<String, String> ignored = JsonCodec.parseObject(json);
                Assert.fail("production JSON codec must reject " + json);
            }
            catch (IllegalArgumentException expected) {
                // Production envelopes intentionally accept string values only.
            }
        }
    }

    @Test
    public void parsesOnlyFlatPolicyScalarsForTheTransferResponse() {
        Map<String, String> values = JsonCodec.parseScalarObject(
                "{\"enabled\":true,\"drive_path\":null}");
        Assert.assertEquals("true", values.get("enabled"));
        Assert.assertNull(values.get("drive_path"));
        for (String json : new String[] {
                "{\"nested\":{}}",
                "{\"items\":[]}",
                "{\"count\":7}"
        }) {
            try {
                JsonCodec.parseScalarObject(json);
                Assert.fail("nested or numeric transfer response must be rejected");
            }
            catch (IllegalArgumentException expected) {
                // fail closed on an unexpected response shape
            }
        }
    }

    @Test
    public void parsesIntegerStateFenceOnlyThroughTransferStatusEnvelope() {
        Map<String, String> values = JsonCodec.parseScalarObjectWithIntegers(
                "{\"state_version\":7,\"enabled\":false}");
        Assert.assertEquals("7", values.get("state_version"));
        Assert.assertEquals("false", values.get("enabled"));
    }
}
