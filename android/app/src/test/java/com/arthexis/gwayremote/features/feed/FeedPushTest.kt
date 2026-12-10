package com.arthexis.gwayremote.features.feed

import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test

class FeedPushTest {
    @Test fun onlyTheCurrentRegistrationCanWakeTheAuthenticatedFeed() {
        val nonce = "a".repeat(32)
        val wake = mapOf("kind" to FeedPush.KIND, "binding" to nonce)
        assertTrue(FeedPush.matchesWake(wake, nonce))
        assertFalse(FeedPush.matchesWake(wake, null))
        assertFalse(FeedPush.matchesWake(wake, "b".repeat(32)))
        assertFalse(FeedPush.matchesWake(wake + ("message" to "Injected body"), nonce))
        assertFalse(FeedPush.matchesWake(wake + ("kind" to "unrelated"), nonce))
    }
}
