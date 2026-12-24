package com.arthexis.gwayremote

import android.content.Context
import android.content.Intent
import android.content.pm.PackageManager
import android.net.Uri
import android.os.Build
import android.provider.Settings
import androidx.core.content.FileProvider
import org.json.JSONObject
import java.io.File
import java.net.HttpURLConnection
import java.net.URL
import java.security.MessageDigest

data class AvailableUpdate(val version: String, val versionCode: Long, val url: String, val sha256: String, val size: Long)

object AppUpdater {
    private const val MAX_APK_SIZE = 100L * 1024 * 1024

    private fun connection(url: String, hosts: Set<String>): HttpURLConnection {
        var next = url
        repeat(6) {
            AppReleaseOrigin.requireHttpsTarget(next, hosts)
            val conn = (URL(next).openConnection() as HttpURLConnection).apply {
                connectTimeout = 10000
                readTimeout = 30000
                setRequestProperty("User-Agent", "GWayRemote-Android")
                instanceFollowRedirects = false
            }
            try {
                if (conn.responseCode !in setOf(301, 302, 303, 307, 308)) return conn
                val location = conn.getHeaderField("Location") ?: error("Missing redirect target")
                next = URL(URL(next), location).toString()
            } catch (failure: Exception) {
                conn.disconnect()
                throw failure
            }
            conn.disconnect()
        }
        error("Too many redirects")
    }

    private fun latest(origin: AppReleaseOrigin): AvailableUpdate? {
        val conn = connection(origin.endpoint, setOf("api.github.com"))
        try {
            // No extracted release exists before the coordinated cutover.
            if (conn.responseCode == 404 && origin == AppReleaseOrigin.EXTRACTED) return null
            require(conn.responseCode == 200) { "Release check HTTP ${conn.responseCode}" }
            return origin.parse(JSONObject(conn.inputStream.bufferedReader().use { it.readText() }))
        } finally { conn.disconnect() }
    }

    fun check(installedCode: Long, packageName: String): AvailableUpdate? {
        AppUpdateChannel.requireStableUpdates(packageName)
        return AppReleaseOrigin.choose(latest(AppReleaseOrigin.LEGACY),
            latest(AppReleaseOrigin.EXTRACTED), installedCode)
    }

    fun download(context: Context, update: AvailableUpdate): File {
        AppUpdateChannel.requireStableUpdates(context.packageName)
        val output = File(context.cacheDir, "gway-remote-update.apk")
        val partial = File(context.cacheDir, "gway-remote-update.part")
        partial.delete()
        AppReleaseOrigin.requireAsset(update)
        val conn = connection(update.url, setOf("github.com", "release-assets.githubusercontent.com",
            "objects.githubusercontent.com"))
        try {
            require(conn.responseCode == 200) { "APK download HTTP ${conn.responseCode}" }
            val digest = MessageDigest.getInstance("SHA-256")
            var count = 0L
            conn.inputStream.use { input ->
                partial.outputStream().use { out ->
                    val buffer = ByteArray(32768)
                    while (true) {
                        val n = input.read(buffer)
                        if (n < 0) break
                        count += n
                        require(count <= update.size && count <= MAX_APK_SIZE) { "APK size exceeded" }
                        digest.update(buffer, 0, n)
                        out.write(buffer, 0, n)
                    }
                }
            }
            require(count == update.size) { "Incomplete APK download" }
            val actual = digest.digest().joinToString("") { "%02x".format(it) }
            require(actual.equals(update.sha256, ignoreCase = true)) { "APK checksum mismatch" }
            output.delete()
            require(partial.renameTo(output)) { "Unable to prepare APK" }
            return output
        } finally {
            conn.disconnect()
            partial.delete()
        }
    }

    fun canInstall(context: Context): Boolean =
        AppUpdateChannel.supportsStableUpdates(context.packageName) &&
            (Build.VERSION.SDK_INT < 26 || context.packageManager.canRequestPackageInstalls())

    fun installPermissionIntent(context: Context): Intent {
        AppUpdateChannel.requireStableUpdates(context.packageName)
        return Intent(Settings.ACTION_MANAGE_UNKNOWN_APP_SOURCES,
            Uri.parse("package:${context.packageName}"))
    }

