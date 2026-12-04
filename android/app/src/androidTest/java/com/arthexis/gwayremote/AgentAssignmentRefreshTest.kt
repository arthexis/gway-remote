package com.arthexis.gwayremote

import androidx.compose.foundation.layout.Column
import androidx.compose.material3.MaterialTheme
import androidx.compose.ui.test.*
import androidx.compose.ui.test.junit4.createComposeRule
import java.time.Instant
import org.json.JSONObject
import org.junit.Assert.assertEquals
import org.junit.Rule
import org.junit.Test

class AgentAssignmentRefreshTest {
    @get:Rule val rule = createComposeRule()

    @Test fun historyTabsDoNotLoadAvailableUntilSelected() {
        var issuedRequests = 0
        val rows = listOf(
            AssignmentReceipt("arthexis/gway-remote#2", Instant.parse("2026-01-01T00:00:00Z"),
                AgentSubmissionStatus.ACCEPTED),
            AssignmentReceipt("arthexis/gway-remote#3", Instant.parse("2026-01-02T00:00:00Z"),
                AgentSubmissionStatus.FINISHED))
        rule.setContent {
            MaterialTheme {
                // The real Operations screen hosts the section in a vertical layout.
                Column {
                    AgentAssignmentsSection(
                        issues = listOf(JSONObject().put("repository", "arthexis/gway-remote")
                            .put("number", 4).put("title", "Available issue").put("state", "open")
                            .put("eligible", true)),
                        receipts = rows, pendingRef = null, loading = false, historyLoading = false,
                        error = "", historyError = "", nextCursor = null, autoAppendAllowed = false, availableLoaded = false,
                        sending = false, onRefreshHistory = {}, onRefreshAvailable = { issuedRequests++ },
                        onLoadNext = {}, onConfirm = { _, _ -> }, onError = {},
                        expanded = true, onExpandedChange = {}
                    )
                }
            }
        }
        rule.onNodeWithText("arthexis/gway-remote#2").assertExists()
        rule.onNodeWithText("arthexis/gway-remote#3").assertDoesNotExist()
        rule.onNodeWithTag("assignment-tab-finished").performClick().assertIsSelected()
        rule.onNodeWithText("arthexis/gway-remote#3").assertExists()
        rule.onNodeWithText("arthexis/gway-remote#2").assertDoesNotExist()
        rule.runOnIdle { assertEquals(0, issuedRequests) }
        rule.onNodeWithTag("assignment-tab-available").performClick().assertIsSelected()
        rule.onNodeWithText("Available issue").assertExists()
        rule.onNodeWithText("All labels").assertDoesNotExist()
        rule.runOnIdle { assertEquals(1, issuedRequests) }
    }
}
