package com.arthexis.gwayremote.features.feed

import android.content.Context
import androidx.work.Constraints
import androidx.work.CoroutineWorker
import androidx.work.ExistingPeriodicWorkPolicy
import androidx.work.ExistingWorkPolicy
import androidx.work.NetworkType
import androidx.work.OneTimeWorkRequestBuilder
import androidx.work.OutOfQuotaPolicy
import androidx.work.PeriodicWorkRequestBuilder
import androidx.work.WorkManager
import androidx.work.WorkerParameters
import androidx.work.workDataOf
import com.arthexis.gwayremote.BuildConfig
import com.arthexis.gwayremote.SecretStore
import com.google.android.gms.tasks.Tasks
import com.google.firebase.FirebaseApp
import com.google.firebase.FirebaseOptions
import com.google.firebase.messaging.FirebaseMessaging
import com.google.firebase.messaging.FirebaseMessagingService
import com.google.firebase.messaging.RemoteMessage
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.withContext
import org.json.JSONObject
import java.net.Proxy
import java.net.URL
import java.security.MessageDigest
import java.util.UUID
import java.util.concurrent.TimeUnit
import javax.net.ssl.HttpsURLConnection

internal object FeedPush {
    const val KIND = "gway_mud_watch_v1"
    private const val RENEW_MS = 4 * 60 * 60 * 1000L
    private val nonce = Regex("[0-9a-f]{32}")
    private val tokenPattern = Regex("[A-Za-z0-9:_-]{24,512}")

    private fun configured(context: Context): Boolean = context.packageName == PRODUCTION_PACKAGE &&
        listOf(BuildConfig.FCM_APP_ID, BuildConfig.FCM_SENDER_ID, BuildConfig.FCM_API_KEY,
            BuildConfig.FCM_PROJECT_ID).all { it.isNotBlank() }

    private fun prefs(context: Context) =
        context.getSharedPreferences("feed_push_registration", Context.MODE_PRIVATE)

    private fun digest(value: String) =
        MessageDigest.getInstance("SHA-256").digest(value.toByteArray())
            .joinToString("") { "%02x".format(it.toInt() and 255) }

    private fun identity(context: Context): Pair<String, String>? {
        if (!configured(context)) return null
        val secrets = SecretStore(context)
        val endpoint = runCatching { mobileFeedOrigin(secrets.endpoint.ifBlank { FEED_ORIGIN }) }.getOrNull()
        val key = secrets.token
        if (endpoint != FEED_ORIGIN || !validMobileFeedKey(key)) return null
        return key to digest("feed-push-v1\n$endpoint\n$key")
    }

    fun scheduleRegistration(context: Context, rotated: Boolean = false) {
        if (identity(context) == null) return
        val network = Constraints.Builder().setRequiredNetworkType(NetworkType.CONNECTED).build()
        val manager = WorkManager.getInstance(context)
        manager.enqueueUniquePeriodicWork("feed-push-renew", ExistingPeriodicWorkPolicy.KEEP,
            PeriodicWorkRequestBuilder<FeedPushRegistrationWorker>(6, TimeUnit.HOURS)
                .setConstraints(network).build())
        manager.enqueueUniqueWork("feed-push-register", ExistingWorkPolicy.KEEP,
            OneTimeWorkRequestBuilder<FeedPushRegistrationWorker>().setConstraints(network)
                .setInputData(workDataOf("rotated" to rotated)).build())
    }

    internal fun matchesWake(data: Map<String, String>, expected: String?): Boolean =
        data.keys == setOf("kind", "binding") && data["kind"] == KIND &&
            expected != null && nonce.matches(expected) && data["binding"] == expected

    fun validWake(context: Context, data: Map<String, String>): Boolean {
        val (_, fingerprint) = identity(context) ?: return false
        val prefs = prefs(context)
        val expected = if (prefs.getString("identity", null) == fingerprint) prefs.getString("binding", null) else null
        return matchesWake(data, expected)
    }

    fun wake(context: Context, data: Map<String, String>) {
        if (!validWake(context, data) || !FeedNotifications.enabled(context)) return
        val request = OneTimeWorkRequestBuilder<FeedNotificationWorker>()
            .setInputData(workDataOf("pushBinding" to data.getValue("binding")))
            .setConstraints(Constraints.Builder().setRequiredNetworkType(NetworkType.CONNECTED).build())
            .setExpedited(OutOfQuotaPolicy.RUN_AS_NON_EXPEDITED_WORK_REQUEST)
            .build()
        WorkManager.getInstance(context)
            .enqueueUniqueWork("feed-push-wake", ExistingWorkPolicy.APPEND_OR_REPLACE, request)
    }

