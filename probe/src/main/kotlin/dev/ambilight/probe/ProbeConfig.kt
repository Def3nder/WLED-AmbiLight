package dev.ambilight.probe

import android.content.Context
import dev.ambilight.probe.core.LedLayout
import dev.ambilight.probe.core.StartCorner

data class ProbeConfig(
    val wledHost: String = "",
    val top: Int = 0,
    val right: Int = 0,
    val bottom: Int = 0,
    val left: Int = 0,
    val start: StartCorner = StartCorner.BOTTOM_LEFT,
    val clockwise: Boolean = true,
    val offset: Int = 0,
    val brightness: Int = 60,
    val mode: String = MODE_CYCLE,
    val label: String = Labels.HDMI,
    val cycleSeconds: Int = 5,
) {
    fun layout() = LedLayout(top, right, bottom, left, start, clockwise, offset)

    fun save(ctx: Context) {
        prefs(ctx).edit()
            .putString("wledHost", wledHost.trim())
            .putInt("top", top).putInt("right", right).putInt("bottom", bottom).putInt("left", left)
            .putString("start", start.name)
            .putBoolean("clockwise", clockwise)
            .putInt("offset", offset)
            .putInt("brightness", brightness)
            .putString("mode", mode)
            .putString("label", label)
            .putInt("cycleSeconds", cycleSeconds)
            .apply()
    }

    /** "oben,rechts,unten,links" from adb automation. */
    fun withLeds(spec: String): ProbeConfig {
        val n = spec.split(',').map { it.trim().toIntOrNull() ?: 0 }
        if (n.size != 4) return this
        return copy(top = n[0], right = n[1], bottom = n[2], left = n[3])
    }

    companion object {
        const val MODE_CYCLE = "cycle"

        private fun prefs(ctx: Context) = ctx.getSharedPreferences("probe", Context.MODE_PRIVATE)

        fun load(ctx: Context): ProbeConfig {
            val p = prefs(ctx)
            val d = ProbeConfig()
            return ProbeConfig(
                wledHost = p.getString("wledHost", d.wledHost) ?: "",
                top = p.getInt("top", d.top),
                right = p.getInt("right", d.right),
                bottom = p.getInt("bottom", d.bottom),
                left = p.getInt("left", d.left),
                start = runCatching { StartCorner.valueOf(p.getString("start", d.start.name)!!) }.getOrDefault(d.start),
                clockwise = p.getBoolean("clockwise", d.clockwise),
                offset = p.getInt("offset", d.offset),
                brightness = p.getInt("brightness", d.brightness).coerceIn(0, 100),
                mode = p.getString("mode", d.mode) ?: d.mode,
                label = p.getString("label", d.label) ?: d.label,
                cycleSeconds = p.getInt("cycleSeconds", d.cycleSeconds).coerceIn(2, 60),
            )
        }
    }
}

/** What the TV shows while the probe runs. Set in the app or by adb broadcast. */
object Labels {
    const val HDMI = "hdmi"
    const val APP = "app"
    const val DRM = "drm"
    const val HOME = "home"
    const val OTHER = "other"
    /** The probe app itself is on screen – recorded but not meaningful. */
    const val APP_UI = "app-ui"
    /** Set by the adb script while it switches sources. */
    const val SWITCHING = "switching"

    val selectable = listOf(HDMI, APP, DRM, HOME, OTHER)
    val ignored = setOf(APP_UI, SWITCHING)

    fun title(id: String) = when (id) {
        HDMI -> "HDMI-Eingang"
        APP -> "App-Video (z. B. YouTube)"
        DRM -> "Streaming mit DRM (z. B. Netflix)"
        HOME -> "Startbildschirm"
        OTHER -> "Sonstiges"
        APP_UI -> "Test-App selbst"
        SWITCHING -> "Umschalten"
        else -> id
    }

    fun short(id: String) = when (id) {
        HDMI -> "HDMI"
        APP -> "App"
        DRM -> "DRM"
        HOME -> "Home"
        OTHER -> "Sonst."
        APP_UI -> "App-UI"
        SWITCHING -> "Wechsel"
        else -> id
    }
}

/** Shared in-process state between activity, service and receiver. */
object ProbeState {
    @Volatile var label: String = Labels.HDMI
    @Volatile var uiVisible: Boolean = false
    @Volatile var running: Boolean = false
    @Volatile var currentMode: String? = null
    @Volatile var lastStats: String = ""
    @Volatile var lastError: String? = null
    @Volatile var wledError: String? = null
    @Volatile var service: ProbeService? = null

    val effectiveLabel: String get() = if (uiVisible) Labels.APP_UI else label

    fun statusLine(): String = buildString {
        append(if (running) "läuft" else "gestoppt")
        currentMode?.let { append(" | Modus ").append(CaptureMode.title(it)) }
        append(" | Quelle ").append(Labels.short(label))
        if (lastStats.isNotEmpty()) append(" | ").append(lastStats)
        lastError?.let { append(" | Fehler: ").append(it) }
        wledError?.let { append(" | WLED: ").append(it) }
    }
}
