package com.arthexis.gwayremote.ui.shell

import com.arthexis.gwayremote.*
import com.arthexis.gwayremote.ui.components.ModuleHeader
import com.arthexis.gwayremote.ui.components.ModuleSectionTitle
import com.arthexis.gwayremote.ui.components.ModuleLoading
import com.arthexis.gwayremote.ui.components.ModuleNotice
import com.arthexis.gwayremote.ui.components.ModuleActions
import com.arthexis.gwayremote.ui.components.CardLinkButton

import androidx.compose.foundation.layout.*
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.verticalScroll
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.filled.Home
import androidx.compose.material.icons.filled.Settings
import androidx.compose.material3.*
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.withContext
import androidx.compose.ui.Modifier
import androidx.compose.ui.ExperimentalComposeUiApi
import androidx.compose.ui.platform.testTag
import androidx.compose.ui.semantics.testTagsAsResourceId
import androidx.compose.ui.Alignment
import androidx.compose.ui.semantics.LiveRegionMode
import androidx.compose.ui.semantics.liveRegion
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.text.input.PasswordVisualTransformation
import androidx.compose.ui.unit.dp

/** The drawer is an overlay; its children select destinations, not panels. */
@OptIn(ExperimentalComposeUiApi::class)
@Composable
internal fun ModuleDrawerContent(
    selectedId: String,
    onSelect: (String) -> Unit
) {
    ModalDrawerSheet(Modifier.widthIn(max = 340.dp)) {
        Column(Modifier.fillMaxHeight().verticalScroll(rememberScrollState()).padding(12.dp),
            verticalArrangement = Arrangement.spacedBy(4.dp)) {
            Text("GWay Remote", style = MaterialTheme.typography.titleLarge,
                modifier = Modifier.padding(horizontal = 16.dp, vertical = 14.dp))
            HorizontalDivider()
            ModuleRegistry.drawerModules.forEach { module ->
                val image = when (module.id) {
                    ModuleRegistry.HOME -> Icons.Filled.Home
                    ModuleRegistry.SETTINGS -> Icons.Filled.Settings
                    else -> AppIconRegistry.get(module.icon)
                }
                NavigationDrawerItem(
                    selected = selectedId == module.id,
                    modifier = Modifier.testTag("rc-nav-" + module.id).semantics { testTagsAsResourceId = true },
                    onClick = { onSelect(module.id) },
                    icon = { Icon(image, contentDescription = null) },
                    label = { Text(module.label) }
                )
            }
        }
    }
}

/** Home is about the Android app; backend diagnostics have their own module. */
@Composable
internal fun ModuleHomePage(
    installedVersion: String,
    availableUpdate: AvailableUpdate?,
    updateStatus: String,
    updating: Boolean,
    onOpenUpdate: () -> Unit,
    updatesEnabled: Boolean = true
) {
    ElevatedCard(Modifier.fillMaxWidth()) {
        Row(Modifier.fillMaxWidth().padding(start = 16.dp, top = 12.dp, bottom = 12.dp, end = 4.dp),
            verticalAlignment = Alignment.CenterVertically) {
            Column(Modifier.weight(1f), verticalArrangement = Arrangement.spacedBy(4.dp)) {
                Text("GWay Remote", style = MaterialTheme.typography.titleLarge)
                val body = MaterialTheme.typography.bodyMedium
                Text("Versión instalada: " + installedVersion, style = body)
                if (!updatesEnabled) Text(AppUpdateChannel.CANARY_NOTICE, style = body)
                else availableUpdate?.let { Text("Actualización disponible: " + it.version, style = body) }
                ModuleLoading(updating)
                if (updatesEnabled && updateStatus.isNotBlank()) {
                    Text(updateStatus, style = body,
                        color = if (updateStatus.startsWith("Update check failed")) MaterialTheme.colorScheme.error
                            else MaterialTheme.colorScheme.onSurfaceVariant,
                        modifier = Modifier.semantics { liveRegion = LiveRegionMode.Polite })
                }
            }
            CardLinkButton("Actualizaciones", onClick = onOpenUpdate)
        }
    }
}

