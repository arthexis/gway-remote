package com.arthexis.gwayremote.features.nfc

import android.content.ComponentName
import android.content.Context
import android.content.Intent
import android.content.pm.PackageManager
import android.nfc.NfcAdapter
import android.nfc.Tag
import android.nfc.tech.NfcA
import androidx.compose.foundation.layout.*
import androidx.compose.foundation.selection.toggleable
import androidx.compose.material3.*
import androidx.compose.runtime.*
import androidx.compose.ui.Modifier
import androidx.compose.ui.Alignment
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.semantics.Role
import androidx.compose.ui.unit.dp
import androidx.core.content.IntentCompat

// Identity distinguishes consecutive taps of the same card. Never save or log this event.
internal class NfcLaunch(val reading: NfcReading)

private val Context.nfcAlias get() = ComponentName(packageName, "$packageName.NfcLaunch")

private fun Context.autoOpenEnabled() = when (packageManager.getComponentEnabledSetting(nfcAlias)) {
    PackageManager.COMPONENT_ENABLED_STATE_DEFAULT, PackageManager.COMPONENT_ENABLED_STATE_ENABLED -> true
    else -> false
}

internal fun Context.takeNfcLaunch(intent: Intent): NfcLaunch? {
    if (intent.action != NfcAdapter.ACTION_TECH_DISCOVERED) return null
    // Treat incoming intents as untrusted. Only local diagnostics consume the UID.
    return try {
        if (intent.component != nfcAlias || !autoOpenEnabled()) return null
        val tag = IntentCompat.getParcelableExtra(intent, NfcAdapter.EXTRA_TAG, Tag::class.java)
            ?: return null
        if (NfcA::class.java.name !in tag.techList) return null
        tag.id?.takeIf { it.size in 1..10 }?.let { NfcLaunch(readNfcA(it)) }
    } catch (_: RuntimeException) {
        null
    } finally {
        intent.action = null
        intent.replaceExtras(null as android.os.Bundle?)
    }
}

@Composable
internal fun NfcLaunchSetting() {
    val context = LocalContext.current
    val pm = context.packageManager
    if (!pm.hasSystemFeature(PackageManager.FEATURE_NFC)) return
    var enabled by remember { mutableStateOf(context.autoOpenEnabled()) }
    var error by remember { mutableStateOf(false) }
    Row(
        Modifier.fillMaxWidth().toggleable(enabled, role = Role.Switch) { next ->
            try {
                pm.setComponentEnabledSetting(context.nfcAlias,
                    if (next) PackageManager.COMPONENT_ENABLED_STATE_ENABLED
                    else PackageManager.COMPONENT_ENABLED_STATE_DISABLED,
                    PackageManager.DONT_KILL_APP)
                enabled = context.autoOpenEnabled()
                error = enabled != next
            } catch (_: RuntimeException) {
                error = true
            }
        }.padding(vertical = 8.dp),
        verticalAlignment = Alignment.CenterVertically,
        horizontalArrangement = Arrangement.spacedBy(12.dp)
    ) {
        Column(Modifier.weight(1f)) {
            Text("Abrir GWay Remote al detectar tarjetas NFC")
            Text("Se aplica a tarjetas NFC-A. El lector manual sigue disponible.",
                style = MaterialTheme.typography.bodySmall)
        }
        Switch(checked = enabled, onCheckedChange = null)
    }
    if (error) Text("No se pudo cambiar la apertura automática.", color = MaterialTheme.colorScheme.error)
}
