package com.arthexis.gwayremote.features.githubhealth

import android.content.ActivityNotFoundException
import android.content.Intent
import android.net.Uri
import androidx.compose.foundation.layout.*
import androidx.compose.material3.*
import androidx.compose.runtime.*
import androidx.compose.ui.Modifier
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.unit.dp
import com.arthexis.gwayremote.ApiClient
import com.arthexis.gwayremote.features.feed.safeFeedLink
import com.arthexis.gwayremote.ui.components.CardLinkButton
import com.arthexis.gwayremote.ui.components.ModuleNotice
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.withContext
import org.json.JSONObject
import java.net.URI

private val allowedRepos = setOf(
    "arthexis/ocpp-csms", "arthexis/gway-remote", "arthexis/ocpp-simulator",
    "arthexis/gway-rfid", "arthexis/gway-ap-kiosk"
)

internal fun isSupportedHealthScope(names: Set<String>): Boolean =
    names.isNotEmpty() && names.all { it in allowedRepos }

internal data class GitHubActivityAlert(
    val id: String, val repository: String, val title: String, val action: String, val url: String?
)

internal fun actionableGitHubAlerts(report: JSONObject): List<GitHubActivityAlert> {
    if (report.optString("status") != "available") return emptyList()
    val repositories = report.optJSONArray("repositories") ?: return emptyList()
    val names = (0 until repositories.length()).map {
        repositories.optJSONObject(it)?.optString("name").orEmpty()
    }.toSet()
    if (!isSupportedHealthScope(names)) return emptyList()
    val alerts = report.optJSONArray("alerts") ?: return emptyList()
    return (0 until alerts.length()).mapNotNull { index ->
        val row = alerts.optJSONObject(index) ?: return@mapNotNull null
        val id = row.optString("id")
        val repo = row.optString("repository")
        val title = row.optString("title").trim()
        val action = (row.opt("next_action") as? String).orEmpty().trim()
        if (row.optString("state") != "ACTIVE" || id.isBlank() || repo !in names ||
            title.isBlank() || action.isBlank() || action.equals("none", ignoreCase = true)) return@mapNotNull null
        val url = safeFeedLink(row.optString("evidence_url"))?.takeIf {
            val uri = URI(it)
            uri.host.equals("github.com", ignoreCase = true) && uri.path.startsWith("/$repo/")
        }
        GitHubActivityAlert(id, repo, title.take(160), action.take(240), url)
    }.distinctBy { it.repository to it.id }.take(100)
}

/** Reuse the authenticated report as a private projection. Do not republish
 * report details into the global activity outbox, persist them, or send push. */
@Composable
internal fun GitHubActivityAlerts(endpoint: String, token: String, refresh: Long, visible: Boolean) {
    val context = LocalContext.current
    var alerts by remember(endpoint, token) { mutableStateOf(emptyList<GitHubActivityAlert>()) }
    var unavailable by remember(endpoint, token) { mutableStateOf(false) }
    var badLink by remember(endpoint, token) { mutableStateOf(false) }
    LaunchedEffect(endpoint, token, refresh) {
        try {
            val report = withContext(Dispatchers.IO) {
                ApiClient(endpoint.trim(), token).request("/api/v1/github-health")
            }
            // Replace by identity instead of appending the hourly report.
            alerts = actionableGitHubAlerts(report)
            unavailable = report.optString("status") != "available"
        } catch (e: CancellationException) { throw e }
        catch (_: Exception) {
            alerts = emptyList()
            unavailable = true
        }
    }
    if (!visible) return
    ModuleNotice(if (unavailable) "Informe de GitHub no disponible" else null)
    ModuleNotice(if (badLink) "No se pudo abrir el enlace" else null)
    alerts.forEach { alert ->
        key(alert.repository, alert.id) {
            OutlinedCard(Modifier.fillMaxWidth()) {
                Row(Modifier.fillMaxWidth().padding(12.dp)) {
                    Column(Modifier.weight(1f), verticalArrangement = Arrangement.spacedBy(4.dp)) {
                        Text(alert.title, style = MaterialTheme.typography.titleSmall)
                        Text(alert.repository, style = MaterialTheme.typography.bodySmall)
                        Text("Siguiente acción: " + alert.action)
                    }
                    alert.url?.let { link ->
                        CardLinkButton("Abrir evidencia en GitHub", onClick = {
                            try {
                                context.startActivity(Intent(Intent.ACTION_VIEW, Uri.parse(link)))
                                badLink = false
                            } catch (_: ActivityNotFoundException) { badLink = true }
                            catch (_: SecurityException) { badLink = true }
                        }, external = true)
                    }
                }
            }
        }
    }
}
