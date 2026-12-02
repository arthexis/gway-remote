package com.arthexis.gwayremote.features.feed

import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test
import java.time.Instant

class FeedNotificationTest {
    private val now = Instant.parse("2026-12-02T18:00:00Z").toEpochMilli()
    private val item = FeedItem(42, "Build ready", "CI passed", "notification", "success",
        "2026-12-02T17:59:00Z", "2026-12-02T17:59:00Z", eventType = "notification.requested")

    @Test fun notificationReceiptInvalidatesFeedWithoutContentOrCredentials() {
        val before = FeedNotifications.changes.value
        FeedNotifications.received()
        assertEquals(before + 1, FeedNotifications.changes.value)
    }

    @Test fun onlyExplicitRecentNotificationReceipts() {
        assertTrue(item.isNotification(now))
        assertFalse(item.copy(eventType = "activity.recorded").isNotification(now))
        assertFalse(item.copy(category = "general").isNotification(now))
        assertFalse(item.copy(received = "2026-11-30T00:00:00Z").isNotification(now))
        assertFalse(item.copy(received = "2026-12-03T00:00:00Z").isNotification(now))
    }
}
