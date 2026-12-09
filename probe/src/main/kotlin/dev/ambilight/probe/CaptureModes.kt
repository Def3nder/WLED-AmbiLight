package dev.ambilight.probe

import android.graphics.ImageFormat
import android.graphics.PixelFormat
import android.hardware.HardwareBuffer
import android.media.ImageReader
import android.media.MediaCodec
import android.media.MediaCodecInfo
import android.media.MediaFormat
import android.os.Handler
import android.view.Surface
import dev.ambilight.probe.core.PixelSource

interface FrameSink {
    /** Called on the capture thread. [src] is only valid during the call. */
    fun onFrame(src: PixelSource)
    fun onError(message: String)
}

/**
 * One way of receiving the mirrored screen. The service keeps a single VirtualDisplay and
 * swaps its target surface between modes, so all modes run under one MediaProjection consent.
 */
abstract class CaptureMode(val id: String) {
    abstract fun start(width: Int, height: Int, handler: Handler, sink: FrameSink): Surface
    abstract fun stop()

    companion object {
        const val STANDARD = "standard"
        const val ENC_RGBA = "enc_rgba"
        const val ENC_YUV = "enc_yuv"
        const val CODEC = "codec"
        val IDS = listOf(STANDARD, ENC_RGBA, ENC_YUV, CODEC)

        fun title(id: String) = when (id) {
            STANDARD -> "Standard"
            ENC_RGBA -> "Enc-RGBA"
            ENC_YUV -> "Enc-YUV"
            CODEC -> "Codec"
            else -> id
        }

        fun description(id: String) = when (id) {
            STANDARD -> "ImageReader RGBA – normale Bildschirmaufnahme"
            ENC_RGBA -> "ImageReader RGBA mit Video-Encoder-Flag"
            ENC_YUV -> "ImageReader YUV mit Video-Encoder-Flag"
            CODEC -> "H.264-Encoder → Decoder (wie Bildschirmaufnahme-Video)"
            else -> id
        }

        fun create(id: String): CaptureMode = when (id) {
            STANDARD -> ImageReaderMode(id, PixelFormat.RGBA_8888, 0L)
            ENC_RGBA -> ImageReaderMode(id, PixelFormat.RGBA_8888, HardwareBuffer.USAGE_VIDEO_ENCODE)
            ENC_YUV -> ImageReaderMode(id, ImageFormat.YUV_420_888, HardwareBuffer.USAGE_VIDEO_ENCODE)
            CODEC -> CodecMode()
            else -> throw IllegalArgumentException("Unbekannter Modus $id")
        }
    }
}

/**
 * Screen → ImageReader. With the video-encoder usage bit some compositors treat the virtual
 * display like a screen recording and may include hardware video layers.
 */
class ImageReaderMode(id: String, private val format: Int, private val extraUsage: Long) : CaptureMode(id) {
    private var reader: ImageReader? = null

    override fun start(width: Int, height: Int, handler: Handler, sink: FrameSink): Surface {
        val r = ImageReader.newInstance(width, height, format, 3, HardwareBuffer.USAGE_CPU_READ_OFTEN or extraUsage)
        var reported = false
        r.setOnImageAvailableListener({ rd ->
            val img = try {
                rd.acquireLatestImage()
            } catch (e: Throwable) {
                // e.g. the compositor delivers RGBA although YUV was requested
                if (!reported) {
                    reported = true
                    sink.onError("Bild holen: $e")
                }
                null
            } ?: return@setOnImageAvailableListener
            try {
                sink.onFrame(PixelSources.of(img))
            } catch (e: Throwable) {
                sink.onError("Auswertung: $e")
            } finally {
                img.close()
            }
        }, handler)
        reader = r
        return r.surface
    }

    override fun stop() {
        reader?.setOnImageAvailableListener(null, null)
        reader?.close()
        reader = null
    }
}

/**
 * Screen → H.264 encoder input surface → decoder → YUV frames.
 * This is the path screen recorders use; on some TVs it sees video layers the ImageReader path misses.
 * All callbacks run on the capture handler, so no locking is needed.
 */
class CodecMode : CaptureMode(CODEC) {
    private var encoder: MediaCodec? = null
    private var decoder: MediaCodec? = null
    private var inputSurface: Surface? = null
    private val pending = ArrayDeque<Pending>()
    private val freeInputs = ArrayDeque<Int>()
    private var waitForKeyFrame = false
    private var stopped = false

    private class Pending(val data: ByteArray, val ptsUs: Long)

