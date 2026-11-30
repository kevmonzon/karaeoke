package com.rae.karaeoke

import android.Manifest
import android.app.Activity
import android.content.ActivityNotFoundException
import android.content.Intent
import android.content.pm.ApplicationInfo
import android.content.pm.PackageManager
import android.graphics.Color
import android.net.Uri
import android.os.Build
import android.os.Bundle
import android.os.Handler
import android.os.Looper
import android.os.Process
import android.provider.Settings
import android.util.Log
import android.util.TypedValue
import android.view.Gravity
import android.view.View
import android.view.WindowInsets
import android.view.WindowInsetsController
import android.view.WindowManager
import android.webkit.ConsoleMessage
import android.webkit.PermissionRequest
import android.webkit.WebChromeClient
import android.webkit.WebResourceRequest
import android.webkit.WebView
import android.webkit.WebViewClient
import android.widget.Button
import android.widget.FrameLayout
import android.widget.LinearLayout
import android.widget.ScrollView
import android.widget.TextView

/**
 * The whole app: find the karaeoke folder → start serve.py → show its page full screen.
 * Until the page is ready a plain status panel explains what is happening (or what is missing).
 */
class MainActivity : Activity() {
    private val main = Handler(Looper.getMainLooper())
    private lateinit var web: WebView
    private lateinit var panel: View
    private lateinit var title: TextView
    private lateinit var body: TextView
    private lateinit var primary: Button
    private lateinit var secondary: Button
    private var waitingForSettings = false
    private var waiting = false
    private var pendingMic: PermissionRequest? = null

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        window.addFlags(WindowManager.LayoutParams.FLAG_KEEP_SCREEN_ON)
        if (applicationInfo.flags and ApplicationInfo.FLAG_DEBUGGABLE != 0) {
            WebView.setWebContentsDebuggingEnabled(true)
        }
        buildUi()
        KaraeokeServer.onExit = ::onServerExit
        proceed()
    }

    override fun onResume() {
        super.onResume()
        if (waitingForSettings) {
            waitingForSettings = false
            proceed()
        }
    }

    override fun onStop() {
        super.onStop()
        KaraeokeServer.flushInBackground() // Android may end a hidden app without warning
    }

    override fun onDestroy() {
        if (KaraeokeServer.onExit == ::onServerExit) KaraeokeServer.onExit = null
        super.onDestroy()
    }

    override fun onWindowFocusChanged(hasFocus: Boolean) {
        super.onWindowFocusChanged(hasFocus)
        if (hasFocus) goImmersive()
    }

    /** Back is the page's: it closes the top panel through its own history entries (shell.js). */
    @Deprecated("Activity.onBackPressed is still delivered for apps that do not opt in to predictive back")
    override fun onBackPressed() {
        when {
            web.visibility == View.VISIBLE && web.canGoBack() -> web.goBack()
            web.visibility == View.VISIBLE -> moveTaskToBack(true) // keep the server for the guests
            else -> super.onBackPressed()
        }
    }

    override fun onRequestPermissionsResult(requestCode: Int, permissions: Array<out String>, grantResults: IntArray) {
        super.onRequestPermissionsResult(requestCode, permissions, grantResults)
        when (requestCode) {
            REQ_STORAGE -> proceed()
            REQ_MIC -> {
                val request = pendingMic ?: return
                pendingMic = null
                if (grantResults.firstOrNull() == PackageManager.PERMISSION_GRANTED) {
                    request.grant(arrayOf(PermissionRequest.RESOURCE_AUDIO_CAPTURE))
                } else {
                    request.deny()
                }
            }
        }
    }

    // ---- flow -----------------------------------------------------------------------------

    private fun proceed() {
        when (KaraeokeServer.state) {
            KaraeokeServer.State.Idle -> Unit
            KaraeokeServer.State.Starting -> { waitForServer(); return }
            is KaraeokeServer.State.Stopped, is KaraeokeServer.State.Failed -> { showFailure(); return }
        }
        if (!Storage.hasAccess(this)) {
            showAccessScreen()
            return
        }
        val folder = DataFolder.find(this)
        if (folder == null) {
            showNotFound()
            return
        }
        KaraeokeServer.start(this, folder)
        KaraeokeService.start(this)
        if (Build.VERSION.SDK_INT >= 33 &&
            checkSelfPermission(Manifest.permission.POST_NOTIFICATIONS) != PackageManager.PERMISSION_GRANTED
        ) {
            requestPermissions(arrayOf(Manifest.permission.POST_NOTIFICATIONS), REQ_NOTIFY)
        }
        waitForServer()
    }

    private fun waitForServer() {
        if (waiting) return
        waiting = true
        val folder = KaraeokeServer.dataDir
        val missing = folder?.let { DataFolder.missingParts(it) }.orEmpty()
        showPanel(
            "Starting Ka-Rae-oke…",
            buildString {
                append("Song folder: ").append(folder?.path ?: "?")
                if (missing.isNotEmpty()) append("\n\nNot in the folder:\n• ").append(missing.joinToString("\n• "))
                append("\n\nThe first start reads every song pack, which can take a little while.")
            },
        )
        Thread({
            val ok = KaraeokeServer.awaitReady(STARTUP_TIMEOUT_MS)
            main.post {
                waiting = false
                if (ok) showWeb() else showFailure()
            }
        }, "karaeoke-wait").start()
    }

    /** serve.py returned. Exit on the stage or Stop in the notification (code 0) closes the app;
     *  anything else stays on screen so the reason can be read. */
    private fun onServerExit(end: KaraeokeServer.State) {
        KaraeokeService.end(this)
        if (end is KaraeokeServer.State.Stopped && end.exitCode == 0) {
            finishAndRemoveTask()
            // Python can only start once per process: end it, so the next launch starts clean.
            main.postDelayed({ Process.killProcess(Process.myPid()) }, 400)
        } else {
            showFailure()
        }
    }

    private fun requestAccess() {
        if (Build.VERSION.SDK_INT >= 30) {
            val screens = listOf(
                Intent(Settings.ACTION_MANAGE_APP_ALL_FILES_ACCESS_PERMISSION, Uri.parse("package:$packageName")),
                Intent(Settings.ACTION_MANAGE_ALL_FILES_ACCESS_PERMISSION),
            )
            for (intent in screens) {
                try {
                    waitingForSettings = true
                    startActivity(intent)
                    return
                } catch (_: ActivityNotFoundException) {
                    waitingForSettings = false
                }
            }
            showPanel(
                "This device has no “All files access” screen",
                "Some TV boxes leave it out. From a computer with adb, run:\n\n" +
                    "adb shell appops set --uid $packageName MANAGE_EXTERNAL_STORAGE allow\n\n" +
                    "then come back and press Try again.",
                "Try again" to { proceed() },
            )
        } else {
            requestPermissions(
                arrayOf(Manifest.permission.READ_EXTERNAL_STORAGE, Manifest.permission.WRITE_EXTERNAL_STORAGE),
                REQ_STORAGE,
            )
        }
    }

    // ---- screens --------------------------------------------------------------------------

    private fun showAccessScreen() = showPanel(
        "Ka-Rae-oke needs file access",
        "Your songs live in a folder named “${DataFolder.NAME}” on this device. " +
            "Ka-Rae-oke reads the song packs and soundfont from it and saves play counts back into it.\n\n" +
            "On the next screen, turn on “Allow access to manage all files” for Ka-Rae-oke.",
        "Grant access" to { requestAccess() },
        "Try again" to { proceed() },
    )

    private fun showNotFound() = showPanel(
        "No “${DataFolder.NAME}” folder found",
        "Copy your Ka-Rae-oke data folder onto this device and name it “${DataFolder.NAME}”. " +
            "It needs soundfont.sf2, song-catalog.json and song_packs/ (MIDI packs alone are about 1.1 GB).\n\n" +
            "Looked in:\n• " + DataFolder.searchedPaths(this).joinToString("\n• "),
        "Look again" to { proceed() },
    )

    private fun showFailure() {
        val detail = when (val s = KaraeokeServer.state) {
            is KaraeokeServer.State.Failed -> s.message
            is KaraeokeServer.State.Stopped -> "The server stopped (exit code ${s.exitCode})."
            else -> "The server did not answer within ${STARTUP_TIMEOUT_MS / 1000} s."
        } + KaraeokeServer.logTail().let { if (it.isBlank()) "" else "\n\nLast lines from the server:\n$it" }
        val heading = "Ka-Rae-oke could not start"
        if (KaraeokeServer.state is KaraeokeServer.State.Starting) {
            showPanel(heading, detail.take(4000), "Wait longer" to { waitForServer() })
        } else {
            // Python starts once per process, so a dead server needs a fresh launch.
            showPanel(heading, detail.take(4000) + "\n\nClose the app and open it again to retry.")
        }
    }

    private fun showWeb() {
        panel.visibility = View.GONE
        web.visibility = View.VISIBLE
        if (web.url == null) web.loadUrl(KaraeokeServer.URL_LOCAL)
        web.requestFocus()
    }

    private fun showPanel(heading: String, text: String, vararg buttons: Pair<String, () -> Unit>) {
        web.visibility = View.GONE
        panel.visibility = View.VISIBLE
        title.text = heading
        body.text = text
        listOf(primary, secondary).forEachIndexed { i, b ->
            val spec = buttons.getOrNull(i)
            b.visibility = if (spec == null) View.GONE else View.VISIBLE
            if (spec != null) {
                b.text = spec.first
                b.setOnClickListener { spec.second() }
            }
        }
        if (buttons.isNotEmpty()) primary.requestFocus()
    }

    private fun goImmersive() {
        if (Build.VERSION.SDK_INT >= 30) {
            window.insetsController?.let {
                it.hide(WindowInsets.Type.systemBars())
                it.systemBarsBehavior = WindowInsetsController.BEHAVIOR_SHOW_TRANSIENT_BARS_BY_SWIPE
            }
        } else {
            @Suppress("DEPRECATION")
            window.decorView.systemUiVisibility = (
                View.SYSTEM_UI_FLAG_IMMERSIVE_STICKY or View.SYSTEM_UI_FLAG_FULLSCREEN or
                    View.SYSTEM_UI_FLAG_HIDE_NAVIGATION or View.SYSTEM_UI_FLAG_LAYOUT_STABLE
                )
        }
    }

    // ---- views ----------------------------------------------------------------------------

    private fun isLocal(uri: Uri?): Boolean = uri?.host == "127.0.0.1" || uri?.host == "localhost"

    private fun buildUi() {
        val root = FrameLayout(this).apply { setBackgroundColor(Color.BLACK) }

        web = WebView(this).apply {
            setBackgroundColor(Color.BLACK)
            visibility = View.GONE
            settings.javaScriptEnabled = true
            settings.domStorageEnabled = true
            settings.mediaPlaybackRequiresUserGesture = false
            webViewClient = object : WebViewClient() {
                override fun shouldOverrideUrlLoading(view: WebView, request: WebResourceRequest): Boolean {
                    if (!request.isForMainFrame || isLocal(request.url)) return false
                    // A link out of the app (none expected) opens in the device's browser.
                    try {
                        startActivity(Intent(Intent.ACTION_VIEW, request.url))
                    } catch (_: ActivityNotFoundException) {
                    }
                    return true
                }
            }
            webChromeClient = object : WebChromeClient() {
                override fun onConsoleMessage(m: ConsoleMessage): Boolean {
                    Log.i("KaraeokeWeb", "${m.messageLevel()} ${m.message()} @${m.sourceId()}:${m.lineNumber()}")
                    return true
                }

                /** The page's mic (pitch guide, scoring, calibration). Only the app's own page, only the mic. */
                override fun onPermissionRequest(request: PermissionRequest) {
                    val mic = PermissionRequest.RESOURCE_AUDIO_CAPTURE
                    if (!isLocal(request.origin) || mic !in request.resources) {
                        request.deny()
                        return
                    }
                    if (checkSelfPermission(Manifest.permission.RECORD_AUDIO) == PackageManager.PERMISSION_GRANTED) {
                        request.grant(arrayOf(mic))
                    } else {
                        pendingMic?.deny()
                        pendingMic = request
                        requestPermissions(arrayOf(Manifest.permission.RECORD_AUDIO), REQ_MIC)
                    }
                }
            }
        }
        root.addView(web, FrameLayout.LayoutParams(FrameLayout.LayoutParams.MATCH_PARENT, FrameLayout.LayoutParams.MATCH_PARENT))

        val pad = dp(32)
        val column = LinearLayout(this).apply {
            orientation = LinearLayout.VERTICAL
            gravity = Gravity.CENTER_HORIZONTAL
            setPadding(pad, pad, pad, pad)
        }
        title = TextView(this).apply {
            setTextColor(Color.WHITE)
            setTextSize(TypedValue.COMPLEX_UNIT_SP, 26f)
            gravity = Gravity.CENTER
        }
        body = TextView(this).apply {
            setTextColor(Color.rgb(0xCC, 0xCC, 0xCC))
            setTextSize(TypedValue.COMPLEX_UNIT_SP, 17f)
            setLineSpacing(0f, 1.25f)
            setPadding(0, dp(16), 0, dp(24))
            setTextIsSelectable(true)
        }
        primary = Button(this)
        secondary = Button(this)
        column.addView(title)
        column.addView(body)
        column.addView(primary)
        column.addView(secondary)
        panel = ScrollView(this).apply {
            isFillViewport = true
            addView(column)
        }
        root.addView(panel, FrameLayout.LayoutParams(FrameLayout.LayoutParams.MATCH_PARENT, FrameLayout.LayoutParams.MATCH_PARENT))
        setContentView(root)
    }

    private fun dp(v: Int): Int = (v * resources.displayMetrics.density).toInt()

    companion object {
        private const val REQ_STORAGE = 1
        private const val REQ_MIC = 2
        private const val REQ_NOTIFY = 3
        private const val STARTUP_TIMEOUT_MS = 180_000L
    }
}
