package com.arthexis.gwayremote

import java.io.ByteArrayOutputStream
import java.net.HttpURLConnection
import java.net.SocketException
import java.net.URL
import java.util.concurrent.CountDownLatch
import java.util.concurrent.TimeUnit
import java.util.concurrent.atomic.AtomicInteger
import kotlinx.coroutines.CompletableDeferred
import kotlinx.coroutines.cancelAndJoin
import kotlinx.coroutines.launch
import kotlinx.coroutines.runBlocking
import kotlinx.coroutines.withTimeout
import org.json.JSONObject
import org.junit.Assert.*
import org.junit.Test

class OdooReadCancellationTest {
    private class PendingRead : HttpURLConnection(URL("https://fixture.example/api/v1/execute")) {
        val readStarted = CompletableDeferred<Unit>()
        val disconnected = CompletableDeferred<Unit>()
        val closeCount = AtomicInteger()
        private val closed = CountDownLatch(1)

        override fun connect() = Unit
        override fun usingProxy() = false
        override fun getOutputStream() = ByteArrayOutputStream()
        override fun getResponseCode(): Int {
            readStarted.complete(Unit)
            if (!closed.await(5, TimeUnit.SECONDS)) throw AssertionError("read was not interrupted")
            throw SocketException("closed")
        }

        override fun disconnect() {
            closeCount.incrementAndGet()
            closed.countDown()
            disconnected.complete(Unit)
        }
    }

    @Test fun cancellingTheScreenReadDisconnectsItsOutstandingRequest() = runBlocking {
        withTimeout(4000) {
            val connection = PendingRead()
            val client = ApiClient("https://fixture.example", "fixture") { connection }
            val request = launch {
                client.requestOdooPage("odoo-quotations", JSONObject())
                fail("cancelled request returned data")
            }
            connection.readStarted.await()
            request.cancelAndJoin()
            connection.disconnected.await()
            assertEquals(1, connection.closeCount.get())
        }
    }

    @Test fun cancellableEntryPointRefusesMutationCommands() = runBlocking {
        val client = ApiClient("https://fixture.example", "fixture") {
            throw AssertionError("unexpected connection")
        }
        try {
            client.requestOdooPage("node-deploy", JSONObject())
            fail("expected scoped validation")
        } catch (_: IllegalArgumentException) {
            // The client rejected it before any transport was opened.
        }
    }
}
