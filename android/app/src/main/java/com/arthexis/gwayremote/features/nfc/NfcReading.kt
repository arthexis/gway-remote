package com.arthexis.gwayremote.features.nfc

internal data class NfcReading(val uid: String, val size: Int) {
    // Only the four-byte site format is a candidate. Never strip a byte from Tag.id.
    val idTag: String? get() = uid.takeIf { size == 4 }
}

internal fun readNfcA(id: ByteArray): NfcReading {
    val hex = id.joinToString("") { (it.toInt() and 0xff).toString(16).padStart(2, '0') }
    return NfcReading(hex.uppercase(), id.size)
}
