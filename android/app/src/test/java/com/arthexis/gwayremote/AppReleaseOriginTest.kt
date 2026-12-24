package com.arthexis.gwayremote

import org.json.JSONArray
import org.json.JSONObject
import org.junit.Assert.*
import org.junit.Test

class AppReleaseOriginTest {
    private val legacy = AppReleaseOrigin.LEGACY
    private val extracted = AppReleaseOrigin.EXTRACTED

    private fun release(origin: AppReleaseOrigin, version: Long, digest: String = "a".repeat(64)): JSONObject {
        val tag = "android-v0.2.$version"
        return JSONObject().put("tag_name", tag).put("draft", false).put("prerelease", false)
            .put("body", "Android-Version-Code: $version\nSource-Repository: ${origin.repository}\nSource-Commit: ${"b".repeat(40)}")
            .put("assets", JSONArray().put(JSONObject().put("name", "gway-remote.apk")
                .put("digest", "sha256:$digest").put("size", 12345).put("state", "uploaded")
                .put("browser_download_url", origin.assetUrl(tag))))
    }

    @Test fun legacyBridgeAndNewOriginShareMonotonicSelection() {
        val old = legacy.parse(release(legacy, 820).put("body", "Android-Version-Code: 820"))
        val next = extracted.parse(release(extracted, 821))
        assertEquals(old, AppReleaseOrigin.choose(old, null, 819))
        assertEquals(next, AppReleaseOrigin.choose(old, next, 820))
        assertNull(AppReleaseOrigin.choose(old, next, 821))
        assertEquals(old, AppReleaseOrigin.choose(old, extracted.parse(release(extracted, 819)), 818))
    }

    @Test fun sameVersionDifferentBytesAreNotAnUpgrade() {
        val old = legacy.parse(release(legacy, 820))
        val same = extracted.parse(release(extracted, 820))
        assertEquals(old, AppReleaseOrigin.choose(old, same, 819))
        assertThrows(IllegalArgumentException::class.java) {
            AppReleaseOrigin.choose(old, extracted.parse(release(extracted, 820, "c".repeat(64))), 819)
        }
    }

    @Test fun rejectsUntrustedOriginAndMetadata() {
        for (bad in listOf(
            release(legacy, 820), release(extracted, 820).put("draft", true),
            release(extracted, 820).put("tag_name", "android-v0.2.821"),
            release(extracted, 820).put("body", "Android-Version-Code: 820"),
            release(extracted, 820).put("body", "Android-Version-Code: 820\nAndroid-Version-Code: 821")
        )) assertThrows(IllegalArgumentException::class.java) { extracted.parse(bad) }
        val bad = release(extracted, 820)
        bad.getJSONArray("assets").getJSONObject(0).put("browser_download_url",
            "https://github.com/another/repo/releases/download/android-v0.2.820/gway-remote.apk")
        assertThrows(IllegalArgumentException::class.java) { extracted.parse(bad) }
    }

    @Test fun redirectsAndDownloadIdentityAreBounded() {
        val update = extracted.parse(release(extracted, 820))
        AppReleaseOrigin.requireAsset(update)
        assertThrows(IllegalArgumentException::class.java) {
            AppReleaseOrigin.requireAsset(update.copy(url = "https://example.test/app.apk"))
        }
        val allowed = setOf("github.com", "release-assets.githubusercontent.com")
        AppReleaseOrigin.requireHttpsTarget("https://release-assets.githubusercontent.com/asset?key=value", allowed)
        for (url in listOf("http://github.com/a", "https://github.com.evil.test/a",
            "https://user@github.com/a", "https://github.com:123/a"))
            assertThrows(IllegalArgumentException::class.java) { AppReleaseOrigin.requireHttpsTarget(url, allowed) }
    }
}
