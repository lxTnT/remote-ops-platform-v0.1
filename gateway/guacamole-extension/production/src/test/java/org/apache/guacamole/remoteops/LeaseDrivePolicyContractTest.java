package org.apache.guacamole.remoteops;

import java.time.Instant;
import java.util.Map;
import java.util.UUID;
import org.apache.guacamole.protocol.GuacamoleConfiguration;
import org.junit.Assert;
import org.junit.Test;

/** Production RDPDR drive-name contract and fail-closed boundary tests. */
public final class LeaseDrivePolicyContractTest {

    private static final String APPROVED_DRIVE_NAME = "RemoteOps-Files";
    private static final String DRIVE_PATH =
            "/transfer/0123456789abcdef0123456789abcdef";

    @Test
    public void exactAsciiDriveNameIsAppliedToGuacamole() {
        LeaseDrivePolicy policy = new LeaseDrivePolicy(
                true, true, APPROVED_DRIVE_NAME, DRIVE_PATH, true);
        GuacamoleConfiguration configuration = new GuacamoleConfiguration();

        policy.apply(configuration);

        Assert.assertEquals(APPROVED_DRIVE_NAME,
                configuration.getParameter("drive-name"));
        Assert.assertEquals("true", configuration.getParameter("enable-drive"));
        Assert.assertEquals("false", configuration.getParameter("disable-upload"));
        Assert.assertEquals("false", configuration.getParameter("disable-download"));
        Assert.assertEquals(DRIVE_PATH, configuration.getParameter("drive-path"));
    }

    @Test
    public void disabledPolicyStillRequiresTheExactAsciiDriveName() {
        LeaseDrivePolicy policy = new LeaseDrivePolicy(
                false, false, APPROVED_DRIVE_NAME, null, true);

        Map<String, String> parameters = policy.toParameters();

        Assert.assertEquals(APPROVED_DRIVE_NAME, parameters.get("drive-name"));
        Assert.assertEquals("false", parameters.get("enable-drive"));
        Assert.assertFalse(parameters.containsKey("drive-path"));
    }

    @Test
    public void allDirectionPoliciesKeepTheirExistingDriveContract() {
        boolean[][] directions = {
            {false, false},
            {true, false},
            {false, true},
            {true, true}
        };
        String[] labels = {"NO_FILE", "UPLOAD_ONLY", "DOWNLOAD_ONLY", "BOTH"};
        for (int index = 0; index < directions.length; index++) {
            boolean upload = directions[index][0];
            boolean download = directions[index][1];
            LeaseDrivePolicy policy = new LeaseDrivePolicy(
                    upload, download, APPROVED_DRIVE_NAME,
                    upload || download ? DRIVE_PATH : null, true);
            Map<String, String> parameters = policy.toParameters();

            Assert.assertEquals(labels[index], policy.getPolicyName());
            Assert.assertEquals(APPROVED_DRIVE_NAME,
                    parameters.get("drive-name"));
            Assert.assertEquals(Boolean.toString(upload || download),
                    parameters.get("enable-drive"));
            Assert.assertEquals(Boolean.toString(!upload),
                    parameters.get("disable-upload"));
            Assert.assertEquals(Boolean.toString(!download),
                    parameters.get("disable-download"));
            if (upload || download)
                Assert.assertEquals(DRIVE_PATH, parameters.get("drive-path"));
            else
                Assert.assertFalse(parameters.containsKey("drive-path"));
        }
    }

    @Test
    public void defaultRedeemResultUsesTheExactAsciiDriveName() {
        RedeemResult result = new RedeemResult(
                "connection-redacted", UUID.randomUUID(), "launch-redacted",
                "INITIAL_REDEEM", Instant.parse("2030-01-01T00:00:00Z"));

        Assert.assertEquals(APPROVED_DRIVE_NAME,
                result.getDrivePolicy().getDriveName());
    }

    @Test
    public void nonExactDriveNamesAreRejectedWithoutTrimMasquerade() {
        String[] invalidNames = {
            "RemoteOps 文件中转",
            "",
            "RemoteOps-Files\n",
            " RemoteOps-Files",
            "RemoteOps-Files ",
            "Other-Drive"
        };
        for (String invalidName : invalidNames) {
            try {
                new LeaseDrivePolicy(true, true, invalidName, DRIVE_PATH, true);
                Assert.fail("unapproved drive name was accepted: " + invalidName);
            }
            catch (IllegalArgumentException expected) {
                // Exact contract rejection is the required public behavior.
            }
        }
    }
}
