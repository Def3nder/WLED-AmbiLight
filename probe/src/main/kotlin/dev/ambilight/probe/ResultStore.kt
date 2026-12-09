package dev.ambilight.probe

import android.content.Context
import android.graphics.Bitmap
import android.os.Build
import dev.ambilight.probe.core.FrameStats
import dev.ambilight.probe.core.PixelSource
import org.json.JSONArray
import org.json.JSONObject
import java.io.File
import java.text.SimpleDateFormat
import java.util.Date
import java.util.Locale

/**
 * Aggregates measurements per (source label, capture mode) and writes them to
 * Android/data/dev.ambilight.probe/files/ so they can be pulled with adb:
 * summary.json, samples.csv and thumbs/<label>_<mode>[_best].png.
 * Use from the capture thread only (except the static readers).
 */
class ResultStore(ctx: Context) {
    val dir: File = ctx.getExternalFilesDir(null) ?: ctx.filesDir
    private val thumbs = File(dir, "thumbs")
    private val csv = File(dir, "samples.csv")
    private val summary = File(dir, SUMMARY)
    private val aggs = LinkedHashMap<String, Agg>()
    private val errors = LinkedHashMap<String, String>()
    private val bestNonBlack = HashMap<String, Double>()

    private var wFrames = 0
    private var wContent = 0
    private var wSumNonBlack = 0.0
    private var wMaxNonBlack = 0.0
    private var wSumLuma = 0.0

    class Agg(val label: String, val mode: String) {
        var activeMs = 0L
        var frames = 0
        var contentFrames = 0
        var sumNonBlack = 0.0
        var maxNonBlack = 0.0
        var sumLuma = 0.0
    }

    private fun agg(label: String, mode: String) = aggs.getOrPut("$label|$mode") { Agg(label, mode) }

    /** Continue with results of earlier runs (until reset). */
    fun load() {
        aggs.clear()
        errors.clear()
        val json = readSummary(summary) ?: return
        json.optJSONObject("errors")?.let { e -> e.keys().forEach { errors[it] = e.getString(it) } }
        val arr = json.optJSONArray("results") ?: return
        for (i in 0 until arr.length()) {
            val o = arr.getJSONObject(i)
            val a = agg(o.getString("label"), o.getString("mode"))
            a.activeMs = (o.optDouble("activeSec") * 1000).toLong()
            a.frames = o.optInt("frames")
            a.contentFrames = o.optInt("contentFrames")
            a.sumNonBlack = o.optDouble("avgNonBlack") * a.frames
            a.maxNonBlack = o.optDouble("maxNonBlack")
            a.sumLuma = o.optDouble("avgLuma") * a.frames
            bestNonBlack["${a.label}_${a.mode}"] = a.maxNonBlack
        }
    }

    fun onFrame(label: String, mode: String, s: FrameStats) {
        val a = agg(label, mode)
        a.frames++
        if (s.hasContent) a.contentFrames++
        a.sumNonBlack += s.nonBlackFraction
        a.maxNonBlack = maxOf(a.maxNonBlack, s.nonBlackFraction)
        a.sumLuma += s.meanLuma
        wFrames++
        if (s.hasContent) wContent++
        wSumNonBlack += s.nonBlackFraction
        wMaxNonBlack = maxOf(wMaxNonBlack, s.nonBlackFraction)
        wSumLuma += s.meanLuma
    }

    /** Called about once per second: adds active time and writes one CSV row plus the summary. */
    fun onTick(label: String, mode: String, elapsedMs: Long) {
        if (elapsedMs > 0) agg(label, mode).activeMs += elapsedMs
        dir.mkdirs()
        if (!csv.exists()) csv.writeText("time,label,mode,frames,content_frames,avg_nonblack,max_nonblack,avg_luma\n")
        val f = wFrames
        csv.appendText(
            String.format(
                Locale.US, "%s,%s,%s,%d,%d,%.4f,%.4f,%.1f\n",
                now(), label, mode, f, wContent,
                if (f > 0) wSumNonBlack / f else 0.0, wMaxNonBlack, if (f > 0) wSumLuma / f else 0.0,
            ),
        )
        wFrames = 0; wContent = 0; wSumNonBlack = 0.0; wMaxNonBlack = 0.0; wSumLuma = 0.0
        writeSummary()
    }

    fun onError(mode: String, message: String) {
        errors[mode] = message
        writeSummary()
    }

