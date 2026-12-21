package com.alienremake.poc

import android.app.Activity
import android.content.Intent
import android.os.Bundle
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

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        if (!Python.isStarted()) Python.start(AndroidPlatform(this))
        view = GameView(this)
        setContentView(view)
        goImmersive()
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
                val report = py.callAttr("start", filesDir.absolutePath, nib.absolutePath).toString()
                // Measuring aid: `adb shell am start --ez stress true ...` (adb cannot two-finger tap).
                if (intent.getBooleanExtra("stress", false)) py.callAttr("toggle_stress")
                runOnUiThread {
                    view.status = report
                    view.attach(py)
                    music = MusicThread(py).also { it.start() }
                }
            } catch (e: Throwable) {
                runOnUiThread { view.status = "Start failed: ${e.message}" }
            }
        }.start()
    }

    override fun onResume() {
        super.onResume()
        goImmersive()
        music?.paused = false
    }

    override fun onPause() {
        super.onPause()
        music?.paused = true
    }

    companion object {
        private const val PICK_NIB = 1
    }
}
