/* FE012-04 POC ONLY. */
package org.apache.guacamole.remoteops.poc;

import java.io.IOException;
import java.io.InputStream;
import java.io.OutputStream;
import java.net.URLConnection;
import java.net.URL;
import java.nio.charset.StandardCharsets;
import java.util.Map;
import java.util.concurrent.Executors;
import java.util.concurrent.atomic.AtomicLong;
import java.util.concurrent.ScheduledExecutorService;
import java.util.concurrent.ScheduledFuture;
import java.util.concurrent.ThreadFactory;
import java.util.concurrent.TimeUnit;
import javax.net.ssl.HttpsURLConnection;

/**
 * Bounded, fail-closed poller for the isolated companion kill switch.
 *
 * <p>A failed or disabled status response cancels active transfer streams via
 * the same JVM registry used by live decorated sockets.  It never closes an
 * RDP socket and a later healthy response only re-opens admission for new
 * transfers.</p>
 */
public final class Fe01204CompanionMonitor implements AutoCloseable {

    interface StatusClient {
        boolean isEnabled() throws Exception;
    }

    interface ActivityReporter {
        void report(Fe01204TransferRegistry.ActivitySnapshot[] snapshots) throws Exception;
    }

    private final StatusClient client;
    private final ScheduledExecutorService executor;
    private final long intervalMillis;
    private final boolean ownsExecutor;
    private final ActivityReporter reporter;
    private volatile ScheduledFuture<?> task;

    Fe01204CompanionMonitor(StatusClient client,
            ScheduledExecutorService executor, long intervalMillis, boolean ownsExecutor) {
        this(client, executor, intervalMillis, ownsExecutor,
                snapshots -> { /* test seam: no activity endpoint */ });
    }

    Fe01204CompanionMonitor(StatusClient client,
            ScheduledExecutorService executor, long intervalMillis, boolean ownsExecutor,
            ActivityReporter reporter) {
        if (client == null || executor == null || intervalMillis < 250L
                || intervalMillis > 30000L || reporter == null)
            throw new IllegalArgumentException("POC companion monitor configuration is invalid");
        this.client = client;
        this.executor = executor;
        this.intervalMillis = intervalMillis;
        this.ownsExecutor = ownsExecutor;
        this.reporter = reporter;
    }

    /** Start bounded polling; the first poll occurs after the configured interval. */
    void start() {
        if (task != null)
            return;
        task = executor.scheduleWithFixedDelay(new Runnable() {
            @Override
            public void run() {
                pollOnce();
            }
        }, intervalMillis, intervalMillis, TimeUnit.MILLISECONDS);
    }

    /** Execute one status poll, exposing a deterministic seam for POC tests. */
    public void pollOnce() {
        try {
            if (!client.isEnabled()) {
                Fe01204TransferProtocol.cancelAllActive("COMPANION_KILL_SWITCH");
                reportActivity();
                return;
            }
            reportActivity();
            Fe01204TransferProtocol.setGlobalTransfersEnabled(true);
        }
        catch (Exception ignored) {
            // An unavailable status channel cannot prove that transfers remain
            // allowed.  Cancel current streams and fail closed for new ones.
            Fe01204TransferProtocol.cancelAllActive("COMPANION_STATUS_UNAVAILABLE");
        }
    }

    private void reportActivity() throws Exception {
        Fe01204TransferRegistry.ActivitySnapshot[] snapshots =
                Fe01204TransferRegistry.activitySnapshot();
        reporter.report(snapshots);
        Fe01204TransferRegistry.acknowledgeActivityReport(snapshots);
    }

