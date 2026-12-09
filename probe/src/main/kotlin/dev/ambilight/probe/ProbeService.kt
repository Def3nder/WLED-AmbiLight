package dev.ambilight.probe

import android.app.Notification
import android.app.NotificationChannel
import android.app.NotificationManager
import android.app.Service
import android.content.Intent
import android.content.pm.ServiceInfo
import android.hardware.display.DisplayManager
import android.hardware.display.VirtualDisplay
import android.media.projection.MediaProjection
import android.media.projection.MediaProjectionManager
import android.os.Build
import android.os.Handler
import android.os.HandlerThread
import android.os.IBinder
import android.os.SystemClock
import android.util.Log
import android.view.Surface
import dev.ambilight.probe.core.FrameAnalyzer
import dev.ambilight.probe.core.PixelSource
import dev.ambilight.probe.core.Smoother
import dev.ambilight.probe.core.ZoneSampler
import java.util.Locale

/**
 * Foreground service that mirrors the screen into a small VirtualDisplay and cycles the
 * capture modes. Every frame is analysed (black or not), the edge colors go to WLED and
 * the results are written by [ResultStore]. All capture work runs on one HandlerThread.
 */
class ProbeService : Service() {
    private lateinit var thread: HandlerThread
    private lateinit var handler: Handler
    private lateinit var store: ResultStore
    private val wled = WledSender()

    private var projection: MediaProjection? = null
    private var display: VirtualDisplay? = null
    private var queue: List<String> = emptyList()
    private var index = 0
    private var mode: CaptureMode? = null
    private var modeStartedAt = 0L
    private var lastTick = 0L
    private val failed = HashSet<String>()

    private var config = ProbeConfig()
    private var sampler: ZoneSampler? = null
    private var smoother = Smoother(0.5f)
    private var lastSend = 0L
    private val lastThumb = HashMap<String, Long>()

    override fun onBind(intent: Intent?): IBinder? = null

    override fun onCreate() {
        super.onCreate()
        thread = HandlerThread("capture").also { it.start() }
        handler = Handler(thread.looper)
        store = ResultStore(this)
        ProbeState.service = this
    }

    override fun onStartCommand(intent: Intent?, flags: Int, startId: Int): Int {
        when (intent?.action) {
            ACTION_START -> {
                // Android 14: the foreground service must run before getMediaProjection() is called.
                startForeground(NOTIFICATION_ID, notification(), ServiceInfo.FOREGROUND_SERVICE_TYPE_MEDIA_PROJECTION)
                val code = intent.getIntExtra(EXTRA_CODE, 0)
                val data = if (Build.VERSION.SDK_INT >= 33) {
                    intent.getParcelableExtra(EXTRA_DATA, Intent::class.java)
                } else {
                    @Suppress("DEPRECATION")
                    intent.getParcelableExtra(EXTRA_DATA)
                }
                if (data == null) {
                    requestStop()
                } else {
                    handler.post { begin(code, data) }
                }
            }
            ACTION_STOP -> requestStop()
            else -> stopSelf()
        }
        return START_NOT_STICKY
    }

    override fun onDestroy() {
        handler.post { teardown() }
        thread.quitSafely()
        if (ProbeState.service === this) ProbeState.service = null
        super.onDestroy()
    }

    fun requestStop() {
        handler.post {
            teardown()
            wled.close()
            stopForeground(STOP_FOREGROUND_REMOVE)
            stopSelf()
        }
    }

    fun requestReset() {
        handler.post {
            store.reset()
            lastThumb.clear()
        }
    }

    private fun begin(code: Int, data: Intent) {
        teardown()
        config = ProbeConfig.load(this)
        ProbeState.lastError = null
        ProbeState.wledError = null
        store.load()
        val layout = config.layout()
        sampler = if (layout.count > 0) ZoneSampler(layout) else null
        smoother = Smoother(0.5f)
        queue = if (config.mode == ProbeConfig.MODE_CYCLE) CaptureMode.IDS else listOf(config.mode)
        failed.clear()

        val mpm = getSystemService(MediaProjectionManager::class.java)
        val p = try {
            mpm.getMediaProjection(code, data)
        } catch (e: Exception) {
            fail("MediaProjection: $e")
            return
        }
        if (p == null) {
            fail("MediaProjection wurde nicht erteilt")
            return
        }
        projection = p
        p.registerCallback(object : MediaProjection.Callback() {
            override fun onStop() {
                if (projection === p) {
                    projection = null
                    Log.i(TAG, "MediaProjection vom System beendet")
                    requestStop()
                }
            }
        }, handler)

        ProbeState.running = true
        val surface = startMode(0)
        if (surface == null) {
            fail("Kein Aufnahmemodus ließ sich starten")
            return
        }
        try {
            display = p.createVirtualDisplay(
                "ambi-probe", WIDTH, HEIGHT, DPI,
                DisplayManager.VIRTUAL_DISPLAY_FLAG_AUTO_MIRROR, surface, null, handler,
            )
        } catch (e: Exception) {
            fail("VirtualDisplay: $e")
            return
        }
        lastTick = SystemClock.elapsedRealtime()
        handler.postDelayed(tick, 1000)
        scheduleCycle()
        Log.i(TAG, "Test gestartet, Modi: $queue")
    }

