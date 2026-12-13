package dev.ambilight.probe

import android.app.Activity
import android.content.Context
import android.content.Intent
import android.graphics.Canvas
import android.graphics.Color
import android.graphics.Paint
import android.os.Build
import android.os.Bundle
import android.view.KeyEvent
import android.view.View
import android.view.WindowInsets
import android.view.WindowInsetsController
import android.view.WindowManager

/**
 * Full-screen test pictures for the camera ambilight (AmbiCam):
 * white (corner detection, white balance), black (black level), colored edges (LED mapping).
 * Left/Right switch, Back ends. adb: am start -n dev.ambilight.probe/.PatternActivity --ei pattern 0
 * (optional --ez caption false: no caption, used by AmbiCam's automatic calibration).
 * --ei color <0xRRGGBB as decimal> shows one solid color instead (AmbiCam's color calibration).
 */
class PatternActivity : Activity() {
    private lateinit var view: PatternView

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        window.addFlags(WindowManager.LayoutParams.FLAG_KEEP_SCREEN_ON)
        view = PatternView(this)
        setContentView(view)
        showFrom(intent, view.pattern)
    }

    /** Pattern from `pattern`, or a full-screen solid color from `color` (0xRRGGBB as a decimal int). */
    private fun showFrom(intent: Intent, defaultPattern: Int) {
        val color = intent.getIntExtra(EXTRA_COLOR, -1)
        view.show(
            intent.getIntExtra(EXTRA_PATTERN, defaultPattern),
            intent.getBooleanExtra(EXTRA_CAPTION, true) && color < 0,
            if (color in 0..0xFFFFFF) color else null,
        )
    }

    override fun onResume() {
        super.onResume()
        if (Build.VERSION.SDK_INT >= 30) {
            window.insetsController?.let {
                it.hide(WindowInsets.Type.systemBars())
                it.systemBarsBehavior = WindowInsetsController.BEHAVIOR_SHOW_TRANSIENT_BARS_BY_SWIPE
            }
        } else {
            @Suppress("DEPRECATION")
            window.decorView.systemUiVisibility = View.SYSTEM_UI_FLAG_FULLSCREEN or
                View.SYSTEM_UI_FLAG_HIDE_NAVIGATION or View.SYSTEM_UI_FLAG_IMMERSIVE_STICKY
        }
    }

    override fun onNewIntent(intent: Intent) {
        super.onNewIntent(intent)
        showFrom(intent, view.pattern)
    }

    override fun onKeyDown(keyCode: Int, event: KeyEvent): Boolean {
        when (keyCode) {
            KeyEvent.KEYCODE_DPAD_RIGHT, KeyEvent.KEYCODE_DPAD_CENTER, KeyEvent.KEYCODE_ENTER -> view.show(view.pattern + 1)
            KeyEvent.KEYCODE_DPAD_LEFT -> view.show(view.pattern - 1)
            else -> return super.onKeyDown(keyCode, event)
        }
        return true
    }

    companion object {
        const val EXTRA_PATTERN = "pattern"

        /** false: no caption (AmbiCam's automatic calibration measures right away). */
        const val EXTRA_CAPTION = "caption"

        /** Solid reference color for AmbiCam's color calibration, e.g. --ei color 16711680 for pure red. */
        const val EXTRA_COLOR = "color"
        val NAMES = listOf(
            "Weiß – Ecken erkennen, Weißabgleich",
            "Schwarz – Schwarzwert",
            "Farbige Ränder – oben rot, rechts grün, unten blau, links gelb",
        )
    }
}

internal class PatternView(context: Context) : View(context) {
    var pattern = 0
        private set
    private var captionUntil = 0L
    private val paint = Paint(Paint.ANTI_ALIAS_FLAG)
    private val text = Paint(Paint.ANTI_ALIAS_FLAG).apply {
        color = Color.WHITE
        textSize = 34f
        setShadowLayer(6f, 0f, 0f, Color.BLACK)
    }

    /** Full-screen color that replaces the pattern while set (null = show the pattern). */
    private var solid: Int? = null

    fun show(p: Int, caption: Boolean = true, color: Int? = null) {
        val n = PatternActivity.NAMES.size
        pattern = ((p % n) + n) % n
        solid = color
        captionUntil = if (caption) System.currentTimeMillis() + CAPTION_MS else 0L
        invalidate()
        postDelayed({ invalidate() }, CAPTION_MS + 50)
    }

    override fun onDraw(canvas: Canvas) {
        val w = width.toFloat()
        val h = height.toFloat()
        solid?.let {
            canvas.drawColor(0xFF000000.toInt() or it)
            return
        }
        when (pattern) {
            0 -> canvas.drawColor(Color.WHITE)
            1 -> canvas.drawColor(Color.BLACK)
            else -> {
                canvas.drawColor(Color.rgb(90, 90, 90))
                val band = h * 0.15f
                rect(canvas, 0f, 0f, w, band, Color.RED)
                rect(canvas, 0f, h - band, w, h, Color.BLUE)
                rect(canvas, 0f, band, band, h - band, Color.rgb(255, 210, 0))
                rect(canvas, w - band, band, w, h - band, Color.GREEN)
            }
        }
        // short caption after switching, then a clean picture for the measurement
        if (System.currentTimeMillis() < captionUntil) {
            val caption = "${PatternActivity.NAMES[pattern]}   ·   ◀ ▶ wechseln, Zurück beendet"
            canvas.drawText(caption, (w - text.measureText(caption)) / 2, h / 2, text)
        }
    }

    private fun rect(c: Canvas, l: Float, t: Float, r: Float, b: Float, color: Int) {
        paint.color = color
        c.drawRect(l, t, r, b, paint)
    }

    companion object {
        const val CAPTION_MS = 2500L
    }
}
