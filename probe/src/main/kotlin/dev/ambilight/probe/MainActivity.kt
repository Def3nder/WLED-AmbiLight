package dev.ambilight.probe

import android.app.Activity
import android.content.ActivityNotFoundException
import android.content.Intent
import android.graphics.BitmapFactory
import android.media.projection.MediaProjectionManager
import android.os.Bundle
import android.os.Handler
import android.os.Looper
import android.os.SystemClock
import android.view.View
import android.widget.AdapterView
import android.widget.ArrayAdapter
import android.widget.Button
import android.widget.EditText
import android.widget.ImageView
import android.widget.LinearLayout
import android.widget.Spinner
import android.widget.TextView
import dev.ambilight.probe.core.Rgb
import dev.ambilight.probe.core.StartCorner
import dev.ambilight.probe.core.WledPacket
import org.json.JSONObject
import java.io.File
import java.util.Locale

class MainActivity : Activity() {
    private val ui = Handler(Looper.getMainLooper())
    private var autoBack = false
    private var lastThumbRefresh = 0L

    /** Label the spinner currently shows; selection events for it come from code, not from the user. */
    private var shownLabel: String? = null

    private lateinit var wledHost: EditText
    private lateinit var ledTop: EditText
    private lateinit var ledRight: EditText
    private lateinit var ledBottom: EditText
    private lateinit var ledLeft: EditText
    private lateinit var offset: EditText
    private lateinit var brightness: EditText
    private lateinit var startCorner: Spinner
    private lateinit var direction: Spinner
    private lateinit var mode: Spinner
    private lateinit var label: Spinner
    private lateinit var status: TextView
    private lateinit var results: TextView
    private lateinit var thumbs: LinearLayout

    private val corners = StartCorner.entries.toList()
    private val modeIds = listOf(ProbeConfig.MODE_CYCLE) + CaptureMode.IDS

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        setContentView(R.layout.activity_main)
        wledHost = findViewById(R.id.wledHost)
        ledTop = findViewById(R.id.ledTop)
        ledRight = findViewById(R.id.ledRight)
        ledBottom = findViewById(R.id.ledBottom)
        ledLeft = findViewById(R.id.ledLeft)
        offset = findViewById(R.id.offset)
        brightness = findViewById(R.id.brightness)
        startCorner = findViewById(R.id.startCorner)
        direction = findViewById(R.id.direction)
        mode = findViewById(R.id.mode)
        label = findViewById(R.id.label)
        status = findViewById(R.id.status)
        results = findViewById(R.id.results)
        thumbs = findViewById(R.id.thumbs)

        startCorner.adapter = adapter(
            corners.map {
                when (it) {
                    StartCorner.TOP_LEFT -> "oben links"
                    StartCorner.TOP_RIGHT -> "oben rechts"
                    StartCorner.BOTTOM_RIGHT -> "unten rechts"
                    StartCorner.BOTTOM_LEFT -> "unten links"
                }
            },
        )
        direction.adapter = adapter(listOf("im Uhrzeigersinn", "gegen den Uhrzeigersinn"))
        mode.adapter = adapter(
            modeIds.map { if (it == ProbeConfig.MODE_CYCLE) "Alle Modi im Wechsel" else CaptureMode.description(it) },
        )
        label.adapter = adapter(Labels.selectable.map { Labels.title(it) })
        label.onItemSelectedListener = object : AdapterView.OnItemSelectedListener {
            override fun onItemSelected(parent: AdapterView<*>?, view: View?, position: Int, id: Long) {
                val picked = Labels.selectable[position]
                if (picked != shownLabel) {
                    shownLabel = picked
                    ProbeState.label = picked
                }
            }

            override fun onNothingSelected(parent: AdapterView<*>?) = Unit
        }

        findViewById<Button>(R.id.btnStart).setOnClickListener {
            readFields().save(this)
            requestCapture(autoBack = false)
        }
        findViewById<Button>(R.id.btnStop).setOnClickListener { stopProbe() }
        findViewById<Button>(R.id.btnSides).setOnClickListener {
            readFields().save(this)
            sidesTest()
        }
        findViewById<Button>(R.id.btnReset).setOnClickListener {
            val s = ProbeState.service
            if (s != null) s.requestReset() else ResultStore(this).reset()
            ui.postDelayed({ refresh(force = true) }, 300)
        }

        findViewById<Button>(R.id.btnPatterns).setOnClickListener {
            startActivity(Intent(this, PatternActivity::class.java))
        }

