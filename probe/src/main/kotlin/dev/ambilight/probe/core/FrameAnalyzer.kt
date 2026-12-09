package dev.ambilight.probe.core

import kotlin.math.sqrt

/** Whole-frame statistics used to decide whether a capture path sees real picture content. */
data class FrameStats(
    val meanLuma: Double,
    val stdLuma: Double,
    /** Share of sampled pixels brighter than [BLACK_LUMA], 0..1. */
    val nonBlackFraction: Double,
) {
    val hasContent: Boolean get() = nonBlackFraction >= CONTENT_MIN_FRACTION

    companion object {
        const val BLACK_LUMA = 24
        const val CONTENT_MIN_FRACTION = 0.03
    }
}

object FrameAnalyzer {
    fun analyze(src: PixelSource, step: Int = 4): FrameStats {
        var n = 0
        var sum = 0L
        var sumSq = 0L
        var nonBlack = 0
        var y = step / 2
        while (y < src.height) {
            var x = step / 2
            while (x < src.width) {
                val l = Rgb.luma(src.rgb(x, y))
                sum += l
                sumSq += l.toLong() * l
                if (l > FrameStats.BLACK_LUMA) nonBlack++
                n++
                x += step
            }
            y += step
        }
        if (n == 0) return FrameStats(0.0, 0.0, 0.0)
        val mean = sum.toDouble() / n
        val variance = (sumSq.toDouble() / n - mean * mean).coerceAtLeast(0.0)
        return FrameStats(mean, sqrt(variance), nonBlack.toDouble() / n)
    }
}