    /** Latest picture of a (label, mode) pair, plus the most colorful one seen so far. */
    fun saveThumb(label: String, mode: String, src: PixelSource, nonBlack: Double, latest: Boolean) {
        val key = "${label}_$mode"
        val isBest = nonBlack > (bestNonBlack[key] ?: -1.0)
        if (!latest && !isBest) return
        val bmp = toBitmap(src)
        thumbs.mkdirs()
        if (latest) write(bmp, File(thumbs, "$key.png"))
        if (isBest) {
            bestNonBlack[key] = nonBlack
            write(bmp, File(thumbs, "${key}_best.png"))
        }
        bmp.recycle()
    }

    fun isNewBest(label: String, mode: String, nonBlack: Double) = nonBlack > (bestNonBlack["${label}_$mode"] ?: -1.0)

    fun reset() {
        aggs.clear()
        errors.clear()
        bestNonBlack.clear()
        csv.delete()
        summary.delete()
        thumbs.listFiles()?.forEach { it.delete() }
    }

    fun writeSummary() {
        val o = JSONObject()
        o.put("updated", now())
        o.put("device", deviceInfo())
        o.put("errors", JSONObject(errors as Map<*, *>))
        val arr = JSONArray()
        for (a in aggs.values) {
            arr.put(
                JSONObject()
                    .put("label", a.label)
                    .put("mode", a.mode)
                    .put("activeSec", a.activeMs / 1000.0)
                    .put("frames", a.frames)
                    .put("fps", if (a.activeMs > 0) a.frames * 1000.0 / a.activeMs else 0.0)
                    .put("contentFrames", a.contentFrames)
                    .put("avgNonBlack", if (a.frames > 0) a.sumNonBlack / a.frames else 0.0)
                    .put("maxNonBlack", a.maxNonBlack)
                    .put("avgLuma", if (a.frames > 0) a.sumLuma / a.frames else 0.0)
                    .put("verdict", verdict(a.frames, a.contentFrames)),
            )
        }
        o.put("results", arr)
        dir.mkdirs()
        val tmp = File(dir, "$SUMMARY.tmp")
        tmp.writeText(o.toString(2))
        if (!tmp.renameTo(summary)) {
            summary.delete()
            tmp.renameTo(summary)
        }
    }

    private fun toBitmap(src: PixelSource): Bitmap {
        val px = IntArray(THUMB_W * THUMB_H)
        for (y in 0 until THUMB_H) {
            val sy = y * src.height / THUMB_H
            for (x in 0 until THUMB_W) {
                px[y * THUMB_W + x] = 0xFF000000.toInt() or src.rgb(x * src.width / THUMB_W, sy)
            }
        }
        return Bitmap.createBitmap(px, THUMB_W, THUMB_H, Bitmap.Config.ARGB_8888)
    }

    private fun write(bmp: Bitmap, f: File) {
        val tmp = File(f.parentFile, f.name + ".tmp")
        tmp.outputStream().use { bmp.compress(Bitmap.CompressFormat.PNG, 100, it) }
        if (!tmp.renameTo(f)) {
            f.delete()
            tmp.renameTo(f)
        }
    }

    companion object {
        const val SUMMARY = "summary.json"
        const val THUMB_W = 192
        const val THUMB_H = 108

        fun verdict(frames: Int, contentFrames: Int) = when {
            frames == 0 -> "KEINE BILDER"
            contentFrames * 2 >= frames -> "BILD SICHTBAR"
            contentFrames > 0 -> "TEILWEISE"
            else -> "SCHWARZ"
        }

        fun dir(ctx: Context): File = ctx.getExternalFilesDir(null) ?: ctx.filesDir

        fun readSummary(f: File): JSONObject? =
            if (f.exists()) runCatching { JSONObject(f.readText()) }.getOrNull() else null

        fun deviceInfo(): JSONObject = JSONObject()
            .put("manufacturer", Build.MANUFACTURER)
            .put("model", Build.MODEL)
            .put("device", Build.DEVICE)
            .put("hardware", Build.HARDWARE)
            .put("board", Build.BOARD)
            .put("soc", if (Build.VERSION.SDK_INT >= 31) "${Build.SOC_MANUFACTURER} ${Build.SOC_MODEL}" else "")
            .put("android", Build.VERSION.RELEASE)
            .put("sdk", Build.VERSION.SDK_INT)
            .put("fingerprint", Build.FINGERPRINT)

        private fun now() = SimpleDateFormat("yyyy-MM-dd'T'HH:mm:ss", Locale.US).format(Date())
    }
}
