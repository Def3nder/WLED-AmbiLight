package dev.ambilight.probe.core

enum class StartCorner { TOP_LEFT, TOP_RIGHT, BOTTOM_RIGHT, BOTTOM_LEFT }

enum class Side { TOP, RIGHT, BOTTOM, LEFT }

/**
 * Physical LED strip around the TV.
 *
 * Internally the perimeter is walked clockwise from the top-left corner:
 * top (left→right), right (top→bottom), bottom (right→left), left (bottom→top).
 * [start], [clockwise] and [offset] describe where LED 1 of the strip sits on that walk.
 */
data class LedLayout(
    val top: Int,
    val right: Int,
    val bottom: Int,
    val left: Int,
    val start: StartCorner = StartCorner.BOTTOM_LEFT,
    val clockwise: Boolean = true,
    /** Extra LEDs between the start corner and LED 1 (e.g. strip starts at the bottom centre). */
    val offset: Int = 0,
    /** Depth of the sampled edge band in percent of the frame height. */
    val depthPercent: Int = 10,
) {
    val count: Int get() = top + right + bottom + left

    /** Perimeter index (clockwise from top-left) of strip LED [led]. */
    fun perimeterIndex(led: Int): Int {
        val n = count
        require(n > 0) { "layout has no LEDs" }
        val s = when (start) {
            StartCorner.TOP_LEFT -> 0
            StartCorner.TOP_RIGHT -> top
            StartCorner.BOTTOM_RIGHT -> top + right
            StartCorner.BOTTOM_LEFT -> top + right + bottom
        }
        val p = if (clockwise) s + offset + led else s - 1 - offset - led
        return Math.floorMod(p, n)
    }

    fun sideOf(perimeterIndex: Int): Side = when {
        perimeterIndex < top -> Side.TOP
        perimeterIndex < top + right -> Side.RIGHT
        perimeterIndex < top + right + bottom -> Side.BOTTOM
        else -> Side.LEFT
    }

    /** Sampling rectangles in perimeter order for a frame of [width]×[height]. */
    fun zones(width: Int, height: Int): List<IntRect> {
        val d = maxOf(1, height * depthPercent / 100)
        val out = ArrayList<IntRect>(count)
        for (i in 0 until top) {
            out += IntRect(i * width / top, 0, (i + 1) * width / top, d)
        }
        for (i in 0 until right) {
            out += IntRect(width - d, i * height / right, width, (i + 1) * height / right)
        }
        for (i in 0 until bottom) {
            out += IntRect(width - (i + 1) * width / bottom, height - d, width - i * width / bottom, height)
        }
        for (i in 0 until left) {
            out += IntRect(0, height - (i + 1) * height / left, d, height - i * height / left)
        }
        return out
    }
}
