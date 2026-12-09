package dev.ambilight.probe

import android.os.SystemClock
import dev.ambilight.probe.core.WledPacket
import java.net.DatagramPacket
import java.net.DatagramSocket
import java.net.InetAddress

/** Sends realtime colors to WLED. Not thread-safe: use from one thread. */
class WledSender {
    private var socket: DatagramSocket? = null
    private var host = ""
    private var address: InetAddress? = null
    private var retryAt = 0L

    @Volatile
    var lastError: String? = null
        private set

    fun send(host: String, colors: IntArray, timeoutSec: Int = 2) {
        val h = host.trim()
        if (h.isEmpty() || colors.isEmpty()) return
        val now = SystemClock.elapsedRealtime()
        if (now < retryAt) return
        try {
            if (h != this.host || address == null) {
                address = InetAddress.getByName(h)
                this.host = h
            }
            val s = socket ?: DatagramSocket().also { socket = it }
            for (p in WledPacket.build(colors, timeoutSec)) {
                s.send(DatagramPacket(p, p.size, address, WledPacket.PORT))
            }
            lastError = null
        } catch (e: Exception) {
            lastError = e.message ?: e.javaClass.simpleName
            address = null
            retryAt = now + 2000
        }
    }

    fun close() {
        socket?.close()
        socket = null
    }
}
