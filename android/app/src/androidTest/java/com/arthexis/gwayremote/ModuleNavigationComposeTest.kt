package com.arthexis.gwayremote

import com.arthexis.gwayremote.ui.shell.ModuleDrawerContent
import com.arthexis.gwayremote.ui.shell.ModuleHomePage
import com.arthexis.gwayremote.ui.shell.ModuleUpdatePage
import com.arthexis.gwayremote.features.feed.*
import com.arthexis.gwayremote.ui.components.ModulePage

import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Text
import com.arthexis.gwayremote.features.nfc.CsmsTabs
import com.arthexis.gwayremote.features.nfc.NfcLaunch
import com.arthexis.gwayremote.features.nfc.readNfcA
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.setValue
import androidx.compose.ui.test.*
import androidx.compose.ui.test.junit4.createComposeRule
import org.junit.Assert.assertEquals
import org.junit.Rule
import org.junit.Test

class ModuleNavigationComposeTest {
    @get:Rule val rule = createComposeRule()

    @Test fun coldAndWarmNfcLaunchShowFirstReadWithoutRetapping() {
        val card = readNfcA(byteArrayOf(0, 1, 2, 3))
        var pending by mutableStateOf<NfcLaunch?>(NfcLaunch(card))
        rule.setContent {
            MaterialTheme {
                CsmsTabs(pending, { pending = null }) { Text("CSMS content") }
            }
        }
        rule.onNodeWithText("00010203").assertExists()
        rule.runOnIdle { assertEquals(null, pending) }
        rule.onNodeWithText("Cargadores").performClick()
        rule.onNodeWithText("00010203").assertDoesNotExist()
        rule.runOnIdle { pending = NfcLaunch(card) }
        rule.onNodeWithText("00010203").assertExists()
        rule.runOnIdle { assertEquals(null, pending) }
        rule.onNodeWithText("Cargadores").performClick()
        rule.onNodeWithText("Lector NFC").performClick()
        rule.onNodeWithText("00010203").assertDoesNotExist()
    }

    @Test fun nfcTabReplacesChargerContentOnlyWhileSelected() {
        rule.setContent { MaterialTheme { CsmsTabs { Text("CSMS content") } } }
        rule.onNodeWithText("CSMS content").assertExists()
        rule.onNodeWithText("Lector NFC").performClick()
        rule.onNodeWithText("CSMS content").assertDoesNotExist()
        rule.onNodeWithText("Solo lectura.", substring = true).assertExists()
        rule.onNodeWithText("Cargadores").performClick()
        rule.onNodeWithText("CSMS content").assertExists()
        rule.onNodeWithText("Solo lectura.", substring = true).assertDoesNotExist()
    }

    @Test fun drawerSelectsAnEntireModuleWithoutOpeningASecondPanel() {
        var selected by mutableStateOf(ModuleRegistry.HOME)
        rule.setContent {
            MaterialTheme {
                ModuleDrawerContent(selectedId = selected,
                    onSelect = { selected = it })
            }
        }
        rule.onNodeWithText("Inicio").assertExists()
        rule.onNodeWithText("Nodos").performClick()
        rule.runOnIdle { assertEquals("system", selected) }
        rule.onNodeWithText("Configuración").performScrollTo().performClick()
        rule.runOnIdle { assertEquals(ModuleRegistry.SETTINGS, selected) }
        rule.onNodeWithText("Medir rendimiento").assertDoesNotExist()
        rule.onNodeWithText("Actualizaciones de la app").assertDoesNotExist()
        rule.onNodeWithText("MCP Access").assertDoesNotExist()
        rule.onNodeWithText("Filter operations").assertDoesNotExist()
        rule.onNodeWithText("More tools and settings").assertDoesNotExist()
    }

