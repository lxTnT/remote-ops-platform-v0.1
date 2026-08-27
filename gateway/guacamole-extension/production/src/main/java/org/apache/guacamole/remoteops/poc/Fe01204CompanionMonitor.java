/* FE012-04 POC ONLY. */
package org.apache.guacamole.remoteops.poc;

import java.io.IOException;
import java.net.URLConnection;
import java.util.Map;
import java.util.concurrent.Executors;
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

    private final StatusClient client;
    private final ScheduledExecutorService executor;
    private final long intervalMillis;
    private final boolean ownsExecutor;
    private volatile ScheduledFuture<?> task;

    Fe01204CompanionMonitor(StatusClient client,
            ScheduledExecutorService executor, long intervalMillis, boolean ownsExecutor) {
        if (client == null || executor == null || intervalMillis < 250L
                || intervalMillis > 30000L)
            throw new IllegalArgumentException("POC companion monitor configuration is invalid");
        this.client = client;
        this.executor = executor;
        this.intervalMillis = intervalMillis;
        this.ownsExecutor = ownsExecutor;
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
                return;
            }
            Fe01204TransferProtocol.setGlobalTransfersEnabled(true);
        }
        catch (Exception ignored) {
            // An unavailable status channel cannot prove that transfers remain
            // allowed.  Cancel current streams and fail closed for new ones.
            Fe01204TransferProtocol.cancelAllActive("COMPANION_STATUS_UNAVAILABLE");
        }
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
                settings.getStatusPollMillis(), true);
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
                Map<String, String> fields = Fe01204JsonCodec.parseObject(response);
                String enabled = fields.get("enabled");
                if (!"true".equals(enabled) && !"false".equals(enabled))
                    throw new IOException("POC status response is invalid");
                return Boolean.parseBoolean(enabled);
            }
            finally {
                https.disconnect();
            }
        }
    }
}