    /** Start the monitor used by the no-argument Guacamole provider. */
    static Fe01204CompanionMonitor start(Fe01204RuntimeSettings settings)
            throws IOException {
        if (settings == null)
            throw new IOException("POC companion settings are required");
        // Do not admit a transfer before the companion has proved that it is
        // reachable and enabled. A successful bounded poll is the only path
        // that re-opens admission for a new stream.
        Fe01204TransferProtocol.setGlobalTransfersEnabled(false);
        ScheduledExecutorService executor = Executors.newSingleThreadScheduledExecutor(
                new ThreadFactory() {
                    @Override
                    public Thread newThread(Runnable runnable) {
                        Thread thread = new Thread(runnable, "fe01204-companion-monitor");
                        thread.setDaemon(true);
                        return thread;
                    }
                });
        Fe01204CompanionMonitor monitor = new Fe01204CompanionMonitor(
                new HttpsStatusClient(settings), executor,
                settings.getStatusPollMillis(), true, new HttpsActivityReporter(settings));
        monitor.start();
        return monitor;
    }

    @Override
    public void close() {
        ScheduledFuture<?> current = task;
        if (current != null)
            current.cancel(false);
        if (ownsExecutor)
            executor.shutdownNow();
    }

    private static final class HttpsStatusClient implements StatusClient {
        private final Fe01204RuntimeSettings settings;

        private HttpsStatusClient(Fe01204RuntimeSettings settings) {
            this.settings = settings;
        }

        @Override
        public boolean isEnabled() throws Exception {
            URLConnection connection = settings.getStatusEndpoint().openConnection();
            if (!(connection instanceof HttpsURLConnection))
                throw new IOException("POC status endpoint is not HTTPS");
            HttpsURLConnection https = (HttpsURLConnection) connection;
            https.setInstanceFollowRedirects(false);
            https.setRequestMethod("GET");
            https.setConnectTimeout(5000);
            https.setReadTimeout(5000);
            https.setRequestProperty("Accept", "application/json");
            https.setRequestProperty("Authorization", "Bearer "
                    + settings.getRedeemSecret());
            https.setSSLSocketFactory(Fe01204RedeemClient.createSslContext(
                    settings.getRedeemCaPath()).getSocketFactory());
            try {
                int status = https.getResponseCode();
                if (status < 200 || status >= 300)
                    throw new IOException("POC status HTTPS status " + status);
                String response = Fe01204RedeemClient.readUtf8Limited(
                        https.getInputStream());
                return transferEnabledFromJson(response);
            }
            finally {
                https.disconnect();
            }
        }
    }

    /**
     * Parse the explicit companion status contract.  The monitor consumes
     * transferEnabled, while killSwitchEnabled is checked as an independent
     * safety invariant so an ambiguous or stale response fails closed.
     */
    static boolean transferEnabledFromStatus(Map<String, String> fields)
            throws IOException {
        if (fields == null || fields.containsKey("enabled"))
            throw new IOException("POC status response is invalid");
        String killSwitch = fields.get("killSwitchEnabled");
        String transfer = fields.get("transferEnabled");
        if (!("true".equals(killSwitch) || "false".equals(killSwitch))
                || !("true".equals(transfer) || "false".equals(transfer)))
            throw new IOException("POC status response is invalid");
        boolean killSwitchEnabled = Boolean.parseBoolean(killSwitch);
        boolean transferEnabled = Boolean.parseBoolean(transfer);
        if (killSwitchEnabled == transferEnabled)
            throw new IOException("POC status response is inconsistent");
        return transferEnabled;
    }

    /** Parse status JSON without accepting quoted boolean look-alikes. */
    static boolean transferEnabledFromJson(String response) throws IOException {
        Map<String, Fe01204JsonCodec.JsonValue> fields;
        try {
            fields = Fe01204JsonCodec.parseTypedObject(response);
        }
        catch (IllegalArgumentException exception) {
            throw new IOException("POC status response is invalid", exception);
        }
        if (fields.containsKey("enabled"))
            throw new IOException("POC status response is invalid");
        Fe01204JsonCodec.JsonValue killSwitch = fields.get("killSwitchEnabled");
        Fe01204JsonCodec.JsonValue transfer = fields.get("transferEnabled");
        if (killSwitch == null || transfer == null
                || !killSwitch.isBoolean() || !transfer.isBoolean())
            throw new IOException("POC status response is invalid");
        boolean killSwitchEnabled = Boolean.parseBoolean(killSwitch.asText());
        boolean transferEnabled = Boolean.parseBoolean(transfer.asText());
        if (killSwitchEnabled == transferEnabled)
            throw new IOException("POC status response is inconsistent");
        return transferEnabled;
    }

