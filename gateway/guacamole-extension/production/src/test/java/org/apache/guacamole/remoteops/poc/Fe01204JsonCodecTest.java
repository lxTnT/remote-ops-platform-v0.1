/* FE012-04 POC ONLY. */
package org.apache.guacamole.remoteops.poc;

import java.io.IOException;
import java.nio.file.Files;
import java.nio.file.Path;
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

    @Test
    public void statusRejectsQuotedBooleanScalars() throws Exception {
        try {
            Fe01204CompanionMonitor.transferEnabledFromJson(
                    "{\"killSwitchEnabled\":\"false\",\"transferEnabled\":true}");
            Assert.fail("quoted kill switch value must be rejected");
        }
        catch (IOException expected) {
            Assert.assertEquals("POC status response is invalid", expected.getMessage());
        }
    }

    @Test
    public void redeemRejectsQuotedBooleanScalars() throws Exception {
        Path root = Files.createTempDirectory("fe01204-json");
        String lease = "0123456789abcdef0123456789";
        Files.createDirectories(root.resolve(lease));
        String response = "{\"connectionId\":\"connection\","
                + "\"leaseId\":\"lease\",\"launchReference\":\"launch\","
                + "\"operation\":\"INITIAL_REDEEM\","
                + "\"expiresAt\":\"2030-01-01T00:00:00Z\","
                + "\"policy\":\"UPLOAD_ONLY\",\"uploadEnabled\":\"true\","
                + "\"downloadEnabled\":false,\"driveName\":\"RemoteOps\","
                + "\"drivePath\":\"/transfer/" + lease + "\","
                + "\"createDrivePath\":true}";
        try {
            Fe01204RedeemClient.parseResult(response, root);
            Assert.fail("quoted redeem boolean must be rejected");
        }
        catch (IOException expected) {
            Assert.assertEquals("POC redeem response boolean is invalid", expected.getMessage());
        }
        finally {
            Files.deleteIfExists(root.resolve(lease));
            Files.deleteIfExists(root);
        }
    }
}