        val c = ProbeConfig.load(this)
        ProbeState.label = c.label
        fillFields(c)
        findViewById<Button>(R.id.btnStart).requestFocus()
        handleCommand(intent)
    }

    override fun onNewIntent(intent: Intent) {
        super.onNewIntent(intent)
        setIntent(intent)
        handleCommand(intent)
    }

    override fun onResume() {
        super.onResume()
        ProbeState.uiVisible = true
        refresh(force = true)
        ui.post(refresher)
    }

    override fun onPause() {
        ProbeState.uiVisible = false
        ui.removeCallbacks(refresher)
        readFields().save(this)
        super.onPause()
    }

    /**
     * adb automation, e.g.
     * am start -n dev.ambilight.probe/.MainActivity --es cmd start --es mode cycle --es label home
     *   optional: --es host 192.168.1.50 --es leds 30,50,30,50 --es cycle 5
     */
    private fun handleCommand(i: Intent?) {
        val cmd = i?.getStringExtra("cmd") ?: return
        i.removeExtra("cmd")
        var c = ProbeConfig.load(this)
        i.getStringExtra("host")?.let { c = c.copy(wledHost = it) }
        i.getStringExtra("leds")?.let { c = c.withLeds(it) }
        i.getStringExtra("mode")?.let { if (it in modeIds) c = c.copy(mode = it) }
        i.getStringExtra("cycle")?.toIntOrNull()?.let { c = c.copy(cycleSeconds = it.coerceIn(2, 60)) }
        i.getStringExtra("label")?.let {
            c = c.copy(label = it)
            ProbeState.label = it
        }
        c.save(this)
        fillFields(c)
        when (cmd) {
            "start" -> requestCapture(autoBack = true)
            "stop" -> stopProbe()
        }
    }

    @Suppress("DEPRECATION")
    private fun requestCapture(autoBack: Boolean) {
        this.autoBack = autoBack
        ProbeState.lastError = null
        val mpm = getSystemService(MediaProjectionManager::class.java)
        try {
            startActivityForResult(mpm.createScreenCaptureIntent(), REQ_CAPTURE)
            setStatus("Warte auf Freigabe der Bildschirmaufnahme …")
        } catch (e: ActivityNotFoundException) {
            setStatus(getString(R.string.capture_missing))
        }
    }

    @Deprecated("Activity result API without AndroidX")
    override fun onActivityResult(requestCode: Int, resultCode: Int, data: Intent?) {
        if (requestCode != REQ_CAPTURE) {
            @Suppress("DEPRECATION")
            super.onActivityResult(requestCode, resultCode, data)
            return
        }
        if (resultCode == RESULT_OK && data != null) {
            startForegroundService(
                Intent(this, ProbeService::class.java)
                    .setAction(ProbeService.ACTION_START)
                    .putExtra(ProbeService.EXTRA_CODE, resultCode)
                    .putExtra(ProbeService.EXTRA_DATA, data),
            )
            setStatus(getString(R.string.running_hint))
            if (autoBack) moveTaskToBack(true)
        } else {
            setStatus(getString(R.string.capture_denied))
        }
    }

    private fun stopProbe() {
        ProbeState.service?.requestStop()
        ui.postDelayed({ refresh(force = true) }, 500)
    }

    private fun sidesTest() {
        val c = ProbeConfig.load(this)
        val layout = c.layout()
        if (c.wledHost.isBlank() || layout.count == 0) {
            setStatus("Bitte WLED-Adresse und LED-Anzahl eintragen.")
            return
        }
        val f = c.brightness / 100f
        val pattern = WledPacket.sidesPattern(layout).map {
            Rgb.pack((Rgb.r(it) * f).toInt(), (Rgb.g(it) * f).toInt(), (Rgb.b(it) * f).toInt())
        }.toIntArray()
        setStatus("Sende Seitentest an ${c.wledHost} …")
        Thread {
            val s = WledSender()
            val end = SystemClock.elapsedRealtime() + 5000
            while (SystemClock.elapsedRealtime() < end) {
                s.send(c.wledHost, pattern, 1)
                Thread.sleep(200)
            }
            s.close()
            val err = s.lastError
            ui.post { setStatus(if (err != null) "WLED-Fehler: $err" else getString(R.string.sides_done)) }
        }.start()
    }

    private val refresher = object : Runnable {
        override fun run() {
            refresh(force = false)
            ui.postDelayed(this, 1000)
        }
    }

    private fun refresh(force: Boolean) {
        if (ProbeState.running || force) {
            status.text = ProbeState.statusLine()
        }
        val summary = ResultStore.readSummary(File(ResultStore.dir(this), ResultStore.SUMMARY))
        results.text = formatSummary(summary)
        val now = SystemClock.elapsedRealtime()
        if (force || now - lastThumbRefresh > 3000) {
            lastThumbRefresh = now
            showThumbs()
        }
    }

    private fun formatSummary(o: JSONObject?): String {
        if (o == null) return getString(R.string.no_results)
        val sb = StringBuilder()
        o.optJSONObject("device")?.let { d ->
            sb.append(d.optString("manufacturer")).append(' ').append(d.optString("model"))
                .append(" · ").append(d.optString("soc").ifBlank { d.optString("hardware") })
                .append(" · Android ").append(d.optString("android")).append('\n').append('\n')
        }
        sb.append(String.format(Locale.GERMANY, "%-7s %-9s %5s %5s %7s  %s\n", "Quelle", "Modus", "Zeit", "B/s", "Inhalt", "Ergebnis"))
        val arr = o.optJSONArray("results")
        if (arr != null) {
            for (i in 0 until arr.length()) {
                val r = arr.getJSONObject(i)
                val lbl = r.optString("label")
                val ignored = lbl in Labels.ignored
                sb.append(
                    String.format(
                        Locale.GERMANY, "%-7s %-9s %4.0fs %5.1f %6.0f%%  %s%s\n",
                        Labels.short(lbl), CaptureMode.title(r.optString("mode")),
                        r.optDouble("activeSec"), r.optDouble("fps"), r.optDouble("maxNonBlack") * 100,
                        r.optString("verdict"), if (ignored) " (ignoriert)" else "",
                    ),
                )
            }
        }
        o.optJSONObject("errors")?.let { e ->
            if (e.length() > 0) sb.append("\nFehler:\n")
            e.keys().forEach { k -> sb.append("  ").append(CaptureMode.title(k)).append(": ").append(e.optString(k)).append('\n') }
        }
        return sb.toString()
    }

    private fun showThumbs() {
        thumbs.removeAllViews()
        val dir = File(ResultStore.dir(this), "thumbs")
        val density = resources.displayMetrics.density
        for (lbl in Labels.selectable) {
            val files = CaptureMode.IDS.map { File(dir, "${lbl}_${it}_best.png") }
            if (files.none { it.exists() }) continue
            thumbs.addView(TextView(this).apply {
                text = Labels.title(lbl)
                textSize = 14f
                setPadding(0, (12 * density).toInt(), 0, (4 * density).toInt())
            })
            val row = LinearLayout(this).apply { orientation = LinearLayout.HORIZONTAL }
            CaptureMode.IDS.forEachIndexed { k, id ->
                val col = LinearLayout(this).apply {
                    orientation = LinearLayout.VERTICAL
                    setPadding(0, 0, (8 * density).toInt(), 0)
                }
                val img = ImageView(this).apply {
                    layoutParams = LinearLayout.LayoutParams((128 * density).toInt(), (72 * density).toInt())
                    scaleType = ImageView.ScaleType.FIT_XY
                    setBackgroundColor(0xFF2A2F38.toInt())
                    val f = files[k]
                    if (f.exists()) BitmapFactory.decodeFile(f.path)?.let { setImageBitmap(it) }
                }
                col.addView(img)
                col.addView(TextView(this).apply {
                    text = CaptureMode.title(id)
                    textSize = 12f
                })
                row.addView(col)
            }
            thumbs.addView(row)
        }
    }

    private fun readFields(): ProbeConfig {
        val old = ProbeConfig.load(this)
        return old.copy(
            wledHost = wledHost.text.toString().trim(),
            top = num(ledTop),
            right = num(ledRight),
            bottom = num(ledBottom),
            left = num(ledLeft),
            start = corners[startCorner.selectedItemPosition.coerceAtLeast(0)],
            clockwise = direction.selectedItemPosition != 1,
            offset = num(offset),
            brightness = num(brightness).coerceIn(0, 100),
            mode = modeIds[mode.selectedItemPosition.coerceAtLeast(0)],
            label = Labels.selectable[label.selectedItemPosition.coerceAtLeast(0)],
        )
    }

    private fun fillFields(c: ProbeConfig) {
        wledHost.setText(c.wledHost)
        ledTop.setText(c.top.toString())
        ledRight.setText(c.right.toString())
        ledBottom.setText(c.bottom.toString())
        ledLeft.setText(c.left.toString())
        offset.setText(c.offset.toString())
        brightness.setText(c.brightness.toString())
        startCorner.setSelection(corners.indexOf(c.start))
        direction.setSelection(if (c.clockwise) 0 else 1)
        mode.setSelection(modeIds.indexOf(c.mode).coerceAtLeast(0))
        val labelPos = Labels.selectable.indexOf(c.label).coerceAtLeast(0)
        shownLabel = Labels.selectable[labelPos]
        label.setSelection(labelPos)
    }

    private fun setStatus(text: String) {
        status.text = text
    }

    private fun num(e: EditText) = e.text.toString().trim().toIntOrNull()?.coerceAtLeast(0) ?: 0

    private fun adapter(items: List<String>) =
        ArrayAdapter(this, android.R.layout.simple_spinner_item, items).apply {
            setDropDownViewResource(android.R.layout.simple_spinner_dropdown_item)
        }

    private companion object {
        const val REQ_CAPTURE = 1
    }
}
