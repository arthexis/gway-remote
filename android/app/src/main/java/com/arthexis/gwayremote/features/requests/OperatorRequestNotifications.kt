package com.arthexis.gwayremote.features.requests

import android.Manifest
import android.app.NotificationChannel
import android.app.NotificationManager
import android.app.PendingIntent
import android.content.Context
import android.content.Intent
import android.content.pm.PackageManager
import android.os.Build
import androidx.core.app.NotificationCompat
import androidx.core.content.ContextCompat
import androidx.work.*
import com.arthexis.gwayremote.MainActivity
import com.arthexis.gwayremote.SecretStore
import com.arthexis.gwayremote.features.feed.PRODUCTION_PACKAGE
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.sync.Mutex
import kotlinx.coroutines.sync.withLock
import java.util.concurrent.TimeUnit

/** Pure decision shared by worker and JVM acceptance tests. */
internal enum class RequestNoticeDecision { SHOW, CLEAR, IGNORE }
internal fun requestNoticeDecision(originalToken: String, currentToken: String, hasPending: Boolean): RequestNoticeDecision =
    when {
        originalToken != currentToken -> RequestNoticeDecision.IGNORE
        hasPending -> RequestNoticeDecision.SHOW
        else -> RequestNoticeDecision.CLEAR
    }

internal object OperatorRequestNotifications {
    const val OPEN = "com.arthexis.gwayremote.OPEN_OPERATOR_REQUESTS"
    private const val CHANNEL = "gway_operator_requests"
    private const val PERIODIC = "gway-operator-requests"
    private const val NOW = "gway-operator-requests-now"
    private const val TAG = "operator-requests"
    private const val ID = 31

    fun schedule(context: Context) {
        if (context.packageName != PRODUCTION_PACKAGE) return
        val manager = WorkManager.getInstance(context)
        if (!validRequestToken(SecretStore(context).let { mobileRequestToken(it.endpoint, it.token) })) {
            manager.cancelUniqueWork(PERIODIC)
            manager.cancelUniqueWork(NOW)
            clear(context)
            return
        }
        val channel = NotificationChannel(CHANNEL, "Solicitudes de operador", NotificationManager.IMPORTANCE_DEFAULT)
        channel.description = "Aviso privado de preguntas pendientes"
        channel.lockscreenVisibility = android.app.Notification.VISIBILITY_PRIVATE
        context.getSystemService(NotificationManager::class.java).createNotificationChannel(channel)
        val constraints = Constraints.Builder().setRequiredNetworkType(NetworkType.CONNECTED).build()
        manager.enqueueUniquePeriodicWork(PERIODIC, ExistingPeriodicWorkPolicy.KEEP,
            PeriodicWorkRequestBuilder<OperatorRequestWorker>(15, TimeUnit.MINUTES).setConstraints(constraints).build())
        manager.enqueueUniqueWork(NOW, ExistingWorkPolicy.KEEP,
            OneTimeWorkRequestBuilder<OperatorRequestWorker>().setConstraints(constraints).build())
    }

    fun clear(context: Context) {
        context.getSystemService(NotificationManager::class.java).cancel(TAG, ID)
    }

    fun enabled(context: Context): Boolean {
        if (Build.VERSION.SDK_INT >= 33 && ContextCompat.checkSelfPermission(context,
                Manifest.permission.POST_NOTIFICATIONS) != PackageManager.PERMISSION_GRANTED) return false
        val manager = context.getSystemService(NotificationManager::class.java)
        return manager.areNotificationsEnabled() && manager.getNotificationChannel(CHANNEL)?.importance != NotificationManager.IMPORTANCE_NONE
    }

