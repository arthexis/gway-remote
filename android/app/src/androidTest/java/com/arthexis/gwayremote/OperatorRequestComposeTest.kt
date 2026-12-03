package com.arthexis.gwayremote

import androidx.compose.material3.MaterialTheme
import androidx.compose.ui.test.*
import androidx.compose.ui.test.junit4.createComposeRule
import com.arthexis.gwayremote.features.requests.*
import com.arthexis.gwayremote.ui.components.ModulePage
import org.json.JSONObject
import org.junit.Assert.*
import org.junit.Rule
import org.junit.Test

class OperatorRequestComposeTest {
    @get:Rule val rule = createComposeRule()

    private fun question(multiple: Boolean) = OperatorRequest(1L, "a".repeat(32), "thread",
        "Deployment", "Which target?", listOf(RequestChoice("canary", "Canary"),
            RequestChoice("hold", "Hold")), multiple, true, "2026-12-03T02:00:00Z", "pending")

    @Test fun singleChoiceNeedsExplicitConfirmation() {
        var sent: JSONObject? = null
        rule.setContent { MaterialTheme { ModulePage { OperatorRequestCard(question(false), false) { sent = it } } } }
        rule.onNodeWithText("Enviar respuesta").assertIsNotEnabled()
        rule.onNodeWithTag("request-choice-canary").performClick()
        rule.onNodeWithTag("request-choice-hold").performClick()
        rule.onNodeWithText("Enviar respuesta").performScrollTo().performClick()
        rule.onNodeWithText("Cancelar").performClick()
        rule.runOnIdle { assertNull(sent) }
        rule.onNodeWithText("Enviar respuesta").performClick()
        rule.onNodeWithText("Confirmar", substring = false).performClick()
        rule.runOnIdle {
            assertEquals("hold", sent!!.getJSONArray("selected").getString(0))
            assertEquals(1, sent!!.getJSONArray("selected").length())
        }
    }

    @Test fun multipleChoiceAndText() {
        var sent: JSONObject? = null
        rule.setContent { MaterialTheme { ModulePage { OperatorRequestCard(question(true), false) { sent = it } } } }
        rule.onNodeWithTag("request-choice-canary").performClick()
        rule.onNodeWithTag("request-choice-hold").performClick()
        rule.onNodeWithTag("request-text").performScrollTo().performTextInput("Verify after deploy")
        rule.onNodeWithText("Enviar respuesta").performScrollTo().performClick()
        rule.onNodeWithText("Confirmar", substring = false).performClick()
        rule.runOnIdle {
            assertEquals(2, sent!!.getJSONArray("selected").length())
            assertEquals("Verify after deploy", sent!!.getString("text"))
        }
    }
}
