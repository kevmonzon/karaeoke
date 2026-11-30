package com.rae.karaeoke

import android.content.Context
import android.os.Handler
import android.os.Looper
import android.os.SystemClock
import android.util.Log
import com.chaquo.python.Python
import com.chaquo.python.android.AndroidPlatform
import java.io.File
import java.io.IOException
import java.net.HttpURLConnection
import java.net.URL

/**
 * Ka-Rae-oke's own server (tools/serve.py) running in this process under Chaquopy.
 * One per process: Python can only be started once, and the server lives as long as the app.
 */
object KaraeokeServer {
    private const val TAG = "KaraeokeServer"

    /** serve.py's DEFAULT_PORT: the page's origin (and so its saved settings) stays the same as on desktop. */
    const val PORT = 52723
    const val URL_LOCAL = "http://127.0.0.1:$PORT/"

    sealed interface State {
        data object Idle : State
        data object Starting : State
        data class Stopped(val exitCode: Int) : State
        data class Failed(val message: String) : State
    }

    @Volatile var state: State = State.Idle
        private set

    @Volatile var dataDir: File? = null
        private set

    /** Runs on the main thread once serve.py has returned (Exit pressed, Stop, or a failure). */
    @Volatile var onExit: ((State) -> Unit)? = null

    private val main = Handler(Looper.getMainLooper())

    @Synchronized
    fun start(ctx: Context, data: File) {
        if (state != State.Idle) return
        state = State.Starting
        dataDir = data
        val app = ctx.applicationContext
        Thread({
            val end: State = try {
                val appDir = AppFiles.prepare(app)
                Log.i(TAG, "code ${AppFiles.buildInfo(app).replace('\n', ' ')}; app=$appDir data=$data")
                if (!Python.isStarted()) Python.start(AndroidPlatform(app))
                val rc = Python.getInstance().getModule("karaeoke_boot")
                    .callAttr("run", appDir.path, data.path, PORT).toInt()
                Log.w(TAG, "serve.py returned $rc")
                State.Stopped(rc)
            } catch (t: Throwable) {
                Log.e(TAG, "serve.py failed", t)
                State.Failed(t.message ?: t.toString())
            }
            state = end
            main.post { onExit?.invoke(end) }
        }, "karaeoke-python").apply {
            isDaemon = true
            start()
        }
    }

    /** Asks serve.py to stop the way the page's Exit button does (it saves play counts first). */
    fun stop() {
        Thread({
            try {
                val c = URL("${URL_LOCAL}api/quit").openConnection() as HttpURLConnection
                c.requestMethod = "POST"
                c.connectTimeout = 1000
                c.readTimeout = 3000
                c.doOutput = true
                c.outputStream.use { it.write("{}".toByteArray()) }
                Log.i(TAG, "stop: HTTP ${c.responseCode}")
                c.inputStream.use { it.readBytes() }
                c.disconnect()
            } catch (e: IOException) {
                Log.w(TAG, "stop: $e")
            }
        }, "karaeoke-stop").start()
    }

    /** Saves play counts still waiting in serve.py's debounce window. Never on the main thread. */
    fun flushInBackground() {
        if (state != State.Starting || !Python.isStarted()) return
        Thread({
            try {
                Python.getInstance().getModule("karaeoke_boot").callAttr("flush")
            } catch (t: Throwable) {
                Log.w(TAG, "flush: $t")
            }
        }, "karaeoke-flush").start()
    }

    /** The server's last printed lines (for the error screen), or "" when Python never started. */
    fun logTail(lines: Int = 25): String =
        try {
            if (!Python.isStarted()) "" else Python.getInstance().getModule("karaeoke_boot")
                .callAttr("log_tail", lines).toString()
        } catch (t: Throwable) {
            ""
        }

    /** Blocks (never on the main thread) until the server answers, dies, or [timeoutMs] passes. */
    fun awaitReady(timeoutMs: Long): Boolean {
        val end = SystemClock.elapsedRealtime() + timeoutMs
        while (SystemClock.elapsedRealtime() < end) {
            if (state is State.Stopped || state is State.Failed) return false
            if (answers()) return true
            Thread.sleep(300)
        }
        return false
    }

    private fun answers(): Boolean =
        try {
            val c = URL("${URL_LOCAL}api/kiosk").openConnection() as HttpURLConnection
            c.connectTimeout = 1000
            c.readTimeout = 3000
            try {
                val ok = c.responseCode == 200
                c.inputStream.use { it.readBytes() } // read it all: a half-read reply resets the socket
                ok
            } finally {
                c.disconnect()
            }
        } catch (_: IOException) {
            false
        }
}
