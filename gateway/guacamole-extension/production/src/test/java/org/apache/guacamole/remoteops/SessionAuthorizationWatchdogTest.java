package org.apache.guacamole.remoteops;

import java.time.Instant;
import java.util.UUID;
import java.util.concurrent.CountDownLatch;
import java.util.concurrent.ExecutorService;
import java.util.concurrent.Executors;
import java.util.concurrent.ScheduledThreadPoolExecutor;
import java.util.concurrent.TimeUnit;
import java.util.concurrent.atomic.AtomicInteger;
import org.junit.Assert;
import org.junit.Test;

public final class SessionAuthorizationWatchdogTest {

    @Test
    public void blockedStatusRequestCannotDelayClose() throws Exception {
        ScheduledThreadPoolExecutor timer = new ScheduledThreadPoolExecutor(1);
        ExecutorService polls = Executors.newSingleThreadExecutor();
        ExecutorService closes = Executors.newSingleThreadExecutor();
        CountDownLatch entered = new CountDownLatch(1);
        CountDownLatch release = new CountDownLatch(1);
        CountDownLatch closed = new CountDownLatch(1);
        try {
            ExtensionGateway gateway = new ActiveGateway() {
                @Override
                public String sessionStatus(String ticket, String browserSession) throws Exception {
                    entered.countDown();
                    release.await();
                    return "ACTIVE";
                }
            };
            SessionAuthorizationWatchdog watchdog =
                    new SessionAuthorizationWatchdog(timer, closes, 150L, closed::countDown);
            watchdog.start();
            polls.submit(() -> new SessionRevocationMonitor(true).checkOnce(
                    gateway, "test-ticket", "test-session",
                    watchdog::revoke, watchdog::observeActive));
            Assert.assertTrue(entered.await(2, TimeUnit.SECONDS));
            Assert.assertTrue("freshness deadline did not close a live tunnel",
                    closed.await(2, TimeUnit.SECONDS));
            Assert.assertEquals("the remote status request was still blocked", 1, release.getCount());
        }
        finally {
            release.countDown();
            polls.shutdownNow();
            closes.shutdownNow();
            timer.shutdownNow();
        }
    }

    @Test
    public void duplicateStartAndCancellationDoNotLeaveAnotherDeadline() {
        ScheduledThreadPoolExecutor timer = new ScheduledThreadPoolExecutor(1);
        timer.setRemoveOnCancelPolicy(true);
        try {
            SessionAuthorizationWatchdog watchdog = new SessionAuthorizationWatchdog(
                    timer, Runnable::run, 60000L, () -> Assert.fail("cancelled watch closed"));
            watchdog.start();
            watchdog.start();
            Assert.assertEquals(1, timer.getQueue().size());
            watchdog.cancel();
            watchdog.start();
            watchdog.revoke();
            Assert.assertEquals(0, timer.getQueue().size());
        }
        finally {
            timer.shutdownNow();
        }
    }

    @Test
    public void failedCloseRemainsRevokedAndRetries() throws Exception {
        ScheduledThreadPoolExecutor timer = new ScheduledThreadPoolExecutor(1);
        ExecutorService closes = Executors.newSingleThreadExecutor();
        CountDownLatch closed = new CountDownLatch(1);
        AtomicInteger attempts = new AtomicInteger();
        try {
            SessionAuthorizationWatchdog watchdog = new SessionAuthorizationWatchdog(
                    timer, closes, 60000L, () -> {
                        if (attempts.incrementAndGet() == 1)
                            throw new Exception("synthetic close failed");
                        closed.countDown();
                    });
            watchdog.start();
            watchdog.revoke();
            watchdog.observeActive(System.nanoTime());
            Assert.assertTrue(closed.await(3, TimeUnit.SECONDS));
            Assert.assertEquals(2, attempts.get());
        }
        finally {
            closes.shutdownNow();
            timer.shutdownNow();
        }
    }

    private static class ActiveGateway implements ExtensionGateway {
        @Override
        public String sessionStatus(String ticket, String browserSession) throws Exception {
            return "ACTIVE";
        }

        @Override
        public RedeemResult redeem(String ticket, String browserSession, String catalogDigest) {
            return new RedeemResult(
                    "test-connection", UUID.randomUUID(), "test-launch",
                    "INITIAL_REDEEM", Instant.now().plusSeconds(60));
        }

        @Override
        public void sendEvent(String ticket, String browserSession, String eventType,
                UUID guacamoleSessionId, String disconnectReason) {
        }
    }
}
