package org.apache.guacamole.remoteops;

import java.util.UUID;
import java.util.concurrent.Executors;
import java.util.concurrent.CountDownLatch;
import java.util.concurrent.ScheduledExecutorService;
import java.util.concurrent.TimeUnit;
import org.junit.Assert;
import org.junit.Test;

public final class SessionStatusSchedulerTest {

    @Test
    public void duplicateConnectReplacesTaskAndCloseCancelsIt() {
        ScheduledExecutorService executor = Executors.newSingleThreadScheduledExecutor();
        try {
            SessionStatusScheduler scheduler = new SessionStatusScheduler(executor, 60000L);
            UUID tunnelId = UUID.randomUUID();
            scheduler.watch(tunnelId, new Runnable() {
                @Override
                public void run() {
                }
            });
            scheduler.watch(tunnelId, new Runnable() {
                @Override
                public void run() {
                }
            });

            Assert.assertEquals(1, scheduler.activeCount());
            scheduler.stop(tunnelId);
            Assert.assertEquals(0, scheduler.activeCount());
        }
        finally {
            executor.shutdownNow();
        }
    }

    @Test
    public void blockedTunnelDoesNotStarveAnotherTunnel() throws Exception {
        ScheduledExecutorService executor = Executors.newScheduledThreadPool(2);
        CountDownLatch blocked = new CountDownLatch(1);
        CountDownLatch release = new CountDownLatch(1);
        CountDownLatch secondRan = new CountDownLatch(1);
        try {
            SessionStatusScheduler scheduler = new SessionStatusScheduler(executor, 1L);
            scheduler.watch(UUID.randomUUID(), new Runnable() {
                @Override
                public void run() {
                    blocked.countDown();
                    try {
                        release.await(2, TimeUnit.SECONDS);
                    }
                    catch (InterruptedException exception) {
                        Thread.currentThread().interrupt();
                    }
                }
            });
            Assert.assertTrue(blocked.await(1, TimeUnit.SECONDS));
            scheduler.watch(UUID.randomUUID(), new Runnable() {
                @Override
                public void run() {
                    secondRan.countDown();
                }
            });

            Assert.assertTrue(secondRan.await(1, TimeUnit.SECONDS));
        }
        finally {
            release.countDown();
            executor.shutdownNow();
        }
    }

    @Test
    public void closeBeforeRegistrationPreventsLatePollLeak() {
        ScheduledExecutorService executor = Executors.newScheduledThreadPool(2);
        try {
            SessionStatusScheduler scheduler = new SessionStatusScheduler(executor, 1L);
            UUID tunnelId = UUID.randomUUID();

            scheduler.stop(tunnelId);
            scheduler.watch(tunnelId, new Runnable() {
                @Override
                public void run() {
                    Assert.fail("closed tunnel must not start polling");
                }
            });

            Assert.assertEquals(0, scheduler.activeCount());
        }
        finally {
            executor.shutdownNow();
        }
    }
}