    override fun start(width: Int, height: Int, handler: Handler, sink: FrameSink): Surface {
        val format = MediaFormat.createVideoFormat(MIME, width, height).apply {
            setInteger(MediaFormat.KEY_COLOR_FORMAT, MediaCodecInfo.CodecCapabilities.COLOR_FormatSurface)
            setInteger(MediaFormat.KEY_BIT_RATE, 2_000_000)
            setInteger(MediaFormat.KEY_FRAME_RATE, 30)
            setInteger(MediaFormat.KEY_I_FRAME_INTERVAL, 1)
            setLong(MediaFormat.KEY_REPEAT_PREVIOUS_FRAME_AFTER, 200_000L)
        }
        val enc = MediaCodec.createEncoderByType(MIME)
        encoder = enc
        enc.setCallback(object : MediaCodec.Callback() {
            override fun onInputBufferAvailable(codec: MediaCodec, index: Int) = Unit

            override fun onOutputBufferAvailable(codec: MediaCodec, index: Int, info: MediaCodec.BufferInfo) {
                if (stopped) return
                try {
                    val isConfig = info.flags and MediaCodec.BUFFER_FLAG_CODEC_CONFIG != 0
                    val isKey = info.flags and MediaCodec.BUFFER_FLAG_KEY_FRAME != 0
                    val buf = codec.getOutputBuffer(index)
                    if (buf != null && info.size > 0 && !isConfig) {
                        if (pending.size >= MAX_PENDING) {
                            pending.clear()
                            waitForKeyFrame = true
                        }
                        if (!waitForKeyFrame || isKey) {
                            waitForKeyFrame = false
                            val bytes = ByteArray(info.size)
                            buf.position(info.offset)
                            buf.limit(info.offset + info.size)
                            buf.get(bytes)
                            pending.addLast(Pending(bytes, info.presentationTimeUs))
                        }
                    }
                    codec.releaseOutputBuffer(index, false)
                    pump()
                } catch (e: IllegalStateException) {
                    // codec is being stopped
                }
            }

            override fun onOutputFormatChanged(codec: MediaCodec, format: MediaFormat) {
                if (decoder == null && !stopped) {
                    try {
                        startDecoder(format, width, height, handler, sink)
                    } catch (e: Exception) {
                        sink.onError("Decoder: $e")
                    }
                }
            }

            override fun onError(codec: MediaCodec, e: MediaCodec.CodecException) {
                if (!stopped) sink.onError("Encoder: ${e.diagnosticInfo}")
            }
        }, handler)
        enc.configure(format, null, null, MediaCodec.CONFIGURE_FLAG_ENCODE)
        val surface = enc.createInputSurface()
        inputSurface = surface
        enc.start()
        return surface
    }

    private fun startDecoder(encFormat: MediaFormat, width: Int, height: Int, handler: Handler, sink: FrameSink) {
        val f = MediaFormat.createVideoFormat(MIME, width, height)
        encFormat.getByteBuffer("csd-0")?.let { f.setByteBuffer("csd-0", it) }
        encFormat.getByteBuffer("csd-1")?.let { f.setByteBuffer("csd-1", it) }
        f.setInteger(MediaFormat.KEY_COLOR_FORMAT, MediaCodecInfo.CodecCapabilities.COLOR_FormatYUV420Flexible)
        val dec = MediaCodec.createDecoderByType(MIME)
        decoder = dec
        dec.setCallback(object : MediaCodec.Callback() {
            override fun onInputBufferAvailable(codec: MediaCodec, index: Int) {
                if (stopped) return
                freeInputs.addLast(index)
                pump()
            }

            override fun onOutputBufferAvailable(codec: MediaCodec, index: Int, info: MediaCodec.BufferInfo) {
                if (stopped) return
                try {
                    if (info.size > 0) {
                        val img = codec.getOutputImage(index)
                        if (img != null) {
                            try {
                                sink.onFrame(PixelSources.of(img))
                            } finally {
                                img.close()
                            }
                        } else {
                            val buf = codec.getOutputBuffer(index)
                            if (buf != null) sink.onFrame(PixelSources.of(buf, info.offset, codec.outputFormat))
                        }
                    }
                } catch (e: IllegalStateException) {
                    if (!stopped) sink.onError("Decoder-Ausgabe: $e")
                } catch (e: Throwable) {
                    sink.onError("Auswertung: $e")
                } finally {
                    try {
                        codec.releaseOutputBuffer(index, false)
                    } catch (e: IllegalStateException) {
                        // codec is being stopped
                    }
                }
            }

            override fun onOutputFormatChanged(codec: MediaCodec, format: MediaFormat) = Unit

            override fun onError(codec: MediaCodec, e: MediaCodec.CodecException) {
                if (!stopped) sink.onError("Decoder: ${e.diagnosticInfo}")
            }
        }, handler)
        dec.configure(f, null, null, 0)
        dec.start()
    }

    private fun pump() {
        val dec = decoder ?: return
        while (pending.isNotEmpty() && freeInputs.isNotEmpty()) {
            val p = pending.removeFirst()
            val idx = freeInputs.removeFirst()
            val buf = dec.getInputBuffer(idx) ?: continue
            buf.clear()
            if (p.data.size > buf.capacity()) {
                // frame larger than the decoder's input buffer: drop it, keep the buffer
                freeInputs.addFirst(idx)
                continue
            }
            buf.put(p.data)
            dec.queueInputBuffer(idx, 0, p.data.size, p.ptsUs, 0)
        }
    }

    override fun stop() {
        stopped = true
        encoder?.let { runCatching { it.stop() }; runCatching { it.release() } }
        decoder?.let { runCatching { it.stop() }; runCatching { it.release() } }
        inputSurface?.release()
        encoder = null
        decoder = null
        inputSurface = null
        pending.clear()
        freeInputs.clear()
    }

    private companion object {
        const val MIME = MediaFormat.MIMETYPE_VIDEO_AVC
        const val MAX_PENDING = 30
    }
}
