package dev.ambilight.probe

import android.content.BroadcastReceiver
import android.content.Context
import android.content.Intent
import android.util.Log

/**
 * adb control while the probe runs (protected by the DUMP permission, which only the shell has):
 *   am broadcast -n dev.ambilight.probe/.CommandReceiver --es label hdmi
 *   am broadcast -n dev.ambilight.probe/.CommandReceiver --es cmd stop|reset|status
 * Every reply carries result=1 (running) or 0 and the current status line as data.
 */
class CommandReceiver : BroadcastReceiver() {
    override fun onReceive(context: Context, intent: Intent) {
        intent.getStringExtra("label")?.let {
            ProbeState.label = it
            Log.i(ProbeService.TAG, "Quelle = $it")
        }
        when (intent.getStringExtra("cmd")) {
            "stop" -> ProbeState.service?.requestStop()
            "reset" -> ProbeState.service?.requestReset() ?: ResultStore(context).reset()
        }
        // result=1 while a test is running, so scripts can poll it
        resultCode = if (ProbeState.running) 1 else 0
        resultData = ProbeState.statusLine()
    }
}