    fun show(context: Context) {
        if (Build.VERSION.SDK_INT >= 33 && ContextCompat.checkSelfPermission(context,
                Manifest.permission.POST_NOTIFICATIONS) != PackageManager.PERMISSION_GRANTED) return
        val manager = context.getSystemService(NotificationManager::class.java)
        if (!manager.areNotificationsEnabled() ||
            manager.getNotificationChannel(CHANNEL)?.importance == NotificationManager.IMPORTANCE_NONE) return
        val intent = Intent(context, MainActivity::class.java).setAction(OPEN)
            .addFlags(Intent.FLAG_ACTIVITY_CLEAR_TOP or Intent.FLAG_ACTIVITY_SINGLE_TOP)
        val pending = PendingIntent.getActivity(context, ID, intent,
            PendingIntent.FLAG_IMMUTABLE or PendingIntent.FLAG_UPDATE_CURRENT)
        val notice = NotificationCompat.Builder(context, CHANNEL)
            .setSmallIcon(android.R.drawable.ic_dialog_info)
            .setContentTitle("Solicitud de operador")
            .setContentText("Hay preguntas pendientes. Abre GWay Remote para responder.")
            .setVisibility(NotificationCompat.VISIBILITY_PRIVATE)
            .setContentIntent(pending)
            .addAction(android.R.drawable.ic_menu_edit, "Responder", pending)
            .setAutoCancel(true)
            .setOnlyAlertOnce(true)
            .build()
        // Never place question bodies, answers, credentials or task IDs in Android notifications.
        manager.notify(TAG, ID, notice)
    }
}

class OperatorRequestWorker(context: Context, params: WorkerParameters) : CoroutineWorker(context, params) {
    private companion object { val lock = Mutex() }

    override suspend fun doWork(): Result = lock.withLock {
        val context = applicationContext
        if (context.packageName != PRODUCTION_PACKAGE) return@withLock Result.success()
        val token = SecretStore(context).let { mobileRequestToken(it.endpoint, it.token) }
        if (!validRequestToken(token)) return@withLock Result.success()
        try {
            val binding = requestHash("operator-notice-v1\n$REQUEST_ORIGIN\n$token")
            val prefs = context.getSharedPreferences("operator_request_notice_cursor", Context.MODE_PRIVATE)
            val savedBinding = prefs.getString("binding", null)
            val resume = if (savedBinding == binding) prefs.getLong("resume", 0L).coerceAtLeast(0L) else 0L
            val client = OperatorRequestTransport(token)
            val scan = scanPendingNotices(resume) { pendingOperatorRequests(client, it) }
            val currentToken = SecretStore(context).let { mobileRequestToken(it.endpoint, it.token) }
            when (requestNoticeDecision(token, currentToken, scan.items.isNotEmpty())) {
                RequestNoticeDecision.IGNORE -> Unit
                RequestNoticeDecision.CLEAR -> OperatorRequestNotifications.clear(context)
                RequestNoticeDecision.SHOW -> {
                    val saved = prefs.getStringSet("ids", emptySet())?.toSet() ?: emptySet()
                    val claims = requestNoticeClaims(savedBinding, binding, saved, scan.items.map { it.id })
                    if (OperatorRequestNotifications.enabled(context)) {
                        // Claim before posting: a crash may miss an alert, but cannot replay it.
                        if (!prefs.edit().putString("binding", binding).putLong("resume", scan.resume)
                                .putStringSet("ids", claims ?: if (savedBinding == binding) saved else emptySet()).commit())
                            return@withLock Result.retry()
                        if (claims != null && SecretStore(context).let { mobileRequestToken(it.endpoint, it.token) } == token)
                            OperatorRequestNotifications.show(context)
                    }
                }
            }
            Result.success()
        } catch (e: CancellationException) { throw e }
        catch (e: RequestHttpError) {
            if (SecretStore(context).let { mobileRequestToken(it.endpoint, it.token) } != token) return@withLock Result.success()
            if (e.status in setOf(401, 403, 404)) {
                OperatorRequestNotifications.clear(context)
                Result.success()
            } else Result.retry()
        } catch (_: Exception) { Result.retry() }
    }
}
