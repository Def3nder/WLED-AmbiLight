package dev.ambilight.probe

import android.app.Notification
import android.app.NotificationChannel
import android.app.NotificationManager
import android.app.Service
import android.content.Intent
import android.content.pm.ServiceInfo
import android.graphics.PixelFormat
import android.os.Build
import android.os.Handler
import android.os.IBinder
import android.os.Looper
import android.provider.Settings
import android.util.Log
import android.view.WindowManager

/**
 * Shows a test picture as a window ABOVE whatever is running (AmbiCam's calibration): the app underneath keeps
 * the focus and keeps playing, and the picture is 80 % opaque at most (see the window flags below), because from its point of view nothing happened. A full-screen activity would
 * stop it (Netflix and Prime Video end their playback), so this is the way to measure during a film.
 *
 * adb (the permission has to be granted once: appops set dev.ambilight.probe SYSTEM_ALERT_WINDOW allow):
 *   am start-foreground-service -n dev.ambilight.probe/.OverlayService --ei pattern 0     (0 white, 1 black, 2 colored edges)
 *   ... --ei color 16711680                                                                (a solid color, 0xRRGGBB decimal)
 *   ... --ez hide true                                                                      (remove it)
 * As a safety net the picture removes itself after `--ei timeout <seconds>` (default 60) if nobody hides it or
 * sends it again: AmbiCam refreshes it every 20 s while it measures, so a crash of the Pi cannot leave the TV white.
 */
class OverlayService : Service() {
    private val handler = Handler(Looper.getMainLooper())
    private var view: PatternView? = null
    private val autoHide = Runnable {
        Log.w(TAG, "Overlay nach dem Zeitlimit entfernt")
        hide()
    }

    override fun onBind(intent: Intent?): IBinder? = null

    override fun onStartCommand(intent: Intent?, flags: Int, startId: Int): Int {
        startAsForeground()
        if (intent == null || intent.getBooleanExtra(EXTRA_HIDE, false)) {
            hide()
            return START_NOT_STICKY
        }
        if (!Settings.canDrawOverlays(this)) {
            // The permission is missing: say so in the log (AmbiCam looks for the window and falls back to the activity).
            Log.e(TAG, "SYSTEM_ALERT_WINDOW fehlt: appops set $packageName SYSTEM_ALERT_WINDOW allow")
            hide()
            return START_NOT_STICKY
        }
        val color = intent.getIntExtra(PatternActivity.EXTRA_COLOR, -1)
        try {
            show(intent.getIntExtra(PatternActivity.EXTRA_PATTERN, 0), if (color in 0..0xFFFFFF) color else null)
        } catch (e: RuntimeException) {  // BadTokenException, SecurityException: no window, no problem for the app underneath
            Log.e(TAG, "Overlay lässt sich nicht anzeigen", e)
            hide()
            return START_NOT_STICKY
        }
        handler.removeCallbacks(autoHide)
        handler.postDelayed(autoHide, intent.getLongExtra(EXTRA_TIMEOUT_S, DEFAULT_TIMEOUT_S).coerceIn(1, 3600) * 1000)
        return START_NOT_STICKY
    }

    private fun show(pattern: Int, color: Int?) {
        val existing = view
        if (existing != null) {  // just change the picture
            existing.show(pattern, false, color)
            return
        }
        val v = PatternView(this)
        v.show(pattern, false, color)
        // Not focusable AND not touchable: the app below keeps the focus and the input, so the playback, the remote
        // control and the screensaver go on as before. The price: Android limits the opacity of such a window above
        // other apps to 0.8 (measured on the TCL: white becomes 204, not 255, and what is below shines through).
        // That is plenty for finding the bright screen, but not for measuring black or colors, which therefore use the
        // full-screen activity. A touchable window would be fully opaque, but it ended the screensaver on that TV.
        val params = WindowManager.LayoutParams(
            WindowManager.LayoutParams.MATCH_PARENT,
            WindowManager.LayoutParams.MATCH_PARENT,
            WindowManager.LayoutParams.TYPE_APPLICATION_OVERLAY,
            // no FLAG_KEEP_SCREEN_ON: the screen is on anyway, and a window that keeps it on may end a running screensaver
            WindowManager.LayoutParams.FLAG_NOT_FOCUSABLE or WindowManager.LayoutParams.FLAG_NOT_TOUCHABLE or
                WindowManager.LayoutParams.FLAG_LAYOUT_IN_SCREEN or WindowManager.LayoutParams.FLAG_LAYOUT_NO_LIMITS,
            PixelFormat.OPAQUE,
        )
        if (Build.VERSION.SDK_INT >= 28) {
            params.layoutInDisplayCutoutMode = WindowManager.LayoutParams.LAYOUT_IN_DISPLAY_CUTOUT_MODE_SHORT_EDGES
        }
        params.title = WINDOW_TITLE
        (getSystemService(WINDOW_SERVICE) as WindowManager).addView(v, params)
        view = v
    }

    private fun hide() {
        handler.removeCallbacks(autoHide)
        view?.let {
            try {
                (getSystemService(WINDOW_SERVICE) as WindowManager).removeViewImmediate(it)
            } catch (e: RuntimeException) {
                Log.w(TAG, "Overlay war schon weg", e)
            }
        }
        view = null
        stopForeground(STOP_FOREGROUND_REMOVE)
        stopSelf()
    }

    override fun onDestroy() {
        view?.let {
            try {
                (getSystemService(WINDOW_SERVICE) as WindowManager).removeViewImmediate(it)
            } catch (_: RuntimeException) {
            }
        }
        view = null
        handler.removeCallbacks(autoHide)
        super.onDestroy()
    }

    private fun startAsForeground() {
        val manager = getSystemService(NotificationManager::class.java)
        manager.createNotificationChannel(NotificationChannel(CHANNEL, "Testbild", NotificationManager.IMPORTANCE_MIN))
        val notification = Notification.Builder(this, CHANNEL)
            .setSmallIcon(R.drawable.ic_launcher)
            .setContentTitle("AmbiCam-Testbild")
            .setOngoing(true)
            .build()
        if (Build.VERSION.SDK_INT >= 34) {
            startForeground(NOTIFICATION_ID, notification, ServiceInfo.FOREGROUND_SERVICE_TYPE_SPECIAL_USE)
        } else {
            startForeground(NOTIFICATION_ID, notification)
        }
    }

    companion object {
        const val TAG = "AmbiCamOverlay"
        const val WINDOW_TITLE = "AmbiCamOverlay"
        const val EXTRA_HIDE = "hide"
        const val EXTRA_TIMEOUT_S = "timeout"
        const val DEFAULT_TIMEOUT_S = 60L
        private const val CHANNEL = "overlay"
        private const val NOTIFICATION_ID = 7
    }
}
