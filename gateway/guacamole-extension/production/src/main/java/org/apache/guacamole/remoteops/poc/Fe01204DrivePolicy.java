/*
 * FE012-04 POC ONLY. This class is intentionally outside the production
 * manifest and must not be used as a formal file-transfer implementation.
 */
package org.apache.guacamole.remoteops.poc;

import java.util.Collections;
import java.util.LinkedHashMap;
import java.util.Map;
import java.util.regex.Pattern;
import org.apache.guacamole.protocol.GuacamoleConfiguration;

/**
 * Applies a lease's six virtual-drive parameters to a server-side mapping.
 *
 * <p>The browser never receives the returned map. A real FE012-05 provider
 * will call this seam only after a server-side redeem has resolved the lease
 * policy and catalog entry.</p>
 */
public final class Fe01204DrivePolicy {

    private static final Pattern LEASE_DIRECTORY =
            Pattern.compile("[A-Za-z0-9_-]{24,64}");
    private static final String TRANSFER_ROOT = "/transfer/";

    private final boolean uploadEnabled;
    private final boolean downloadEnabled;
    private final String driveName;
    private final String drivePath;
    private final boolean createDrivePath;

    public Fe01204DrivePolicy(
            boolean uploadEnabled,
            boolean downloadEnabled,
            String driveName,
            String drivePath,
            boolean createDrivePath) {
        this.uploadEnabled = uploadEnabled;
        this.downloadEnabled = downloadEnabled;
        this.driveName = requiredDriveName(driveName);
        this.drivePath = requiredDrivePath(drivePath);
        this.createDrivePath = createDrivePath;
    }

    /** Apply the policy in place to a server-side Guacamole configuration. */
    public void apply(GuacamoleConfiguration configuration) {
        if (configuration == null)
            throw new IllegalArgumentException("configuration is required");
        for (Map.Entry<String, String> entry : toParameters().entrySet())
            configuration.setParameter(entry.getKey(), entry.getValue());
    }

    /** Return the exact dynamic properties sent to Guacamole, never to a browser. */
    public Map<String, String> toParameters() {
        Map<String, String> values = new LinkedHashMap<String, String>();
        values.put("enable-drive", Boolean.toString(uploadEnabled || downloadEnabled));
        values.put("disable-upload", Boolean.toString(!uploadEnabled));
        values.put("disable-download", Boolean.toString(!downloadEnabled));
        values.put("drive-name", driveName);
        values.put("drive-path", drivePath);
        values.put("create-drive-path", Boolean.toString(createDrivePath));
        return Collections.unmodifiableMap(values);
    }

    public boolean isUploadEnabled() {
        return uploadEnabled;
    }

    public boolean isDownloadEnabled() {
        return downloadEnabled;
    }

    public String getDriveName() {
        return driveName;
    }

    public String getDrivePath() {
        return drivePath;
    }

    public boolean isCreateDrivePath() {
        return createDrivePath;
    }

    /** Return the explicit four-value policy represented by this lease. */
    public String getPolicyName() {
        if (!uploadEnabled && !downloadEnabled)
            return "NO_FILE";
        if (uploadEnabled && !downloadEnabled)
            return "UPLOAD_ONLY";
        if (!uploadEnabled && downloadEnabled)
            return "DOWNLOAD_ONLY";
        return "BOTH";
    }

    private static String requiredDriveName(String value) {
        if (value == null || value.trim().isEmpty() || value.indexOf('\0') >= 0
                || value.length() > 128)
            throw new IllegalArgumentException("drive name is invalid");
        return value.trim();
    }

    private static String requiredDrivePath(String value) {
        if (value == null || value.indexOf('\0') >= 0
                || !value.startsWith(TRANSFER_ROOT)
                || value.indexOf("..") >= 0)
            throw new IllegalArgumentException("drive path is invalid");
        String directory = value.substring(TRANSFER_ROOT.length());
        if (directory.length() == 0 || directory.indexOf('/') >= 0
                || !LEASE_DIRECTORY.matcher(directory).matches())
            throw new IllegalArgumentException("drive path is not an opaque lease path");
        return value;
    }
}
