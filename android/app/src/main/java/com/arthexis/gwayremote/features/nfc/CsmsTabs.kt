package com.arthexis.gwayremote.features.nfc

import android.content.Context
import android.content.ContextWrapper
import android.content.Intent
import android.nfc.NfcAdapter
import android.nfc.NfcManager
import android.provider.Settings
import android.view.WindowManager
import androidx.activity.ComponentActivity
import androidx.compose.foundation.layout.*
import androidx.compose.material3.*
import androidx.compose.runtime.*
import androidx.compose.runtime.saveable.rememberSaveable
import androidx.compose.ui.Modifier
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.text.font.FontFamily
import androidx.compose.ui.unit.dp
import androidx.lifecycle.Lifecycle
import androidx.lifecycle.LifecycleEventObserver
import com.arthexis.gwayremote.ui.components.ModulePage

@Composable
internal fun CsmsTabs(
    launch: NfcLaunch? = null,
    onConsumed: (NfcLaunch) -> Unit = {},
    chargers: @Composable () -> Unit
) {
    var selected by rememberSaveable { mutableStateOf(false) }
    val scanning = launch != null || selected
    Column(Modifier.fillMaxSize()) {
        TabRow(selectedTabIndex = if (scanning) 1 else 0) {
            Tab(selected = !scanning, onClick = { selected = false }, text = { Text("Cargadores") })
            Tab(selected = scanning, onClick = { selected = true }, text = { Text("Lector NFC") })
        }
        Box(Modifier.weight(1f)) {
            if (scanning) {
                NfcPanel(launch) {
                    selected = true
                    onConsumed(it)
                }
            } else chargers()
        }
    }
}

private tailrec fun Context.hostActivity(): ComponentActivity? = when (this) {
    is ComponentActivity -> this
    is ContextWrapper -> baseContext.hostActivity()
    else -> null
}

@Composable
private fun NfcPanel(launch: NfcLaunch?, onConsumed: (NfcLaunch) -> Unit) {
    val activity = LocalContext.current.hostActivity()
    var status by remember { mutableStateOf("Lector NFC no disponible.") }
    var disabled by remember { mutableStateOf(false) }
    var reading by remember { mutableStateOf<NfcReading?>(null) }
    var count by remember { mutableIntStateOf(0) }

    LaunchedEffect(launch) {
        if (launch != null) {
            reading = launch.reading
            count++
            onConsumed(launch)
        }
    }

    DisposableEffect(activity) {
        if (activity == null) return@DisposableEffect onDispose {}
        val window = activity.window
        val secure = WindowManager.LayoutParams.FLAG_SECURE
        val previouslySecure = window.attributes.flags and secure != 0
        window.addFlags(secure)
        var reader: NfcAdapter? = null
        var session = 0

        fun stop() {
            session++
            reading = null
            count = 0
            runCatching { reader?.disableReaderMode(activity) }
            reader = null
        }

        fun start() {
            val active = ++session
            disabled = false
            try {
                val adapter = activity.getSystemService(NfcManager::class.java)?.defaultAdapter
                if (adapter == null) {
                    status = "Este dispositivo no tiene lector NFC disponible."
                    return
                }
                if (!adapter.isEnabled) {
                    disabled = true
                    status = "Activa NFC en los ajustes del teléfono y vuelve aquí."
                    return
                }
                adapter.enableReaderMode(activity, { tag ->
                    val scan = readNfcA(tag.id ?: byteArrayOf())
                    activity.runOnUiThread {
                        if (active == session) {
                            reading = scan
                            count++
                        }
                    }
                }, NfcAdapter.FLAG_READER_NFC_A or NfcAdapter.FLAG_READER_SKIP_NDEF_CHECK, null)
                reader = adapter
                status = "Lector activo · Acerca una tarjeta a la parte posterior del teléfono."
            } catch (_: RuntimeException) {
                status = "No se pudo activar el lector NFC. Revisa los ajustes y vuelve a abrir la pestaña."
            }
        }

        val observer = LifecycleEventObserver { _, event ->
            when (event) {
                Lifecycle.Event.ON_RESUME -> start()
                Lifecycle.Event.ON_PAUSE -> stop()
                else -> Unit
            }
        }
        activity.lifecycle.addObserver(observer)
        onDispose {
            activity.lifecycle.removeObserver(observer)
            stop()
            if (!previouslySecure) window.clearFlags(secure)
        }
    }

    ModulePage {
        Text(status)
        if (disabled && activity != null) {
            val settings = Intent(Settings.ACTION_NFC_SETTINGS)
            if (settings.resolveActivity(activity.packageManager) != null) {
                Button(onClick = { activity.startActivity(settings) }) { Text("Abrir ajustes de NFC") }
            }
        }
        reading?.let { scan ->
            Card(Modifier.fillMaxWidth()) {
                Column(Modifier.padding(16.dp), verticalArrangement = Arrangement.spacedBy(8.dp)) {
                    Text("Lectura #$count · NFC-A · ${scan.size} bytes")
                    Text("UID", style = MaterialTheme.typography.labelLarge)
                    Text(scan.uid.ifEmpty { "Sin identificador" },
                        style = MaterialTheme.typography.headlineSmall, fontFamily = FontFamily.Monospace)
                    Text(if (scan.idTag != null) "idTag OCPP candidato: ${scan.idTag}"
                        else "Se esperaban 4 bytes. No se propone un idTag.")
                }
            }
            Text("Retira la tarjeta antes de acercar la siguiente.")
            OutlinedButton(onClick = { reading = null }) { Text("Limpiar lectura") }
        }
        Text("Solo lectura. El UID se borra al salir de esta pantalla. No se consulta ni modifica la autorización de carga.")
    }
}
