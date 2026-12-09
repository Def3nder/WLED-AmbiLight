package dev.ambilight.probe.core

/**
 * Read-only view of one captured frame, independent of the capture path
 * (RGBA ImageReader, YUV ImageReader or decoder output).
 * Colors are packed as 0xRRGGBB.
 */
interface PixelSource {
    val width: Int
    val height: Int
    fun rgb(x: Int, y: Int): Int
}

/** Rectangle in pixels, end-exclusive. */
data class IntRect(val x0: Int, val y0: Int, val x1: Int, val y1: Int) {
    val isEmpty: Boolean get() = x1 <= x0 || y1 <= y0
}

object Rgb {
    fun r(c: Int) = (c shr 16) and 0xff
    fun g(c: Int) = (c shr 8) and 0xff
    fun b(c: Int) = c and 0xff
    fun pack(r: Int, g: Int, b: Int) = (clamp(r) shl 16) or (clamp(g) shl 8) or clamp(b)
    fun clamp(v: Int) = if (v < 0) 0 else if (v > 255) 255 else v

    /** BT.709 luma, 0..255. */
    fun luma(c: Int) = (54 * r(c) + 183 * g(c) + 19 * b(c)) shr 8

    fun hex(c: Int) = String.format("#%06X", c and 0xffffff)
}

object Yuv {
    /** BT.709 limited range (16..235) to packed RGB, fixed point. */
    fun toRgb(y: Int, u: Int, v: Int): Int {
        val c = (y - 16) * 1192
        val d = u - 128
        val e = v - 128
        val r = (c + 1836 * e) shr 10
        val g = (c - 218 * d - 546 * e) shr 10
        val b = (c + 2163 * d) shr 10
        return Rgb.pack(r, g, b)
    }
}
