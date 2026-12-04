package com.arthexis.gwayremote

import com.arthexis.gwayremote.features.deployments.DeploymentConfirmation
import com.arthexis.gwayremote.features.deployments.DeploymentRepositoryDropdown
import com.arthexis.gwayremote.features.deployments.DeploymentRepositorySummary
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.width
import androidx.compose.ui.Modifier
import androidx.compose.ui.geometry.Offset
import androidx.compose.ui.unit.dp
import androidx.compose.material3.MaterialTheme
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.setValue
import androidx.compose.ui.test.*
import androidx.compose.ui.test.junit4.createComposeRule
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Rule
import org.junit.Test

/** UI-only: neither confirmation nor repository selection dispatches a deployment. */
class DeploymentConfirmationTest {
    @get:Rule val rule = createComposeRule()

    @Test fun confirmationStartsUncheckedAndLabelIsClickable() {
        var confirmed by mutableStateOf(false)
        rule.setContent {
            MaterialTheme {
                DeploymentConfirmation("ocpp-csms", confirmed) { confirmed = it }
            }
        }
        rule.runOnIdle { assertFalse(confirmed) }
        rule.onNodeWithTag("rc-deploy-confirm").assertIsOff()
        rule.awaitExportedControl("rc-deploy-confirm") { it.isCheckable && !it.isChecked }
        rule.onNodeWithText("Confirm deployment of ocpp-csms").performClick()
        rule.runOnIdle { assertTrue(confirmed) }
        rule.onNodeWithText("Confirm deployment of ocpp-csms").performClick()
        rule.runOnIdle { assertFalse(confirmed) }
    }

    @Test fun repositoryDropdownUsesTheFullFieldAndChangesOnlySelection() {
        var selected by mutableStateOf("remote")
        var busy by mutableStateOf(false)
        var selections = 0
        rule.setContent {
            MaterialTheme {
                Box(Modifier.width(280.dp)) {
                    DeploymentRepositoryDropdown(
                        mapOf("remote" to "arthexis/gway-remote", "wire" to "arthexis/gway-wire"),
                        selected, busy
                    ) { selected = it; selections++ }
                }
            }
        }
        val field = rule.onNodeWithTag("rc-deploy-repository")
        field.assertWidthIsEqualTo(280.dp)
        field.performTouchInput { click(Offset(width - 10f, height / 2f)) }
        rule.onNodeWithText("arthexis/gway-wire").assertIsDisplayed()
        rule.runOnIdle { assertTrue(selected == "remote" && selections == 0) }
        rule.onNodeWithText("arthexis/gway-wire").performClick()
        rule.runOnIdle { assertTrue(selected == "wire" && selections == 1); busy = true }
        field.assertIsNotEnabled()
        field.performTouchInput { click(Offset(10f, height / 2f)) }
        rule.onNodeWithText("arthexis/gway-remote").assertDoesNotExist()
        rule.runOnIdle { assertTrue(selected == "wire" && selections == 1) }
    }

    @Test fun repositoryMetadataKeepsShortVisibleAndFullAccessibleRevisionInSummary() {
        val sha = "0123456789abcdef".repeat(2) + "01234567"
        rule.setContent {
            MaterialTheme {
                DeploymentRepositorySummary(sha, "2026-12-04T17:10:00Z")
            }
        }
        val summary = "rc-deploy-revision-summary"
        rule.onNodeWithTag(summary).assertIsDisplayed()
        rule.onNodeWithText("Revisión disponible: " + sha.take(12), useUnmergedTree = true)
            .assert(hasAnyAncestor(hasTestTag(summary)))
        rule.onNodeWithContentDescription("Revisión disponible: $sha", useUnmergedTree = true)
            .assertExists()
        rule.onNodeWithText("Actualizada:", substring = true, useUnmergedTree = true)
            .assert(hasAnyAncestor(hasTestTag(summary)))
    }

}
