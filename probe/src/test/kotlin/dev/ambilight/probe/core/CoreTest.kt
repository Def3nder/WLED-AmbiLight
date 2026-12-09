package dev.ambilight.probe.core

import org.junit.Assert.assertArrayEquals
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test

private class FakeFrame(override val width: Int, override val height: Int, val color: (Int, Int) -> Int) : PixelSource {
    override fun rgb(x: Int, y: Int) = color(x, y)
}

class LedLayoutTest {
    private val layout = LedLayout(top = 3, right = 2, bottom = 3, left = 2)

    @Test
    fun clockwiseFromBottomLeftStartsUpTheLeftSide() {
        // perimeter: top 0..2, right 3..4, bottom 5..7 (right→left), left 8..9 (bottom→top)
        assertEquals(8, layout.perimeterIndex(0))
        assertEquals(9, layout.perimeterIndex(1))
        assertEquals(0, layout.perimeterIndex(2))
        assertEquals(Side.LEFT, layout.sideOf(layout.perimeterIndex(0)))
        assertEquals(Side.TOP, layout.sideOf(layout.perimeterIndex(2)))
    }

    @Test
    fun counterClockwiseFromBottomLeftRunsAlongTheBottom() {
        val ccw = layout.copy(clockwise = false)
        assertEquals(7, ccw.perimeterIndex(0)) // leftmost bottom zone
        assertEquals(6, ccw.perimeterIndex(1))
        assertEquals(Side.BOTTOM, ccw.sideOf(ccw.perimeterIndex(0)))
        assertEquals(Side.RIGHT, ccw.sideOf(ccw.perimeterIndex(3)))
    }

    @Test
    fun offsetShiftsTheStart() {
        val shifted = layout.copy(start = StartCorner.TOP_LEFT, offset = 1)
        assertEquals(1, shifted.perimeterIndex(0))
        assertEquals(0, shifted.perimeterIndex(9))
    }

    @Test
    fun zonesStayInsideTheFrame() {
        val zones = LedLayout(30, 17, 30, 17).zones(512, 288)
        assertEquals(94, zones.size)
        for (z in zones) {
            assertFalse(z.isEmpty)
            assertTrue(z.x0 >= 0 && z.y0 >= 0 && z.x1 <= 512 && z.y1 <= 288)
        }
    }
}

class ZoneSamplerTest {
    @Test
    fun topIsRedAndBottomIsBlue() {
        val frame = FakeFrame(512, 288) { _, y -> if (y < 144) 0xFF0000 else 0x0000FF }
        val layout = LedLayout(top = 4, right = 0, bottom = 4, left = 0, start = StartCorner.TOP_LEFT)
        val colors = ZoneSampler(layout).sample(frame)
        assertEquals(8, colors.size)
        for (i in 0 until 4) assertEquals(0xFF0000, colors[i])
        for (i in 4 until 8) assertEquals(0x0000FF, colors[i])
    }

    @Test
    fun smootherMovesHalfWay() {
        val s = Smoother(0.5f)
        s.apply(intArrayOf(0x000000), 1f)
        val out = s.apply(intArrayOf(0xC8C8C8), 1f)
        assertEquals(0x646464, out[0])
    }
}

class FrameAnalyzerTest {
    @Test
    fun blackFrameHasNoContent() {
        val s = FrameAnalyzer.analyze(FakeFrame(512, 288) { _, _ -> 0x050505 })
        assertFalse(s.hasContent)
        assertEquals(0.0, s.nonBlackFraction, 1e-9)
    }

    @Test
    fun halfWhiteFrameHasContent() {
        val s = FrameAnalyzer.analyze(FakeFrame(512, 288) { x, _ -> if (x < 256) 0xFFFFFF else 0 })
        assertTrue(s.hasContent)
        assertEquals(0.5, s.nonBlackFraction, 0.01)
        assertTrue(s.stdLuma > 100)
    }

    @Test
    fun yuvLimitedRangeMapsToRgb() {
        assertEquals(0x000000, Yuv.toRgb(16, 128, 128))
        assertTrue(Rgb.r(Yuv.toRgb(235, 128, 128)) >= 250)
        val red = Yuv.toRgb(63, 102, 240) // BT.709 red
        assertTrue(Rgb.r(red) > 200 && Rgb.g(red) < 40 && Rgb.b(red) < 40)
    }
}

class WledPacketTest {
    @Test
    fun drgbForSmallStrips() {
        val p = WledPacket.build(intArrayOf(0x010203, 0xFF8000), timeoutSec = 2)
        assertEquals(1, p.size)
        assertArrayEquals(byteArrayOf(2, 2, 1, 2, 3, 0xFF.toByte(), 0x80.toByte(), 0), p[0])
    }

    @Test
    fun dnrgbSplitsLongStrips() {
        val p = WledPacket.build(IntArray(600) { 0x112233 })
        assertEquals(2, p.size)
        assertEquals(WledPacket.DNRGB.toByte(), p[0][0])
        assertEquals(4 + 489 * 3, p[0].size)
        // second packet starts at LED 489
        assertEquals(489, ((p[1][2].toInt() and 0xff) shl 8) or (p[1][3].toInt() and 0xff))
        assertEquals(4 + 111 * 3, p[1].size)
    }

    @Test
    fun sidesPatternMarksStartAndSides() {
        val layout = LedLayout(top = 5, right = 4, bottom = 5, left = 4, start = StartCorner.BOTTOM_LEFT)
        val p = WledPacket.sidesPattern(layout)
        assertEquals(0xFFFFFF, p[0])
        assertEquals(0xFFC800, p[3]) // still on the left side
        assertEquals(0xFF0000, p[4]) // first top LED
    }
}
