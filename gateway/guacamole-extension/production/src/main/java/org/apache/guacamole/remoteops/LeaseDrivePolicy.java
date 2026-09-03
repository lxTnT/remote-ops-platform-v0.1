package org.apache.guacamole.remoteops;

import java.util.Collections;
import java.util.LinkedHashMap;
import java.util.Map;
import java.util.regex.Pattern;
import org.apache.guacamole.protocol.GuacamoleConfiguration;

/**
 * Immutable lease-frozen Guacamole drive policy.
 *
 * <p>The policy is assembled from the server-side redeem response.  Only the
 * fixed drive name and opaque transfer path are applied to the connection;
 * target credentials and host paths never enter this object.</p>
 */
public final class LeaseDrivePolicy {

    private static final Pattern LEASE_DIRECTORY =
            Pattern.compile("[A-Za-z0-9_-]{24,64}");
    private static final String TRANSFER_ROOT = "/transfer/";
    static final String DEFAULT_DRIVE_NAME = "RemoteOps-Files";

    private final boolean uploadEnabled;
    private final boolean downloadEnabled;
    private final String driveName;
    private final String drivePath;
    private final boolean createDrivePath;

    public LeaseDrivePolicy(
            boolean uploadEnabled,
            boolean downloadEnabled,
            String driveName,
            String drivePath,
            boolean createDrivePath) {
        this.uploadEnabled = uploadEnabled;
        this.downloadEnabled = downloadEnabled;
        this.driveName = requiredDriveName(driveName);
        if (uploadEnabled || downloadEnabled)
            this.drivePath = requiredDrivePath(drivePath);
        else if (drivePath == null || drivePath.trim().isEmpty())
            this.drivePath = null;
        else
            throw new IllegalArgumentException("disabled policy must not carry a drive path");
        this.createDrivePath = createDrivePath;
    }

    /** Apply only server-side Guacamole parameters to the catalog copy. */
    public void apply(GuacamoleConfiguration configuration) {
        if (configuration == null)
            throw new IllegalArgumentException("configuration is required");
        for (Map.Entry<String, String> entry : toParameters().entrySet())
            configuration.setParameter(entry.getKey(), entry.getValue());
    }

    public Map<String, String> toParameters() {
        Map<String, String> values = new LinkedHashMap<String, String>();
        values.put("enable-drive", Boolean.toString(uploadEnabled || downloadEnabled));
        values.put("disable-upload", Boolean.toString(!uploadEnabled));
        values.put("disable-download", Boolean.toString(!downloadEnabled));
        values.put("drive-name", driveName);
        if (drivePath != null)
            values.put("drive-path", drivePath);
        values.put("create-drive-path", Boolean.toString(createDrivePath));
        return Collections.unmodifiableMap(values);
    }

    public boolean isUploadEnabled() { return uploadEnabled; }
    public boolean isDownloadEnabled() { return downloadEnabled; }
    public String getDriveName() { return driveName; }
    public String getDrivePath() { return drivePath; }
    public boolean isCreateDrivePath() { return createDrivePath; }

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
        if (value == null || value.length() > 128
                || !isPrintableAscii(value) || !DEFAULT_DRIVE_NAME.equals(value))
            throw new IllegalArgumentException("drive name is invalid");
        return value;
    }

    private static boolean isPrintableAscii(String value) {
        for (int index = 0; index < value.length(); index++) {
            char character = value.charAt(index);
            if (character < 0x20 || character > 0x7e)
                return false;
        }
        return true;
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