@Composable
internal fun ModuleUpdatePage(
    update: AvailableUpdate?,
    updateStatus: String,
    updating: Boolean,
    apkReady: Boolean,
    onCheck: () -> Unit,
    onDownload: () -> Unit,
    onInstall: () -> Unit,
    updatesEnabled: Boolean = true,
    onBack: (() -> Unit)? = null
) {
    LaunchedEffect(updatesEnabled) { if (updatesEnabled) onCheck() }
    Column(verticalArrangement = Arrangement.spacedBy(12.dp)) {
        onBack?.let { TextButton(onClick = it) { Text("Volver a Inicio") } }
        ModuleHeader("Actualizaciones de la app")
        ModuleLoading(updating)
        Text(if (!updatesEnabled) AppUpdateChannel.CANARY_NOTICE
            else if (update == null) "No hay una actualización disponible detectada."
            else "Nueva versión: " + update.version)
        ModuleNotice(if (updatesEnabled) updateStatus else "",
                    isError = updateStatus.startsWith("Update check failed"))
        if (updatesEnabled && updateStatus.startsWith("Update check failed")) {
            OutlinedButton(onClick = onCheck, enabled = !updating) { Text("Reintentar") }
        }
        if (updatesEnabled && update != null) {
            Button(onClick = onDownload, enabled = !updating) {
                Text("Descargar y verificar APK")
            }
            if (apkReady) {
                OutlinedButton(onClick = onInstall, enabled = !updating) {
                    Text("Instalar APK verificado")
                }
            }
        }
    }
}

@OptIn(ExperimentalComposeUiApi::class)
@Composable
internal fun ModuleSettingsPage(
    settings: CompanionSettingsState,
    appearance: AppearanceMode,
    onAppearanceChange: (AppearanceMode) -> Unit,
    onEndpointChange: (String) -> Unit,
    onTokenChange: (String) -> Unit,
    onSave: () -> Unit,
    feedback: String,
    onOpenBenchmark: () -> Unit = {},
    savedConnection: Pair<String, String>? = null
) {
    val saved = savedConnection?.takeIf { it.first.isNotBlank() && it.second.isNotBlank() }
    val currentIsSaved = saved != null && saved.first == settings.endpoint.trim() && saved.second == settings.token
    var apiHealth by remember(saved) { mutableStateOf<String?>(null) }
    LaunchedEffect(saved) {
        if (saved != null) {
            apiHealth = "Comprobando la API…"
            apiHealth = try {
                val response = withContext(Dispatchers.IO) {
                    ApiClient(saved.first, saved.second).request("/api/v1/health")
                }
                if (response.optString("status") == "ok" && response.optString("api") == "gway-remote/v1") {
                    "✓ API disponible"
                } else "Respuesta de API inesperada"
            } catch (e: CancellationException) {
                throw e
            } catch (e: ApiException) {
                if (e.status in setOf(401, 403)) "La API rechazó la credencial" else "API no disponible (HTTP ${e.status})"
            } catch (_: Exception) {
                "No se pudo conectar con la API"
            }
        }
    }
    Column(verticalArrangement = Arrangement.spacedBy(12.dp)) {
        ModuleSectionTitle("Apariencia")
        ModuleActions {
            AppearanceMode.entries.forEach { mode ->
                FilterChip(
                    selected = appearance == mode,
                    onClick = { onAppearanceChange(mode) },
                    label = { Text(mode.label) }
                )
            }
        }
        HorizontalDivider()
        ModuleSectionTitle("API")
        OutlinedTextField(settings.endpoint, onEndpointChange, label = { Text("HTTPS endpoint") },
            modifier = Modifier.fillMaxWidth(), singleLine = true)
        OutlinedTextField(settings.token, onTokenChange, label = { Text("Bearer token") },
            visualTransformation = PasswordVisualTransformation(),
            modifier = Modifier.fillMaxWidth(), singleLine = true)
        Button(onClick = onSave) { Text("Guardar configuración") }
        ModuleNotice(feedback, isError = feedback != "Configuración guardada")
        if (currentIsSaved) {
            apiHealth?.let {
                Text(it, modifier = Modifier.testTag("rc-api-health").semantics {
                    testTagsAsResourceId = true
                    liveRegion = LiveRegionMode.Polite
                })
            }
        }
        OutlinedButton(onClick = onOpenBenchmark, enabled = saved != null) { Text("Medir rendimiento") }
    }
}
