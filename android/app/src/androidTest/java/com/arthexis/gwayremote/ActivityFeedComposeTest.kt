package com.arthexis.gwayremote

import androidx.compose.foundation.rememberScrollState
import androidx.compose.material3.MaterialTheme
import androidx.compose.runtime.*
import androidx.compose.ui.test.*
import androidx.compose.ui.test.junit4.createComposeRule
import com.arthexis.gwayremote.features.feed.*
import com.arthexis.gwayremote.ui.components.ModulePage
import org.junit.Assert.assertEquals
import org.junit.Rule
import org.junit.Test

class ActivityFeedComposeTest {
    @get:Rule val rule = createComposeRule()

    @Test fun pullRefreshUsesExistingScrollContainer() {
        var requests = 0L
        rule.setContent {
            MaterialTheme {
                FeedRefreshHost { request, _ ->
                    SideEffect { requests = request }
                    ModulePage { androidx.compose.material3.Text("Feed") }
                }
            }
        }
        rule.onNodeWithTag("rc-feed-pull-refresh").performTouchInput { swipeDown() }
        rule.waitUntil(5_000) { requests == 1L }
        rule.onNodeWithText("Actualizar actividad").assertDoesNotExist()
    }

    @Test fun reachingEndLoadsEachCursorOnceAndStopsAtFinalPage() {
        var state by mutableStateOf(FeedState(next = 20, more = true))
        val loads = mutableListOf<Long>()
        rule.setContent {
            MaterialTheme {
                val scroll = rememberScrollState()
                ModulePage(scrollState = scroll) {
                    repeat(80) { androidx.compose.material3.Text("Entrada $it") }
                    FeedAutoPagination(scroll, 64, { state.prefetchCursor(false, false, null) }) { cursor ->
                        loads.add(cursor)
                        state = if (cursor == 20L) state.copy(next = 10) else state.copy(next = null, more = false)
                    }
                }
            }
        }
        rule.runOnIdle { assertEquals(emptyList<Long>(), loads) }
        rule.onNodeWithText("Entrada 79").performScrollTo()
        rule.runOnIdle { assertEquals(listOf(20L, 10L), loads) }
    }

    @Test fun filtersOfflineReadAndNavigation() {
        var state by mutableStateOf(FeedState(items = listOf(
            FeedItem(2, "Deploy completed", "Example", "deployment", "success", "2026-11-24T10:00:00Z", "2026-11-24T10:00:00Z"),
            FeedItem(1, "Node connected", "Example", "fleet", "info", "2026-11-24T09:00:00Z", "2026-11-24T09:00:00Z")
        ), next = 1, more = true))
        var category by mutableStateOf<String?>(null)
        var opened = ""
        rule.setContent {
            MaterialTheme {
                ModulePage {
                    FeedContent(state, category, false, true, null, { category = it },
                        { state = state.mark(it) }, { opened = it }, {})
                }
            }
        }
        rule.onNodeWithText("Historial offline").assertExists()
        rule.onNodeWithText("Actualizar actividad").assertDoesNotExist()
        rule.onNodeWithText("deployment", substring = false).performClick()
        rule.onNodeWithText("Deploy completed").assertExists()
        rule.onNodeWithText("Node connected").assertDoesNotExist()
        rule.onNodeWithText("fleet", substring = false).assertExists()
        rule.onNodeWithText("Marcar leído").assertDoesNotExist()
        rule.onNodeWithTag("feed-item-2").performScrollTo().performTouchInput { swipeLeft() }
        rule.waitUntil(5_000) { state.visible(category).none { it.seq == 2L } }
        rule.onNodeWithText("Sin leer").assertDoesNotExist()
        rule.onNodeWithTag("feed-item-2").assertDoesNotExist()
        rule.onNodeWithText("Deploy completed").assertDoesNotExist()
        rule.onNodeWithText("deployment", substring = false).assertDoesNotExist()
        rule.onNodeWithText("Todos").assertIsSelected()
        rule.runOnIdle { assertEquals(null, category) }
        rule.onNodeWithText("Node connected").assertExists()
        rule.onNodeWithContentDescription("Abrir módulo").assertExists()
        rule.onNodeWithText("Abrir módulo").assertDoesNotExist()
        rule.onNodeWithText("Cargar anteriores").assertDoesNotExist()
        rule.runOnIdle { assertEquals("", opened) }
        rule.onNodeWithContentDescription("Abrir módulo").performScrollTo().performClick()
        rule.runOnIdle { assertEquals("system", opened) }
    }
    @Test fun emptyFeedOmitsDecorativeHintAndFiltersButKeepsRequestStatus() {
        rule.setContent {
            MaterialTheme {
                ModulePage {
                    FeedContent(FeedState(), null, false, false, null, {}, {}, {}, {},
                        privateRequests = { show ->
                            if (show) androidx.compose.material3.Text("No hay solicitudes pendientes.")
                        },
                        githubAlerts = {})
                }
            }
        }
        rule.onNodeWithTag("rc-feed-ready").assertExists()
        rule.onNodeWithText("Actividad reciente").assertExists()
        rule.onNodeWithText("desliza hacia abajo", substring = true, ignoreCase = true).assertDoesNotExist()
        rule.onNodeWithText("No hay solicitudes pendientes.").assertExists()
        rule.onNodeWithText("Todos").assertDoesNotExist()
        rule.onNodeWithText("Operaciones").assertDoesNotExist()
        rule.onNodeWithText("github").assertDoesNotExist()
    }

}
