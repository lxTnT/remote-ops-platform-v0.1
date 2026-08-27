/* FE012-04 POC ONLY. */
package org.apache.guacamole.remoteops.poc;

import java.util.Map;
import org.junit.Assert;
import org.junit.Test;

public final class Fe01204JsonCodecTest {

    @Test
    public void parsesStringAndFixedScalarRedeemValues() {
        Map<String, String> values = Fe01204JsonCodec.parseObject(
                "{\"enabled\":true,\"count\":7,\"name\":\"quoted\\\"value\"}");

        Assert.assertEquals("true", values.get("enabled"));
        Assert.assertEquals("7", values.get("count"));
        Assert.assertEquals("quoted\"value", values.get("name"));
    }

    @Test
    public void rejectsNestedRedeemValues() {
        for (String json : new String[] {
                "{\"nested\":{}}",
                "{\"array\":[]}"
        }) {
            try {
                Fe01204JsonCodec.parseObject(json);
                Assert.fail("POC envelope must reject nested value " + json);
            }
            catch (IllegalArgumentException expected) {
                // The redeem contract is a flat envelope.
            }
        }
    }

    @Test
    public void quotesAuditAndRedeemStringsWithoutSharedProductionCodec() {
        Assert.assertEquals("{\"ticket\":\"ticket-\\\"value\"}",
                Fe01204JsonCodec.object("ticket", "ticket-\"value"));
        Assert.assertEquals("\"line\\nvalue\"", Fe01204JsonCodec.quote("line\nvalue"));
    }
}
