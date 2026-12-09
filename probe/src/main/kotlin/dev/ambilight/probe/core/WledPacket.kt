package dev.ambilight.probe.core

/**
 * WLED UDP realtime packets (https://kno.wled.ge/interfaces/udp-realtime/).
 * DRGB (protocol 2) for up to 490 LEDs, DNRGB (protocol 4) with a start index beyond that.
 */
object WledPacket {
    const val PORT = 21324
    const val DRGB = 2
    const val DNRGB = 4
    const val DRGB_MAX = 490
    const val DNRGB_MAX = 489

    /** [timeoutSec]: seconds after the last packet until WLED returns to its normal effect (1..255, 255 = never). */
    fun build(colors: IntArray, timeoutSec: Int = 2): List<ByteArray> {
        val timeout = timeoutSec.coerceIn(1, 255).toByte()
        if (colors.size <= DRGB_MAX) {
            val p = ByteArray(2 + colors.size * 3)
            p[0] = DRGB.toByte()
            p[1] = timeout
            writeRgb(colors, 0, colors.size, p, 2)
            return listOf(p)
        }
        val packets = ArrayList<ByteArray>()
        var start = 0
        while (start < colors.size) {
            val n = minOf(DNRGB_MAX, colors.size - start)
            val p = ByteArray(4 + n * 3)
            p[0] = DNRGB.toByte()
            p[1] = timeout
            p[2] = (start shr 8).toByte()
            p[3] = (start and 0xff).toByte()
            writeRgb(colors, start, n, p, 4)
            packets += p
            start += n
        }
        return packets
    }

    private fun writeRgb(colors: IntArray, from: Int, n: Int, dst: ByteArray, at: Int) {
        var o = at
        for (i in from until from + n) {
            val c = colors[i]
            dst[o++] = Rgb.r(c).toByte()
            dst[o++] = Rgb.g(c).toByte()
            dst[o++] = Rgb.b(c).toByte()
        }
    }

    /** Test pattern: top red, right green, bottom blue, left yellow; the first three LEDs white. */
    fun sidesPattern(layout: LedLayout): IntArray = IntArray(layout.count) { led ->
        if (led < 3) 0xFFFFFF
        else when (layout.sideOf(layout.perimeterIndex(led))) {
            Side.TOP -> 0xFF0000
            Side.RIGHT -> 0x00FF00
            Side.BOTTOM -> 0x0000FF
            Side.LEFT -> 0xFFC800
        }
    }
}