    @Synchronized private fun binding(context: Context, fingerprint: String): String? {
        val prefs = prefs(context)
        if (prefs.getString("identity", null) == fingerprint) {
            prefs.getString("binding", null)?.takeIf(nonce::matches)?.let { return it }
        }
        val nonce = UUID.randomUUID().toString().replace("-", "")
        return if (prefs.edit().clear().putString("binding", nonce)
                .putString("identity", fingerprint).commit()) nonce else null
    }

    @Synchronized internal fun initialize(context: Context) {
        if (FirebaseApp.getApps(context).any { it.name == FirebaseApp.DEFAULT_APP_NAME }) return
        FirebaseApp.initializeApp(context, FirebaseOptions.Builder()
            .setApplicationId(BuildConfig.FCM_APP_ID)
            .setGcmSenderId(BuildConfig.FCM_SENDER_ID)
            .setApiKey(BuildConfig.FCM_API_KEY)
            .setProjectId(BuildConfig.FCM_PROJECT_ID)
            .build())
    }

    suspend fun register(context: Context, rotated: Boolean, attempt: Int): androidx.work.ListenableWorker.Result =
        withContext(Dispatchers.IO) {
            val (key, fingerprint) = identity(context) ?: return@withContext androidx.work.ListenableWorker.Result.success()
            if (!FeedNotifications.enabled(context)) return@withContext androidx.work.ListenableWorker.Result.success()
            try {
                initialize(context)
                val token = Tasks.await(FirebaseMessaging.getInstance().token, 15, TimeUnit.SECONDS)
                require(tokenPattern.matches(token))
                val nonce = binding(context, fingerprint) ?: return@withContext androidx.work.ListenableWorker.Result.retry()
                val prefs = prefs(context)
                val now = System.currentTimeMillis()
                val registered = prefs.getLong("renewed", 0L)
                val digest = digest(token)
                if (!rotated && prefs.getString("tokenDigest", null) == digest &&
                    registered in (now - RENEW_MS)..now)
                    return@withContext androidx.work.ListenableWorker.Result.success()
                if (identity(context)?.second != fingerprint)
                    return@withContext androidx.work.ListenableWorker.Result.success()
                val payload = JSONObject().put("token", token).put("binding", nonce).toString().toByteArray()
                val connection = URL("$FEED_ORIGIN/api/v1/feed/push-registration")
                    .openConnection(Proxy.NO_PROXY) as HttpsURLConnection
                val status = try {
                    connection.instanceFollowRedirects = false
                    connection.useCaches = false
                    connection.connectTimeout = 5000
                    connection.readTimeout = 5000
                    connection.requestMethod = "POST"
                    connection.doOutput = true
                    connection.setRequestProperty("Authorization", "Bearer $key")
                    connection.setRequestProperty("Content-Type", "application/json")
                    connection.setFixedLengthStreamingMode(payload.size)
                    connection.outputStream.use { it.write(payload) }
                    connection.responseCode
                } finally { connection.disconnect() }
                if (status == 200 && identity(context)?.second == fingerprint) {
                    prefs.edit().putLong("renewed", now).putString("tokenDigest", digest).apply()
                }
                if (status == 200 || status in 400..499 || attempt >= 3)
                    androidx.work.ListenableWorker.Result.success()
                else androidx.work.ListenableWorker.Result.retry()
            } catch (e: CancellationException) {
                throw e
            } catch (_: Exception) {
                if (attempt >= 3) androidx.work.ListenableWorker.Result.success()
                else androidx.work.ListenableWorker.Result.retry()
            }
        }
}

class FeedPushRegistrationWorker(context: Context, params: WorkerParameters) :
    CoroutineWorker(context, params) {
    override suspend fun doWork(): Result =
        FeedPush.register(applicationContext, inputData.getBoolean("rotated", false), runAttemptCount)
}

class FeedPushService : FirebaseMessagingService() {
    override fun onNewToken(token: String) = FeedPush.scheduleRegistration(applicationContext, rotated = true)
    override fun onMessageReceived(message: RemoteMessage) {
        if (packageName == CANARY_PACKAGE) {
            FeedPushLab.observe(applicationContext, message.data)
        } else {
            FeedPush.wake(applicationContext, message.data)
        }
    }
}
