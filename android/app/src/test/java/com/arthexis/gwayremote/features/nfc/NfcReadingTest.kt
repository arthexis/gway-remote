package com.arthexis.gwayremote.features.nfc

import org.junit.Assert.assertEquals
import org.junit.Assert.assertNull
import org.junit.Test

class NfcReadingTest {
    @Test fun preservesOrderLeadingZerosAndHighBits() {
        val scan = readNfcA(byteArrayOf(0, 10, -128, -1))
        assertEquals("000A80FF", scan.uid)
        assertEquals(scan.uid, scan.idTag)
    }

    @Test fun neverTruncatesOrInfersChecksumFromAndroidIds() {
        for (size in listOf(0, 3, 5, 7, 10)) {
            val scan = readNfcA(ByteArray(size))
            assertEquals("00".repeat(size), scan.uid)
            assertNull(scan.idTag)
        }
    }
}