    /** Starts the first working mode at or after [from] (cyclic). Failing modes are recorded and skipped. */
    private fun startMode(from: Int): Surface? {
        for (k in queue.indices) {
            val i = (from + k) % queue.size
            val id = queue[i]
            if (id in failed) continue
            val m = try {
                CaptureMode.create(id)
            } catch (e: Exception) {
                failed += id
                store.onError(id, e.toString())
                continue
            }
            try {
                val s = m.start(WIDTH, HEIGHT, handler, sinkFor(m))
                mode = m
                index = i
                modeStartedAt = SystemClock.elapsedRealtime()
                ProbeState.currentMode = id
                Log.i(TAG, "Modus ${CaptureMode.title(id)} aktiv")
                return s
            } catch (e: Throwable) {
                Log.w(TAG, "Modus $id: $e")
                failed += id
                store.onError(id, "Start: $e")
                runCatching { m.stop() }
            }
        }
        return null
    }

    private fun switchToNext() {
        val d = display ?: return
        flushTick()
        val old = mode
        mode = null
        val surface = startMode((index + 1) % queue.size)
        if (surface == null) {
            runCatching { old?.stop() }
            fail("Kein Aufnahmemodus mehr verfügbar")
            return
        }
        try {
            d.setSurface(surface)
        } catch (e: Exception) {
            fail("Surface wechseln: $e")
        }
        if (old != null) runCatching { old.stop() }
        scheduleCycle()
    }

    private val cycle = Runnable { switchToNext() }

    private fun scheduleCycle() {
        handler.removeCallbacks(cycle)
        if (queue.size - failed.size > 1) handler.postDelayed(cycle, config.cycleSeconds * 1000L)
    }

    private val tick = object : Runnable {
        override fun run() {
            flushTick()
            handler.postDelayed(this, 1000)
        }
    }

    private fun flushTick() {
        val now = SystemClock.elapsedRealtime()
        val m = mode ?: return
        val from = maxOf(lastTick, modeStartedAt + SETTLE_MS)
        store.onTick(ProbeState.effectiveLabel, m.id, (now - from).coerceAtLeast(0))
        lastTick = now
    }

    private fun sinkFor(m: CaptureMode) = object : FrameSink {
        override fun onFrame(src: PixelSource) {
            if (mode !== m) return
            handleFrame(m, src)
        }

        override fun onError(message: String) {
            handler.post {
                Log.w(TAG, "${m.id}: $message")
                store.onError(m.id, message)
                if (mode === m) {
                    failed += m.id
                    switchToNext()
                }
            }
        }
    }

    private fun handleFrame(m: CaptureMode, src: PixelSource) {
        val now = SystemClock.elapsedRealtime()
        val label = ProbeState.effectiveLabel
        val stats = FrameAnalyzer.analyze(src)
        ProbeState.lastStats = String.format(
            Locale.GERMANY, "%s: %.0f %% nicht schwarz", CaptureMode.title(m.id), stats.nonBlackFraction * 100,
        )
        if (now - modeStartedAt >= SETTLE_MS) {
            store.onFrame(label, m.id, stats)
            val key = "$label|${m.id}"
            val latest = now - (lastThumb[key] ?: 0L) >= THUMB_EVERY_MS
            if (latest || (store.isNewBest(label, m.id, stats.nonBlackFraction) && now - (lastThumb["$key|best"] ?: 0L) >= 500)) {
                store.saveThumb(label, m.id, src, stats.nonBlackFraction, latest)
                if (latest) lastThumb[key] = now
                lastThumb["$key|best"] = now
            }
        }
        val s = sampler
        if (s != null && config.wledHost.isNotBlank() && now - lastSend >= 1000L / WLED_FPS) {
            lastSend = now
            wled.send(config.wledHost, smoother.apply(s.sample(src), config.brightness / 100f))
            ProbeState.wledError = wled.lastError
        }
    }

    private fun teardown() {
        handler.removeCallbacks(tick)
        handler.removeCallbacks(cycle)
        if (mode != null) flushTick()
        val m = mode
        mode = null
        runCatching { display?.release() }
        display = null
        runCatching { m?.stop() }
        val p = projection
        projection = null
        runCatching { p?.stop() }
        if (ProbeState.running) store.writeSummary()
        ProbeState.running = false
        ProbeState.currentMode = null
    }

    private fun fail(message: String) {
        Log.e(TAG, message)
        ProbeState.lastError = message
        store.onError("dienst", message)
        requestStop()
    }

    private fun notification(): Notification {
        val nm = getSystemService(NotificationManager::class.java)
        nm.createNotificationChannel(NotificationChannel(CHANNEL, "AmbiLight-Test", NotificationManager.IMPORTANCE_LOW))
        return Notification.Builder(this, CHANNEL)
            .setContentTitle("AmbiLight-Test läuft")
            .setContentText("Bildschirmränder werden ausgewertet")
            .setSmallIcon(R.drawable.ic_launcher)
            .setOngoing(true)
            .build()
    }

    companion object {
        const val TAG = "AmbiProbe"
        const val ACTION_START = "dev.ambilight.probe.action.START"
        const val ACTION_STOP = "dev.ambilight.probe.action.STOP"
        const val EXTRA_CODE = "code"
        const val EXTRA_DATA = "data"

        /** 16:9 and a multiple of 16 in both directions, which video encoders need. */
        const val WIDTH = 512
        const val HEIGHT = 288
        private const val DPI = 160
        private const val NOTIFICATION_ID = 1
        private const val CHANNEL = "probe"

        /** Frames right after a mode switch are ignored in the statistics. */
        private const val SETTLE_MS = 600L
        private const val THUMB_EVERY_MS = 2000L
        private const val WLED_FPS = 30
    }
}