    /** Authenticated same-JVM activity proof sent over the internal DNS name. */
    private static final class HttpsActivityReporter implements ActivityReporter {
        private static final AtomicLong SEQUENCE = new AtomicLong();
        private final Fe01204RuntimeSettings settings;
        private final URL endpoint;

        private HttpsActivityReporter(Fe01204RuntimeSettings settings) throws IOException {
            this.settings = settings;
            this.endpoint = new URL(settings.getStatusEndpoint().getProtocol(),
                    settings.getStatusEndpoint().getHost(),
                    settings.getStatusEndpoint().getPort(), "/v1/activity");
        }

        @Override
        public void report(Fe01204TransferRegistry.ActivitySnapshot[] snapshots)
                throws Exception {
            if (snapshots == null || snapshots.length > 256)
                throw new IOException("POC activity snapshot set is invalid");
            long currentSequence = SEQUENCE.incrementAndGet();
            if (currentSequence < 1L) {
                SEQUENCE.set(1L);
                currentSequence = 1L;
            }
            StringBuilder json = new StringBuilder("{\"reports\":[");
            for (int index = 0; index < snapshots.length; index++) {
                if (index > 0)
                    json.append(',');
                Fe01204TransferRegistry.ActivitySnapshot snapshot = snapshots[index];
                if (snapshot == null || snapshot.getLeaseId() == null)
                    throw new IOException("POC activity snapshot is invalid");
                json.append("{\"leaseId\":")
                        .append(Fe01204JsonCodec.quote(snapshot.getLeaseId()))
                        .append(",\"activeTransferCount\":")
                        .append(snapshot.getActiveTransferCount())
                        .append(",\"rdpSocketCount\":")
                        .append(snapshot.getRdpSocketCount())
                        .append(",\"sequence\":")
                        .append(currentSequence)
                        .append('}');
            }
            byte[] request = json.append("]}").toString().getBytes(StandardCharsets.UTF_8);
            if (request.length > Fe01204RedeemClient.MAX_RESPONSE_BYTES)
                throw new IOException("POC activity request is too large");
            URLConnection connection = endpoint.openConnection();
            if (!(connection instanceof HttpsURLConnection))
                throw new IOException("POC activity endpoint is not HTTPS");
            HttpsURLConnection https = (HttpsURLConnection) connection;
            https.setInstanceFollowRedirects(false);
            https.setRequestMethod("POST");
            https.setConnectTimeout(5000);
            https.setReadTimeout(5000);
            https.setDoOutput(true);
            https.setFixedLengthStreamingMode(request.length);
            https.setRequestProperty("Accept", "application/json");
            https.setRequestProperty("Content-Type", "application/json");
            https.setRequestProperty("Authorization", "Bearer "
                    + settings.getActivitySecret());
            https.setSSLSocketFactory(Fe01204RedeemClient.createSslContext(
                    settings.getRedeemCaPath()).getSocketFactory());
            try {
                OutputStream output = https.getOutputStream();
                try {
                    output.write(request);
                }
                finally {
                    output.close();
                }
                int status = https.getResponseCode();
                InputStream input = status >= 200 && status < 300
                        ? https.getInputStream() : https.getErrorStream();
                if (input != null)
                    Fe01204RedeemClient.readUtf8Limited(input);
                if (status < 200 || status >= 300)
                    throw new IOException("POC activity HTTPS status " + status);
            }
            finally {
                https.disconnect();
            }
        }
    }
}
