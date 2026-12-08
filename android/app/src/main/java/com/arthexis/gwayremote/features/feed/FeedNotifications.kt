package com.arthexis.gwayremote.features.feed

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
import androidx.work.Constraints
import androidx.work.CoroutineWorker
import androidx.work.ExistingPeriodicWorkPolicy
import androidx.work.ExistingWorkPolicy
import androidx.work.ForegroundInfo
import androidx.work.NetworkType
import androidx.work.OneTimeWorkRequestBuilder
import androidx.work.PeriodicWorkRequestBuilder
import androidx.work.WorkerParameters
import androidx.work.WorkManager
import com.arthexis.gwayremote.BuildConfig
import com.arthexis.gwayremote.MainActivity
import com.arthexis.gwayremote.SecretStore
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.asStateFlow
import kotlinx.coroutines.flow.update
import kotlinx.coroutines.sync.Mutex
import kotlinx.coroutines.sync.withLock
import java.security.MessageDigest
import java.time.Instant
import java.util.concurrent.TimeUnit

private const val CHANNEL = "gway_activity_notifications"
private const val PERIODIC = "gway-feed-notifications"
private const val IMMEDIATE = "gway-feed-notifications-now"
private const val MAX_PAGES = 20
internal const val NOTIFICATION_MAX_AGE_MS = 24 * 60 * 60 * 1000L

internal fun FeedItem.isNotification(now: Long): Boolean =
    eventType == "notification.requested" && category == "notification" &&
        Instant.parse(received).toEpochMilli() in (now - NOTIFICATION_MAX_AGE_MS)..now

internal object FeedNotifications {
    // Process-local invalidation only: no token, notification content or external broadcast.
    private val updates = MutableStateFlow(0L)
    val changes = updates.asStateFlow()
    internal fun received() { updates.update { it + 1 } }

    fun createChannel(context: Context) {
        if (context.packageName != PRODUCTION_PACKAGE) return
        createChannelInternal(context)
    }

    internal fun createLabChannel(context: Context) {
        check(BuildConfig.DEBUG && context.packageName == CANARY_PACKAGE)
        createChannelInternal(context)
    }

    private fun createChannelInternal(context: Context) {
        context.getSystemService(NotificationManager::class.java).createNotificationChannel(
            NotificationChannel(CHANNEL, "GWay notifications", NotificationManager.IMPORTANCE_DEFAULT)
                .apply {
                    description = "Explicit notifications from authorized GWay Remote publishers"
                    lockscreenVisibility = android.app.Notification.VISIBILITY_PRIVATE
                })
    }

    fun schedule(context: Context) {
        if (context.packageName != PRODUCTION_PACKAGE) return
        createChannel(context)
        FeedPush.scheduleRegistration(context)
        val network = Constraints.Builder().setRequiredNetworkType(NetworkType.CONNECTED).build()
        val manager = WorkManager.getInstance(context)
        manager.enqueueUniquePeriodicWork(PERIODIC, ExistingPeriodicWorkPolicy.KEEP,
            PeriodicWorkRequestBuilder<FeedNotificationWorker>(15, TimeUnit.MINUTES)
                .setConstraints(network).build())
        manager.enqueueUniqueWork(IMMEDIATE, ExistingWorkPolicy.KEEP,
            OneTimeWorkRequestBuilder<FeedNotificationWorker>().setConstraints(network).build())
    }

    fun enabled(context: Context): Boolean {
        if (Build.VERSION.SDK_INT >= 33 && ContextCompat.checkSelfPermission(
                context, Manifest.permission.POST_NOTIFICATIONS) != PackageManager.PERMISSION_GRANTED) return false
        val manager = context.getSystemService(NotificationManager::class.java)
        return manager.areNotificationsEnabled() &&
            manager.getNotificationChannel(CHANNEL)?.importance != NotificationManager.IMPORTANCE_NONE
    }