    // Android 9 and 10 only collect archive certificates when GET_SIGNATURES
    // is set. Still require the current SigningInfo signers on API 28+.
    @Suppress("DEPRECATION")
    internal fun archiveFlags(sdk: Int): Int =
        if (sdk >= 28) PackageManager.GET_SIGNING_CERTIFICATES or PackageManager.GET_SIGNATURES
        else PackageManager.GET_SIGNATURES

    fun verifyDownloadedApk(context: Context, apk: File, update: AvailableUpdate) {
        AppUpdateChannel.requireStableUpdates(context.packageName)
        require(apk.isFile && apk.canRead()) { "Downloaded APK is missing; download it again" }
        AppReleaseOrigin.requireAsset(update)
        require(apk.length() == update.size) { "Downloaded APK size changed; download it again" }
        val digest = MessageDigest.getInstance("SHA-256")
        apk.inputStream().use { input ->
            val buffer = ByteArray(32768)
            while (true) {
                val n = input.read(buffer)
                if (n < 0) break
                digest.update(buffer, 0, n)
            }
        }
        val actual = digest.digest().joinToString("") { "%02x".format(it) }
        require(actual.equals(update.sha256, ignoreCase = true)) {
            "Downloaded APK checksum changed; download it again"
        }
        @Suppress("DEPRECATION")
        val manager = context.packageManager
        @Suppress("DEPRECATION")
        val flags = if (Build.VERSION.SDK_INT >= 28) PackageManager.GET_SIGNING_CERTIFICATES
                    else PackageManager.GET_SIGNATURES
        @Suppress("DEPRECATION")
        val archive = manager.getPackageArchiveInfo(apk.absolutePath, archiveFlags(Build.VERSION.SDK_INT))
        require(archive != null && archive.packageName == context.packageName) {
            "Downloaded APK is not a GWay Remote installation package"
        }
        @Suppress("DEPRECATION")
        val installed = manager.getPackageInfo(context.packageName, flags)
        @Suppress("DEPRECATION")
        val incomingCode = if (Build.VERSION.SDK_INT >= 28) archive.longVersionCode else archive.versionCode.toLong()
        @Suppress("DEPRECATION")
        val installedCode = if (Build.VERSION.SDK_INT >= 28) installed.longVersionCode else installed.versionCode.toLong()
        require(incomingCode == update.versionCode && incomingCode > installedCode) {
            "APK version does not match the selected upgrade"
        }
        val sameSigner = if (Build.VERSION.SDK_INT >= 28) {
            val incoming = archive.signingInfo?.apkContentsSigners
            val current = installed.signingInfo?.apkContentsSigners
            require(!incoming.isNullOrEmpty()) {
                "Android could not read the downloaded APK signing certificate"
            }
            require(!current.isNullOrEmpty()) {
                "Android could not read the installed app signing certificate"
            }
            incoming.toSet() == current.toSet()
        } else {
            @Suppress("DEPRECATION")
            val incoming = archive.signatures?.map { it.toCharsString() }?.toSet()
            @Suppress("DEPRECATION")
            val current = installed.signatures?.map { it.toCharsString() }?.toSet()
            !incoming.isNullOrEmpty() && incoming == current
        }
        require(sameSigner) {
            "APK signing certificate does not match the installed app"
        }
    }

    fun install(context: Context, apk: File) {
        AppUpdateChannel.requireStableUpdates(context.packageName)
        check(canInstall(context)) { "Allow installation from GWay Remote in Android settings" }
        require(apk.isFile && apk.canRead()) { "Downloaded APK is missing; download it again" }
        val uri = FileProvider.getUriForFile(context, "${context.packageName}.updates", apk)
        val intent = Intent(Intent.ACTION_INSTALL_PACKAGE).apply {
            data = uri
            addFlags(Intent.FLAG_GRANT_READ_URI_PERMISSION or Intent.FLAG_ACTIVITY_NEW_TASK)
            clipData = android.content.ClipData.newUri(context.contentResolver, "GWay Remote update", uri)
        }
        context.startActivity(intent)
    }
}
