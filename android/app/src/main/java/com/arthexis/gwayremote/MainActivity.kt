package com.arthexis.gwayremote

import com.arthexis.gwayremote.ui.shell.CompanionScreen
import com.arthexis.gwayremote.features.watchtower.WatchtowerSession
import androidx.lifecycle.lifecycleScope
import kotlinx.coroutines.launch
import com.arthexis.gwayremote.features.feed.FeedNotifications
import com.arthexis.gwayremote.features.requests.OperatorRequestNotifications
import android.content.Intent
import com.arthexis.gwayremote.features.nfc.NfcLaunch
import com.arthexis.gwayremote.features.nfc.takeNfcLaunch
import com.arthexis.gwayremote.features.feed.PRODUCTION_PACKAGE
import androidx.core.app.ActivityCompat
import androidx.core.content.ContextCompat
import android.Manifest
import android.content.pm.PackageManager

import android.content.Context
import android.os.Bundle
import android.os.Build
import android.graphics.Color as AndroidColor
import androidx.activity.ComponentActivity
import androidx.activity.compose.setContent
import androidx.compose.foundation.isSystemInDarkTheme
import androidx.compose.foundation.background
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.WindowInsets
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.systemBars
import androidx.compose.foundation.layout.windowInsetsPadding
import androidx.compose.runtime.*
import androidx.compose.material3.MaterialTheme
import androidx.compose.ui.Modifier
import androidx.core.view.WindowCompat
import androidx.core.view.WindowInsetsControllerCompat

/** Android entry point only; module navigation and controllers live elsewhere. */
class MainActivity : ComponentActivity() {
    private lateinit var watchtower: WatchtowerSession
    private var requestNavigation by mutableStateOf(0L)

    private var pendingNfc by mutableStateOf<NfcLaunch?>(null)

    override fun onPause() {
        pendingNfc = null
        super.onPause()
    }

    private fun handleRequestIntent(intent: Intent?) {
        if (intent?.action == android.nfc.NfcAdapter.ACTION_TECH_DISCOVERED) {
            pendingNfc = takeNfcLaunch(intent)
            return
        }
        if (intent?.action == Intent.ACTION_VIEW) {
            val callback = intent.dataString ?: return
            intent.data = null
            lifecycleScope.launch { watchtower.accept(callback) }
            return
        }
        if (intent?.action == OperatorRequestNotifications.OPEN) {
            requestNavigation++
            intent.action = null
        }
    }

    override fun onNewIntent(intent: Intent) {
        super.onNewIntent(intent)
        handleRequestIntent(intent)
    }
    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        watchtower = WatchtowerSession(this)
        if (savedInstanceState == null || intent.action != android.nfc.NfcAdapter.ACTION_TECH_DISCOVERED) {
            handleRequestIntent(intent)
        }
        WindowCompat.setDecorFitsSystemWindows(window, false)
        // Android 15+ enforces transparent edge-to-edge system bars; draw their
        // background in Compose instead of relying on deprecated bar colors.
        window.statusBarColor = AndroidColor.TRANSPARENT
        window.navigationBarColor = AndroidColor.TRANSPARENT
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.Q) {
            window.isStatusBarContrastEnforced = false
            window.isNavigationBarContrastEnforced = false
        }
        window.setSoftInputMode(android.view.WindowManager.LayoutParams.SOFT_INPUT_ADJUST_RESIZE)
        UpdateNotifications.createChannel(this)
        UpdateNotifications.schedule(this)
        val store = SecretStore(this)
        FeedNotifications.schedule(this)
        OperatorRequestNotifications.schedule(this)
        if (pendingNfc == null && packageName == PRODUCTION_PACKAGE && Build.VERSION.SDK_INT >= 33 &&
            store.token.isNotBlank() && ContextCompat.checkSelfPermission(this,
                Manifest.permission.POST_NOTIFICATIONS) != PackageManager.PERMISSION_GRANTED) {
            val prefs = getSharedPreferences("feed_notification_permission", Context.MODE_PRIVATE)
            if (!prefs.getBoolean("asked", false)) {
                prefs.edit().putBoolean("asked", true).apply()
                ActivityCompat.requestPermissions(this, arrayOf(Manifest.permission.POST_NOTIFICATIONS), 702)
            }
        }
        setContent {
            val appearancePrefs = remember { getSharedPreferences("appearance", Context.MODE_PRIVATE) }
            var appearance by remember { mutableStateOf(AppearanceMode.fromStored(appearancePrefs.getString("mode", null))) }
            val dark = appearance.isDark(isSystemInDarkTheme())
            GwayRemoteTheme(darkTheme = dark) {
                SideEffect {
                    WindowInsetsControllerCompat(window, window.decorView).apply {
                        isAppearanceLightStatusBars = !dark
                        isAppearanceLightNavigationBars = !dark
                    }
                }
                SystemBarLayout {
                    CompanionScreen(store, appearance, requestNavigation = requestNavigation, watchtower = watchtower,
                        nfcLaunch = pendingNfc, onNfcConsumed = { if (pendingNfc === it) pendingNfc = null }) { next ->
                        appearance = next
                        appearancePrefs.edit().putString("mode", next.name).apply()
                    }
                }
            }
        }
    }

    override fun onResume() {
        super.onResume()
        FeedNotifications.schedule(this)
        OperatorRequestNotifications.schedule(this)
    }
}

/** Paint the entire window before reserving native system bar insets. */
@Composable
internal fun SystemBarLayout(
    insets: WindowInsets = WindowInsets.systemBars,
    content: @Composable () -> Unit
) {
    Box(
        Modifier.fillMaxSize()
            .background(MaterialTheme.colorScheme.background)
            .windowInsetsPadding(insets)
    ) { content() }
}
