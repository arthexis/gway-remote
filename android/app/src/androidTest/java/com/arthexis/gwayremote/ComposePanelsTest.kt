package com.arthexis.gwayremote

import com.arthexis.gwayremote.features.operations.ModuleOperationViewModel
import com.arthexis.gwayremote.features.operations.ModuleNodeContent
import com.arthexis.gwayremote.features.operations.ModuleNotificationsContent

import androidx.compose.material3.MaterialTheme
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.setValue
import androidx.compose.ui.test.*
import androidx.compose.ui.test.junit4.createComposeRule
import org.junit.Assert.*
import org.junit.Rule
import org.junit.Test

/** Compose parity for current native modules; retired tasks/simulator removed. */
class ComposePanelsTest {
    @get:Rule val rule = createComposeRule()

    @Test fun csmsInspectionSelectsViewWithoutDispatchUntilConfirm() {
        val inspected = mutableListOf<String>()
        var selected by mutableStateOf<String?>(null)
        rule.setContent {
            MaterialTheme {
                CsmsUnifiedPanel(
                    OperationPanel("csms"),
                    onRefresh = {}, onInspect = { inspected.add(it) },
                    selectedView = selected, onSelectView = { selected = it }
                )
            }
        }
        rule.onNodeWithText("Inspect: status", substring = true).performClick()
        rule.onNodeWithText("events", useUnmergedTree = true).performClick()
        rule.runOnIdle {
            assertEquals("events", selected)
            assertTrue(inspected.isEmpty())
        }
        rule.onNodeWithText("Inspect events").performClick()
        rule.runOnIdle { assertEquals(listOf("events"), inspected) }
    }

    @Test fun switchingNotificationTabsNeverAutoRunsActions() {
        val inputs = mutableListOf<String>()
        val executions = mutableListOf<String>()
        rule.setContent {
            MaterialTheme {
                ModuleNotificationsContent(
                    lcd = ModuleOperationViewModel.NotificationRun(),
                    sound = ModuleOperationViewModel.NotificationRun(),
                    motifs = listOf("notice"),
                    onInput = { _, key, _ -> inputs.add(key) },
                    onExecute = { kind, _ -> executions.add(kind) }
                )
            }
        }
        val lcd = rule.onNodeWithText("LCD message")
        val sound = rule.onNodeWithText("Sound")
        fun assertPanel(tab: SemanticsNodeInteraction, action: String) {
            val bottom = tab.assertIsSelected().fetchSemanticsNode().boundsInRoot.bottom
            val button = rule.onNodeWithText(action).assertIsDisplayed()
            assertTrue(button.fetchSemanticsNode().boundsInRoot.top >= bottom)
            rule.runOnIdle {
                assertTrue(inputs.isEmpty())
                assertTrue(executions.isEmpty())
            }
        }
        assertPanel(sound, "Play sound")
        lcd.performTouchInput { click() }
        assertPanel(lcd, "Show on LCD")
        sound.performTouchInput { click() }
        assertPanel(sound, "Play sound")
    }

    @Test fun systemChecksDoNotRequireLegacyPanelChrome() {
        rule.setContent {
            MaterialTheme {
                ModuleNodeContent(
                    ModuleOperationViewModel.SystemCheck(output = """{"result":{"node":"gway-001","mobile_access":"read"}}""")
                )
            }
        }
        rule.onNodeWithText("gway-001").assertExists()
        rule.onNodeWithText("Permisos en la API móvil: Solo lectura").assertExists()
        rule.onNodeWithText("API Health").assertDoesNotExist()
        rule.onNodeWithText("Close panel").assertDoesNotExist()
    }
}
