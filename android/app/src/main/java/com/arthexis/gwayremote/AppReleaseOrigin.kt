package com.arthexis.gwayremote

import org.json.JSONObject
import java.net.URI

/** Only these repositories can deliver production APKs. */
internal enum class AppReleaseOrigin(val repository: String) {
    LEGACY("arthexis/gway-remote"),
    EXTRACTED("arthexis/gway-android");

    val endpoint: String get() = "https://api.github.com/repos/$repository/releases/latest"

    fun assetUrl(tag: String): String =
        "https://github.com/$repository/releases/download/$tag/gway-remote.apk"

    companion object {
        fun requireAsset(update: AvailableUpdate) {
            require(update.versionCode in 1..2100000000L && update.version == "0.2.${update.versionCode}")
            require(update.size in 1..(100L * 1024 * 1024))
            require(update.sha256.matches(Regex("[0-9a-fA-F]{64}")))
            require(entries.any { update.url == it.assetUrl("android-v${update.version}") }) {
                "Unexpected release URL"
            }
        }

        fun choose(legacy: AvailableUpdate?, extracted: AvailableUpdate?, installed: Long): AvailableUpdate? {
            if (legacy != null && extracted != null && legacy.versionCode == extracted.versionCode) {
                require(legacy.sha256.equals(extracted.sha256, ignoreCase = true) &&
                    legacy.size == extracted.size && legacy.version == extracted.version) {
                    "Conflicting release identities"
                }
            }
            return listOfNotNull(legacy, extracted).maxByOrNull { it.versionCode }
                ?.takeIf { it.versionCode > installed }
        }

        fun requireHttpsTarget(url: String, hosts: Set<String>) {
            val uri = URI(url)
            require(uri.scheme == "https" && uri.host in hosts && uri.rawUserInfo == null &&
                (uri.port == -1 || uri.port == 443) && uri.rawFragment == null) { "Unexpected HTTPS destination" }
        }
    }

    fun parse(release: JSONObject): AvailableUpdate {
        require(!release.optBoolean("draft", true) && !release.optBoolean("prerelease", true)) {
            "No stable release"
        }
        val body = release.optString("body")
        fun field(name: String): String {
            val values = Regex("(?m)^" + Regex.escape(name) + ": ([^\\r\\n]+)$")
                .findAll(body).map { it.groupValues[1] }.toList()
            require(values.size == 1) { "Missing or ambiguous $name metadata" }
            return values.single()
        }
        val code = field("Android-Version-Code").toLongOrNull()
        require(code != null && code in 1..2100000000L) { "Invalid version code" }
        val version = "0.2.$code"
        val tag = release.getString("tag_name")
        require(tag == "android-v$version") { "Release tag/version mismatch" }
        if (this == EXTRACTED) {
            require(field("Source-Repository") == repository &&
                field("Source-Commit").matches(Regex("[0-9a-f]{40}"))) {
                "Unverified extracted release provenance"
            }
        }
        val assets = release.getJSONArray("assets")
        val matches = (0 until assets.length()).map { assets.getJSONObject(it) }
            .filter { it.optString("name") == "gway-remote.apk" }
        require(matches.size == 1) { "Missing or ambiguous release APK" }
        val asset = matches.single()
        require(asset.optString("state") == "uploaded") { "APK not uploaded" }
        val digest = asset.getString("digest")
        require(digest.matches(Regex("sha256:[0-9a-fA-F]{64}")))
        val update = AvailableUpdate(version, code, asset.getString("browser_download_url"),
            digest.substringAfter(":"), asset.getLong("size"))
        require(update.url == assetUrl(tag)) { "Unexpected release origin" }
        requireAsset(update)
        return update
    }
}
