package dev.ambilight.probe.core

/** Averages the edge zones of a frame into one color per strip LED. */
class ZoneSampler(private val layout: LedLayout) {
    private var cachedW = -1
    private var cachedH = -1
    private var zones: List<IntRect> = emptyList()
    private val ledToZone = IntArray(layout.count) { layout.perimeterIndex(it) }

    fun sample(src: PixelSource, step: Int = 2): IntArray {
        if (layout.count == 0) return IntArray(0)
        if (src.width != cachedW || src.height != cachedH) {
            zones = layout.zones(src.width, src.height)
            cachedW = src.width
            cachedH = src.height
        }
        val perZone = IntArray(zones.size) { average(src, zones[it], step) }
        return IntArray(layout.count) { perZone[ledToZone[it]] }
    }

    companion object {
        fun average(src: PixelSource, r: IntRect, step: Int = 2): Int {
            if (r.isEmpty) return 0
            var rs = 0L
            var gs = 0L
            var bs = 0L
            var n = 0
            var y = r.y0
            while (y < r.y1) {
                var x = r.x0
                while (x < r.x1) {
                    val c = src.rgb(x, y)
                    rs += Rgb.r(c); gs += Rgb.g(c); bs += Rgb.b(c)
                    n++
                    x += step
                }
                y += step
            }
            if (n == 0) return 0
            return Rgb.pack((rs / n).toInt(), (gs / n).toInt(), (bs / n).toInt())
        }
    }
}

/** Exponential smoothing plus brightness, so the strip does not flicker during the test. */
class Smoother(private val alpha: Float = 0.5f) {
    private var state = FloatArray(0)

    fun apply(colors: IntArray, brightness: Float): IntArray {
        if (state.size != colors.size * 3) {
            state = FloatArray(colors.size * 3)
            for (i in colors.indices) {
                state[i * 3] = Rgb.r(colors[i]).toFloat()
                state[i * 3 + 1] = Rgb.g(colors[i]).toFloat()
                state[i * 3 + 2] = Rgb.b(colors[i]).toFloat()
            }
        }
        val out = IntArray(colors.size)
        for (i in colors.indices) {
            val c = colors[i]
            val r = state[i * 3] + alpha * (Rgb.r(c) - state[i * 3])
            val g = state[i * 3 + 1] + alpha * (Rgb.g(c) - state[i * 3 + 1])
            val b = state[i * 3 + 2] + alpha * (Rgb.b(c) - state[i * 3 + 2])
            state[i * 3] = r; state[i * 3 + 1] = g; state[i * 3 + 2] = b
            out[i] = Rgb.pack((r * brightness).toInt(), (g * brightness).toInt(), (b * brightness).toInt())
        }
        return out
    }
}
