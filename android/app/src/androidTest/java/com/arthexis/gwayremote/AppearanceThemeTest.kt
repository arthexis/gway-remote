package com.arthexis.gwayremote

import androidx.compose.foundation.background
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.WindowInsets
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.lightColorScheme
import androidx.compose.material3.darkColorScheme
import androidx.compose.ui.Modifier
import androidx.compose.ui.graphics.toArgb
import androidx.compose.ui.graphics.toPixelMap
import androidx.compose.ui.test.captureToImage
import androidx.compose.ui.test.onRoot
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.setValue
import androidx.compose.ui.test.junit4.createComposeRule
import androidx.compose.ui.test.onNodeWithContentDescription
import androidx.compose.ui.test.onNodeWithText
import androidx.compose.ui.test.performClick
import androidx.compose.ui.graphics.Color
import org.junit.Assert.*
import org.junit.Rule
import org.junit.Test

/** Theme assertions use production Compose components and no network connection. */
class AppearanceThemeTest {
    @get:Rule val rule = createComposeRule()

    @Test fun switchingAppearanceUpdatesMaterialColorsWithoutRecreatingScreen() {
        var selection by mutableStateOf(AppearanceMode.SYSTEM)
        var observedColor = Color.Unspecified
        rule.setContent {
            GwayRemoteTheme(darkTheme = selection.isDark(false)) {
                observedColor = MaterialTheme.colorScheme.background
                androidx.compose.material3.Button(onClick = { selection = AppearanceMode.DARK }) {
                    androidx.compose.material3.Text("Dark")
                }
                androidx.compose.material3.Text("Theme content")
            }
        }
        var light = Color.Unspecified
        rule.runOnIdle { light = observedColor }
        rule.onNodeWithText("Dark").performClick()
        rule.runOnIdle {
            assertEquals(AppearanceMode.DARK, selection)
            assertNotEquals(light, observedColor)
        }
        rule.onNodeWithText("Theme content").assertExists()
    }

    @Test fun systemBarInsetsArePaintedWithTheCurrentTheme() {
        var dark by mutableStateOf(false)
        rule.setContent {
            GwayRemoteTheme(darkTheme = dark) {
                SystemBarLayout(insets = WindowInsets(top = 16, bottom = 16)) {
                    Box(Modifier.fillMaxSize().background(Color.Magenta))
                }
            }
        }

        fun assertBars(expected: Color) {
            val pixels = rule.onRoot().captureToImage().toPixelMap()
            val x = pixels.width / 2
            assertEquals(expected.toArgb(), pixels[x, 4].toArgb())
            assertEquals(expected.toArgb(), pixels[x, pixels.height - 5].toArgb())
            assertEquals(Color.Magenta.toArgb(), pixels[x, pixels.height / 2].toArgb())
        }

        assertBars(lightColorScheme().background)
        rule.runOnIdle { dark = true }
        assertBars(darkColorScheme().background)
    }

    @Test fun updateIndicatorRemainsPresentInBothModes() {
        var dark by mutableStateOf(false)
        rule.setContent {
            GwayRemoteTheme(darkTheme = dark) {
                androidx.compose.foundation.layout.Column {
                    FeatureButton(PaletteAction("app-update", "App update", "update", {}, attention = true))
                    androidx.compose.material3.Button(onClick = { dark = !dark }) {
                        androidx.compose.material3.Text("Toggle theme")
                    }
                }
            }
        }
        rule.onNodeWithContentDescription("Update available").assertExists()
        rule.onNodeWithText("Toggle theme").performClick()
        rule.onNodeWithContentDescription("Update available").assertExists()
    }
}
