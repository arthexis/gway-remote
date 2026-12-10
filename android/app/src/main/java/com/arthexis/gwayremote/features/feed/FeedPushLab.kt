package com.arthexis.gwayremote.features.feed

import android.content.Context
import com.arthexis.gwayremote.BuildConfig
import com.google.android.gms.tasks.Tasks
import com.google.firebase.messaging.FirebaseMessaging
import kotlinx.coroutines.CompletableDeferred
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.withContext
import kotlinx.coroutines.withTimeout
import org.json.JSONObject
import java.util.concurrent.TimeUnit
import java.util.concurrent.atomic.AtomicReference

/** One-shot instrumentation session, separate from production and never persisted. */
internal object FeedPushLab {
    private data class Ticket(val binding: String, val signal: CompletableDeferred<Unit>)
    private val active = AtomicReference<Ticket?>(null)

    fun observe(context: Context, data: Map<String, String>) {
        if (!BuildConfig.DEBUG || context.packageName != CANARY_PACKAGE) return
        val ticket = active.get() ?: return
        if (FeedPush.matchesWake(data, ticket.binding)) ticket.signal.complete(Unit)
    }

    suspend fun awaitLabMessage(context: Context, reader: String, binding: String): FeedItem =
        withContext(Dispatchers.IO) {
            check(BuildConfig.DEBUG && context.packageName == CANARY_PACKAGE)
            require(validFeedToken(reader) && Regex("[0-9a-f]{32}").matches(binding))
            require(listOf(BuildConfig.FCM_APP_ID, BuildConfig.FCM_SENDER_ID, BuildConfig.FCM_API_KEY,
                BuildConfig.FCM_PROJECT_ID).all { it.isNotBlank() })
            val ticket = Ticket(binding, CompletableDeferred())
            check(active.compareAndSet(null, ticket))
            try {
                FeedPush.initialize(context)
                val token = Tasks.await(FirebaseMessaging.getInstance().token, 15, TimeUnit.SECONDS)
                require(Regex("[A-Za-z0-9:_-]{24,512}").matches(token))
                val payload = JSONObject().put("token", token).put("binding", binding).toString().toByteArray()
                val conn = FeedTransport(context).canaryRegistration()
                try {
                    conn.connectTimeout = 5000
                    conn.readTimeout = 5000
                    conn.requestMethod = "POST"
                    conn.doOutput = true
                    conn.setRequestProperty("Authorization", "Bearer $reader")
                    conn.setRequestProperty("Content-Type", "application/json")
                    conn.setFixedLengthStreamingMode(payload.size)
                    conn.outputStream.use { it.write(payload) }
                    check(conn.responseCode == 200) { "Lab push registration rejected" }
                } finally {
                    conn.disconnect()
                }
                withTimeout(90000) { ticket.signal.await() }
                val page = FeedRepository(context).page(reader)
                page.items.single { it.isNotification(System.currentTimeMillis()) && it.title == "MUD watch" }
            } finally {
                active.compareAndSet(ticket, null)
                ticket.signal.cancel()
            }
        }
}
