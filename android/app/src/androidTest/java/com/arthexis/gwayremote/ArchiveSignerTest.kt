package com.arthexis.gwayremote

import android.content.pm.PackageManager
import android.os.Build
import androidx.test.filters.SdkSuppress
import androidx.test.platform.app.InstrumentationRegistry
import org.junit.Assert.assertEquals
import org.junit.Assert.assertTrue
import org.junit.Test

class ArchiveSignerTest {
    @Test
    @SdkSuppress(minSdkVersion = 28)
    @Suppress("DEPRECATION")
    fun archiveExposesSameCurrentSignersAsInstalledPackage() {
        val context = InstrumentationRegistry.getInstrumentation().targetContext
        val pm = context.packageManager
        val apk = context.applicationInfo.sourceDir
        val archive = requireNotNull(pm.getPackageArchiveInfo(apk, AppUpdater.archiveFlags(Build.VERSION.SDK_INT)))
        val installed = pm.getPackageInfo(context.packageName, PackageManager.GET_SIGNING_CERTIFICATES)
        val signers = requireNotNull(archive.signingInfo).apkContentsSigners.toSet()
        assertTrue(signers.isNotEmpty())
        assertEquals(requireNotNull(installed.signingInfo).apkContentsSigners.toSet(), signers)
    }
}