    @Test fun homeHasOnlyAppInformationAndUpdateEntry() {
        rule.setContent {
            MaterialTheme {
                ModuleHomePage(
                    installedVersion = "1.2.3",
                    availableUpdate = null,
                    updateStatus = "App is up to date",
                    updating = false,
                    onOpenUpdate = {}
                )
            }
        }
        rule.onNodeWithText("Versión instalada: 1.2.3").assertExists()
        rule.onNodeWithContentDescription("Actualizaciones").assertExists()
        rule.onNodeWithText("App is up to date").assertExists()
        rule.onNodeWithText("Aplicación").assertDoesNotExist()
        rule.onNodeWithText("API:", substring = true).assertDoesNotExist()
        rule.onNodeWithText("Actualizaciones").assertDoesNotExist()
        rule.onNodeWithText("Sin actualización pendiente detectada").assertDoesNotExist()
        rule.onNodeWithText("Comprobar").assertDoesNotExist()
        rule.onNodeWithText("Configuración").assertDoesNotExist()
        rule.onNodeWithText("Abre el menú", substring = true).assertDoesNotExist()
        rule.onNodeWithText("Response").assertDoesNotExist()
        rule.onNodeWithText("Filter operations").assertDoesNotExist()
    }

    @Test fun updatesCheckOncePerEntryNotRecomposition() {
        var open by mutableStateOf(false)
        var status by mutableStateOf("Ready")
        var checks = 0
        rule.setContent {
            MaterialTheme {
                if (open) ModuleUpdatePage(null, status, false, false, { checks++ }, {}, {}, onBack = { open = false })
                else ModuleHomePage("1.2.3", null, status, false, { open = true })
            }
        }
        rule.onNodeWithContentDescription("Actualizaciones").performClick()
        rule.onNodeWithText("Comprobar actualizaciones").assertDoesNotExist()
        rule.runOnIdle { assertEquals(1, checks); status = "Checked" }
        rule.onNodeWithText("Checked").assertExists()
        rule.runOnIdle { assertEquals(1, checks) }
        rule.onNodeWithText("Volver a Inicio").performClick()
        rule.onNodeWithContentDescription("Actualizaciones").performClick()
        rule.runOnIdle { assertEquals(2, checks) }
    }

    @Test fun failedAutomaticUpdateCheckCanBeRetriedWithoutDownloadOrInstall() {
        var status by mutableStateOf("Update check failed: offline")
        var busy by mutableStateOf(false)
        var checks = 0
        var transfers = 0
        rule.setContent {
            MaterialTheme {
                ModuleUpdatePage(null, status, busy, false, { checks++ },
                    { transfers++ }, { transfers++ })
            }
        }
        rule.onNodeWithText("Reintentar").assertIsEnabled().performClick()
        rule.runOnIdle {
            assertEquals(2, checks) // entry plus explicit retry
            assertEquals(0, transfers)
            busy = true
        }
        rule.onNodeWithText("Reintentar").assertIsNotEnabled()
        rule.runOnIdle { busy = false; status = "App is up to date" }
        rule.onNodeWithText("Reintentar").assertDoesNotExist()
        rule.runOnIdle { assertEquals(2, checks); assertEquals(0, transfers) }
    }

    @Test fun feedRemovesWholeReadCardOnlyAfterSuccess() {
        fun item(seq: Long) = FeedItem(seq, "Article $seq", "Summary $seq", "deployment", "success",
            "2026-11-24T10:00:00Z", "2026-11-24T10:00:00Z")
        var state by mutableStateOf(FeedState(items = listOf(item(2), item(1))))
        var fail = true
        var attempts = 0
        rule.setContent {
            MaterialTheme { ModulePage {
                FeedContent(state, null, false, false, null, {},
                    { attempts++; if (!fail) state = state.mark(it) }, {}, {})
            } }
        }
        rule.onAllNodesWithText("Sin leer").assertCountEquals(0)
        rule.onNodeWithTag("feed-item-2").assertExists()
        rule.onNodeWithTag("feed-item-2").performScrollTo().performTouchInput { swipeLeft() }
        rule.waitUntil(5_000) { attempts >= 1 }
        rule.onNodeWithTag("feed-item-2").assertExists()
        rule.runOnIdle { fail = false }
        rule.onNodeWithTag("feed-item-2").performScrollTo().performTouchInput { swipeLeft() }
        rule.waitUntil(5_000) { state.visible(null).none { it.seq == 2L } }
        rule.onNodeWithTag("feed-item-2").assertDoesNotExist()
        rule.onNodeWithText("Summary 2").assertDoesNotExist()
        rule.onNodeWithTag("feed-item-1").assertExists()
    }
}
