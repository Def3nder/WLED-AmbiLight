package dev.ambilight.probe

import android.graphics.ImageFormat
import android.graphics.PixelFormat
import android.media.Image
import android.media.MediaCodecInfo
import android.media.MediaFormat
import dev.ambilight.probe.core.PixelSource
import dev.ambilight.probe.core.Yuv
import java.nio.ByteBuffer

/** Wraps captured images without copying. A source is only valid until its Image/buffer is released. */
object PixelSources {
    fun of(image: Image): PixelSource = when (image.format) {
        PixelFormat.RGBA_8888, PixelFormat.RGBX_8888 -> RgbaImageSource(image)
        ImageFormat.YUV_420_888 -> YuvImageSource(image)
        else ->
            if (image.planes.size >= 3) YuvImageSource(image)
            else throw IllegalStateException("Bildformat 0x${image.format.toString(16)} wird nicht unterstützt")
    }

    /** Fallback for decoders that do not hand out an Image: planar (I420) or semi-planar (NV12) buffers. */
    fun of(buffer: ByteBuffer, offset: Int, format: MediaFormat): PixelSource {
        val w = format.getInteger(MediaFormat.KEY_WIDTH)
        val h = format.getInteger(MediaFormat.KEY_HEIGHT)
        val stride = if (format.containsKey(MediaFormat.KEY_STRIDE)) format.getInteger(MediaFormat.KEY_STRIDE) else w
        val slice = if (format.containsKey(MediaFormat.KEY_SLICE_HEIGHT)) format.getInteger(MediaFormat.KEY_SLICE_HEIGHT) else h
        val semiPlanar = when (val cf = format.getInteger(MediaFormat.KEY_COLOR_FORMAT)) {
            MediaCodecInfo.CodecCapabilities.COLOR_FormatYUV420SemiPlanar -> true
            MediaCodecInfo.CodecCapabilities.COLOR_FormatYUV420Planar -> false
            else -> throw IllegalStateException("Decoder-Farbformat 0x${cf.toString(16)} wird nicht unterstützt")
        }
        return YuvBufferSource(buffer, offset, w, h, maxOf(stride, w), maxOf(slice, h), semiPlanar)
    }
}

private class RgbaImageSource(image: Image) : PixelSource {
    private val plane = image.planes[0]
    private val buf: ByteBuffer = plane.buffer
    private val ps = plane.pixelStride
    private val rs = plane.rowStride
    override val width = image.width
    override val height = image.height

    override fun rgb(x: Int, y: Int): Int {
        val i = y * rs + x * ps
        return ((buf.get(i).toInt() and 0xff) shl 16) or
            ((buf.get(i + 1).toInt() and 0xff) shl 8) or
            (buf.get(i + 2).toInt() and 0xff)
    }
}

private class YuvImageSource(image: Image) : PixelSource {
    private val left: Int
    private val top: Int
    override val width: Int
    override val height: Int
    private val yb: ByteBuffer
    private val ub: ByteBuffer
    private val vb: ByteBuffer
    private val yRs: Int
    private val yPs: Int
    private val uRs: Int
    private val uPs: Int
    private val vRs: Int
    private val vPs: Int

    init {
        val crop = image.cropRect
        if (crop == null || crop.isEmpty) {
            left = 0; top = 0; width = image.width; height = image.height
        } else {
            left = crop.left; top = crop.top; width = crop.width(); height = crop.height()
        }
        val p = image.planes
        yb = p[0].buffer; yRs = p[0].rowStride; yPs = p[0].pixelStride
        ub = p[1].buffer; uRs = p[1].rowStride; uPs = p[1].pixelStride
        vb = p[2].buffer; vRs = p[2].rowStride; vPs = p[2].pixelStride
    }

    override fun rgb(x: Int, y: Int): Int {
        val ax = x + left
        val ay = y + top
        val cx = ax / 2
        val cy = ay / 2
        val yy = yb.get(ay * yRs + ax * yPs).toInt() and 0xff
        val u = ub.get(cy * uRs + cx * uPs).toInt() and 0xff
        val v = vb.get(cy * vRs + cx * vPs).toInt() and 0xff
        return Yuv.toRgb(yy, u, v)
    }
}

private class YuvBufferSource(
    private val buf: ByteBuffer,
    private val offset: Int,
    override val width: Int,
    override val height: Int,
    private val stride: Int,
    private val slice: Int,
    private val semiPlanar: Boolean,
) : PixelSource {
    private val uvBase = offset + stride * slice
    private val vBasePlanar = uvBase + (stride / 2) * (slice / 2)

    override fun rgb(x: Int, y: Int): Int {
        val yy = buf.get(offset + y * stride + x).toInt() and 0xff
        val u: Int
        val v: Int
        if (semiPlanar) {
            val i = uvBase + (y / 2) * stride + (x / 2) * 2
            u = buf.get(i).toInt() and 0xff
            v = buf.get(i + 1).toInt() and 0xff
        } else {
            val i = (y / 2) * (stride / 2) + x / 2
            u = buf.get(uvBase + i).toInt() and 0xff
            v = buf.get(vBasePlanar + i).toInt() and 0xff
        }
        return Yuv.toRgb(yy, u, v)
    }
}
