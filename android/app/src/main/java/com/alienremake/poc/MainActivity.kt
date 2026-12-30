package com.alienremake.poc

import android.app.Activity
import android.content.BroadcastReceiver
import android.content.Context
import android.content.Intent
import android.content.IntentFilter
import android.content.pm.ApplicationInfo
import android.os.Bundle
import android.util.Log
import android.view.View
import android.view.WindowInsets
import android.view.WindowInsetsController
import com.chaquo.python.Python
import com.chaquo.python.android.AndroidPlatform
import java.io.File

/**
 * Finds the player's disk image, starts the Python game loop, shows [GameView].
 *
 * The disk is never bundled: a `.nib` already copied into the app's external
 * files folder is used as is (handy for `adb push`); otherwise the system file
 * picker asks for one and it is copied into private storage once.
 */
class MainActivity : Activity() {
    private lateinit var view: GameView
    private var music: MusicThread? = null
    private var sfx: SfxThread? = null
    private var testInput: BroadcastReceiver? = null
    private var py: com.chaquo.python.PyObject? = null
    private var inFront = false

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        if (!Python.isStarted()) Python.start(AndroidPlatform(this))
        view = GameView(this)
        // The frame-rate and audio read-out is a development aid.
        view.showHud = applicationInfo.flags and ApplicationInfo.FLAG_DEBUGGABLE != 0
        setContentView(view)
        // A game is watched, not touched, for long stretches (the title, the
        // Alien's turns): the screen must not time out under it.
        window.addFlags(android.view.WindowManager.LayoutParams.FLAG_KEEP_SCREEN_ON)
        goImmersive()
        registerSystemBack()
        val nib = findNib()
        if (nib != null) boot(nib) else pickNib()
    }

    private fun goImmersive() {
        if (android.os.Build.VERSION.SDK_INT >= 30) {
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

    private fun findNib(): File? {
        val private = File(filesDir, "disk.nib")
        if (private.exists()) return private
        return getExternalFilesDir(null)?.listFiles()?.firstOrNull {
            it.name.endsWith(".nib", ignoreCase = true)
        }
    }

    private fun pickNib() {
        view.status = "Choose your Alien .nib disk image"
        val intent = Intent(Intent.ACTION_OPEN_DOCUMENT).apply {
            addCategory(Intent.CATEGORY_OPENABLE)
            type = "*/*"
        }
        startActivityForResult(intent, PICK_NIB)
    }

    @Deprecated("Deprecated in Java")
    override fun onActivityResult(requestCode: Int, resultCode: Int, data: Intent?) {
        super.onActivityResult(requestCode, resultCode, data)
        val uri = data?.data
        if (requestCode != PICK_NIB || resultCode != RESULT_OK || uri == null) {
            view.status = "No disk chosen. Restart the app to choose one."
            return
        }
        val dest = File(filesDir, "disk.nib")
        contentResolver.openInputStream(uri)?.use { input ->
            dest.outputStream().use { input.copyTo(it) }
        }
        boot(dest)
    }

    private fun boot(nib: File) {
        view.status = "Decoding disk..."
        Thread {
            try {
                val py = Python.getInstance().getModule("alien_android")
                // Debug builds only: `am start ... --ei trace SEED --es profile NAME`
                // starts a seeded session on that preset and records every pass
                // to files/out/trace.jsonl for the desktop to replay (box P5).
                val debug = applicationInfo.flags and ApplicationInfo.FLAG_DEBUGGABLE != 0
                val seed = if (debug) intent.getIntExtra("trace", -1) else -1
                val profile = if (debug) intent.getStringExtra("profile") ?: "" else ""
                // The effects are mixed in Kotlin (SfxMixer); a debug build first
                // has Python check a second mixer against its own, byte for byte.
                // Frames are pushed by the game loop. `--ez pull true` (debug)
                // goes back to the draw thread asking Python for each one,
                // to measure the two against each other on one build.
                val frames = if (debug && intent.getBooleanExtra("pull", false)) null else FrameSink()
                val report = py.callAttr(
                    "start", filesDir.absolutePath, nib.absolutePath, seed, profile,
                    SfxMixer.live, if (debug) SfxMixer() else null,
                    frames,
                ).toString()
                Log.i("AlienProof", "start: $report")
                runOnUiThread {
                    this.py = py
                    // A game parked by an earlier activity of this process
                    // starts again once this one is in front.
                    if (inFront) py.callAttr("unpause")
                    registerTestInput(py)
                    view.status = report
                    view.sink = frames
                    view.attach(py)
                    music = MusicThread(py, frames).also { it.start() }
                    sfx = SfxThread(SfxMixer.live, py.callAttr("sfx_rate").toInt()).also { it.start() }
                }
            } catch (e: Throwable) {
                runOnUiThread { view.status = "Start failed: ${e.message}" }
            }
        }.start()
    }

    /**
     * Test hook, debug builds only: send a game input by name, e.g.
     * `adb shell am broadcast -a com.alienremake.poc.INPUT --es event FIRE`;
     * `--es profile original` switches every option to a preset first.
     * It joins the same queue as a touch. Logged with the screen it reached.
     */
    private fun registerTestInput(py: com.chaquo.python.PyObject) {
        if (applicationInfo.flags and ApplicationInfo.FLAG_DEBUGGABLE == 0) return
        val receiver = object : BroadcastReceiver() {
            override fun onReceive(context: Context, intent: Intent) {
                intent.getStringExtra("profile")?.let {
                    Log.i("AlienProof", "profile $it -> ${py.callAttr("profile", it)}")
                }
                if (intent.getBooleanExtra("digest", false)) {
                    Log.i("AlienProof", "digest ${py.callAttr("state_digest")}")
                }
                intent.getStringExtra("option")?.let {
                    // `--es option crt=subtle`
                    val (key, value) = it.split("=", limit = 2)
                    Log.i("AlienProof", "option ${py.callAttr("option", key, value)}")
                }
                if (intent.hasExtra("sfxstress")) {
                    Log.i("AlienProof", "sfxstress ${py.callAttr("sfx_stress", intent.getBooleanExtra("sfxstress", false))}")
                }
                if (intent.getBooleanExtra("crtbench", false)) {
                    // Off the UI thread: it takes a few seconds.
                    Thread {
                        val scale = minOf(view.width / GameView.WIDTH, view.height / GameView.HEIGHT)
                        Log.i("AlienProof", "crtbench ${py.callAttr("crt_bench", view.width, view.height, scale)}")
                    }.start()
                }
                if (intent.getBooleanExtra("drawprof", false)) {
                    // Where the draw's time goes on this device (a few seconds).
                    Thread {
                        py.callAttr("draw_profile").toString().lines().forEach {
                            Log.i("AlienProf", it)
                        }
                    }.start()
                }
                val name = intent.getStringExtra("event") ?: return
                val ok = py.callAttr("send", name).toBoolean()
                Log.i("AlienProof", "input $name ${if (ok) "sent" else "UNKNOWN"} on ${py.callAttr("screen")}")
            }
        }
        val filter = IntentFilter(ACTION_INPUT)
        if (android.os.Build.VERSION.SDK_INT >= 33) {
            registerReceiver(receiver, filter, Context.RECEIVER_EXPORTED)
        } else {
            @Suppress("UnspecifiedRegisterReceiverFlag")
            registerReceiver(receiver, filter)
        }
        testInput = receiver
    }

    override fun onDestroy() {
        testInput?.let { unregisterReceiver(it) }
        music?.running = false
        sfx?.running = false
        super.onDestroy()
    }

    override fun onResume() {
        super.onResume()
        inFront = true
        goImmersive()
        py?.callAttr("unpause")
        music?.paused = false
        sfx?.paused = false
    }

    /**
     * Leaving the foreground (home, the screen turning off, another app):
     * the game stops where it is and is saved before this returns, because
     * Android may kill a background app without telling it.
     */
    override fun onPause() {
        super.onPause()
        inFront = false
        music?.paused = true
        sfx?.paused = true
        py?.let { Log.i("AlienProof", "paused ${it.callAttr("pause")}") }
    }

    /**
     * The system back gesture is the on-screen BACK: the desktop's Escape.
     * It backs out of the panel in play and returns to the menu elsewhere; it
     * never closes the game (the desktop's Escape never does either), so a
     * stray swipe cannot lose one. Home leaves the app, which saves it.
     */
    private fun systemBack() {
        py?.callAttr("touch_back")
    }

    private fun registerSystemBack() {
        if (android.os.Build.VERSION.SDK_INT >= 33) {
            onBackInvokedDispatcher.registerOnBackInvokedCallback(
                android.window.OnBackInvokedDispatcher.PRIORITY_DEFAULT,
            ) { systemBack() }
        }
    }

    @Deprecated("Deprecated in Java")
    override fun onBackPressed() {   // before Android 13
        systemBack()
    }

    companion object {
        private const val PICK_NIB = 1
        const val ACTION_INPUT = "com.alienremake.poc.INPUT"
    }
}