    fun show(context: Context, binding: String, item: FeedItem) {
        val intent = Intent(context, MainActivity::class.java).apply {
            flags = Intent.FLAG_ACTIVITY_NEW_TASK or Intent.FLAG_ACTIVITY_CLEAR_TOP
        }
        val pending = PendingIntent.getActivity(context, 0, intent,
            PendingIntent.FLAG_IMMUTABLE or PendingIntent.FLAG_UPDATE_CURRENT)
        val notification = NotificationCompat.Builder(context, CHANNEL)
            .setSmallIcon(android.R.drawable.ic_dialog_info)
            .setContentTitle(item.title)
            .setContentText(item.summary)
            .setStyle(NotificationCompat.BigTextStyle().bigText(item.summary))
            .setVisibility(NotificationCompat.VISIBILITY_PRIVATE)
            .setContentIntent(pending)
            .setAutoCancel(true)
            .setOnlyAlertOnce(true)
            .build()
        // Stable tag avoids duplicate active notifications on a retried receipt.
        context.getSystemService(NotificationManager::class.java)
            .notify("feed:$binding:${item.seq}", 1, notification)
    }
}

class FeedNotificationWorker(context: Context, params: WorkerParameters) :
    CoroutineWorker(context, params) {
    private companion object { val lock = Mutex() }

    // WorkManager uses a short-lived foreground service for expedited jobs on API < 31.
    override suspend fun getForegroundInfo(): ForegroundInfo {
        val context = applicationContext
        val channel = "gway_feed_sync"
        context.getSystemService(NotificationManager::class.java).createNotificationChannel(
            NotificationChannel(channel, "GWay sync", NotificationManager.IMPORTANCE_LOW))
        return ForegroundInfo(7409, NotificationCompat.Builder(context, channel)
            .setSmallIcon(android.R.drawable.ic_dialog_info)
            .setContentTitle("Checking GWay alerts")
            .setOngoing(true)
            .setVisibility(NotificationCompat.VISIBILITY_PRIVATE)
            .build())
    }

    override suspend fun doWork(): Result = lock.withLock {
        val context = applicationContext
        if (context.packageName != PRODUCTION_PACKAGE) return@withLock Result.success()
        FeedNotifications.createChannel(context)
        if (!FeedNotifications.enabled(context)) return@withLock Result.success()
        val secrets = SecretStore(context)
        val token = secrets.token
        val pushBinding = inputData.getString("pushBinding")
        if (pushBinding != null && !FeedPush.validWake(context, mapOf("kind" to FeedPush.KIND, "binding" to pushBinding)))
            return@withLock Result.success()
        if (!validMobileFeedKey(token)) return@withLock Result.success()
        try {
            val origin = mobileFeedOrigin(secrets.endpoint.ifBlank { FEED_ORIGIN })
            val binding = MessageDigest.getInstance("SHA-256")
                .digest("notification-v1\n$origin\n$token".toByteArray())
                .joinToString("") { "%02x".format(it.toInt() and 255) }
            val prefs = context.getSharedPreferences("feed_notification_cursor", Context.MODE_PRIVATE)
            val cursor = if (prefs.getString("binding", null) == binding) prefs.getLong("seq", 0) else 0L
            val repository = FeedRepository(context, origin)
            val now = System.currentTimeMillis()
            var before: Long? = null
            var high = cursor
            var covered = false
            val candidates = mutableListOf<FeedItem>()
            repeat(MAX_PAGES) {
                if (!covered) {
                    val page = repository.page(token, before)
                    high = maxOf(high, page.items.firstOrNull()?.seq ?: 0L)
                    for (item in page.items) {
                        if (item.seq <= cursor) { covered = true; break }
                        if (item.isNotification(now)) candidates.add(item)
                    }
                    if (!page.more) covered = true
                    // Do not assume receipt timestamps are strictly monotonic.
                    before = page.next
                }
            }
            // Limit a catch-up to the newest 400 receipts. Older receipts remain
            // available in the durable feed; do not repeatedly alert on overflow.
            for (item in candidates.asReversed()) {
                if (secrets.token != token || mobileFeedOrigin(secrets.endpoint.ifBlank { FEED_ORIGIN }) != origin ||
                    !FeedNotifications.enabled(context)) return@withLock Result.success()
                FeedNotifications.show(context, binding, item)
            }
            if (secrets.token != token || mobileFeedOrigin(secrets.endpoint.ifBlank { FEED_ORIGIN }) != origin)
                return@withLock Result.success()
            if (!prefs.edit().putString("binding", binding).putLong("seq", high).commit())
                return@withLock Result.retry()
            if (candidates.isNotEmpty()) FeedNotifications.received()
            Result.success()
        } catch (e: CancellationException) {
            throw e
        } catch (e: FeedHttpError) {
            if (e.status in setOf(401, 403, 404, 405)) Result.success() else Result.retry()
        } catch (_: Exception) {
            Result.retry()
        }
    }
}
