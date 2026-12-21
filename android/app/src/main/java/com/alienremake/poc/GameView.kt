package com.alienremake.poc

import android.content.Context
import android.graphics.Bitmap
import android.graphics.Canvas
import android.graphics.Color
import android.graphics.Paint
import android.graphics.Rect
import android.util.Log
import android.view.MotionEvent
import android.view.SurfaceHolder
import android.view.SurfaceView
import com.chaquo.python.PyObject

/**
 * Shows the newest 320x200 frame from Python, scaled to fit, with a HUD.
 *
 * Python hands over the desktop renderer's own field as RGB, three bytes a
 * pixel, so colours are the desktop's exactly; this view only packs them.
 * The draw thread polls for a new frame every display refresh and counts how
 * many new frames it actually puts on screen per second ("shown").
 *
 * Touch: a finger landing on the picture is a left click there (Python posts
 * it as the desktop's MOUSEBUTTONDOWN; ORIGINAL drops it, as the desktop does).
 * A tap in the margins is FIRE until the on-screen stick and buttons exist.
 */
class GameView(context: Context) : SurfaceView(context), SurfaceHolder.Callback {
    @Volatile var status: String = "Starting..."
    @Volatile private var py: PyObject? = null
    @Volatile private var running = false
    private var thread: Thread? = null

    private val bitmap = Bitmap.createBitmap(WIDTH, HEIGHT, Bitmap.Config.ARGB_8888)
    private val argb = IntArray(WIDTH * HEIGHT)
    private val pixelPaint = Paint().apply { isFilterBitmap = false; isAntiAlias = false }
    private val hudPaint = Paint().apply {
        color = Color.WHITE; textSize = 34f; isAntiAlias = true
        setShadowLayer(4f, 0f, 0f, Color.BLACK)
    }
    private var maxPointers = 0
    // Where the picture is on screen, written by the draw thread.
    @Volatile private var picLeft = 0
    @Volatile private var picTop = 0
    @Volatile private var picScale = 0

    init { holder.addCallback(this) }

    fun attach(module: PyObject) {
        py = module
    }

    override fun surfaceCreated(holder: SurfaceHolder) {
        running = true
        thread = Thread(::drawLoop, "draw").also { it.start() }
    }

    override fun surfaceChanged(holder: SurfaceHolder, format: Int, width: Int, height: Int) {}

    override fun surfaceDestroyed(holder: SurfaceHolder) {
        running = false
        thread?.join()
    }

    private fun drawLoop() {
        var lastSeq = 0
        var border = Color.BLACK
        val shownAt = ArrayDeque<Long>()
        var convertMs = 0.0
        var hud = ""
        var hudAt = 0L
        while (running) {
            val module = py
            if (module != null) {
                val result = module.callAttr("take_frame", lastSeq).asList()
                val seq = result[0].toInt()
                val data = result[1]
                if (data != null && seq != lastSeq) {
                    val t0 = System.nanoTime()
                    val bytes = data.toJava(ByteArray::class.java)
                    var j = 0
                    for (i in argb.indices) {
                        argb[i] = (0xFF shl 24) or
                            ((bytes[j].toInt() and 0xFF) shl 16) or
                            ((bytes[j + 1].toInt() and 0xFF) shl 8) or
                            (bytes[j + 2].toInt() and 0xFF)
                        j += 3
                    }
                    bitmap.setPixels(argb, 0, WIDTH, 0, 0, WIDTH, HEIGHT)
                    border = result[2].toInt()
                    convertMs = convertMs * 0.9 + (System.nanoTime() - t0) / 1e6 * 0.1
                    lastSeq = seq
                    val now = System.nanoTime()
                    shownAt.addLast(now)
                    while (shownAt.size > 1 && now - shownAt.first() > 1_000_000_000L) shownAt.removeFirst()
                }
                val now = System.nanoTime()
                if (now - hudAt > 500_000_000L) {
                    hud = module.callAttr("stats").toString()
                    hudAt = now
                    Log.i("AlienProof", "$hud | shown ${shownAt.size} fps convert %.2f ms pic $picLeft,$picTop x$picScale".format(convertMs))
                }
            }
            val canvas = holder.lockHardwareCanvas() ?: continue
            try {
                canvas.drawColor(border)
                val scale = minOf(canvas.width / WIDTH, canvas.height / HEIGHT).coerceAtLeast(1)
                val w = WIDTH * scale
                val h = HEIGHT * scale
                val left = (canvas.width - w) / 2
                val top = (canvas.height - h) / 2
                if (module != null) canvas.drawBitmap(bitmap, null, Rect(left, top, left + w, top + h), pixelPaint)
                picLeft = left
                picTop = top
                if (scale != picScale) {
                    picScale = scale
                    module?.callAttr("set_touch_geometry", scale, resources.displayMetrics.density)
                }
                canvas.drawText(status, 24f, 44f, hudPaint)
                canvas.drawText(hud, 24f, 86f, hudPaint)
                canvas.drawText(
                    "shown ${shownAt.size} fps  convert %.2f ms  x$scale".format(convertMs),
                    24f, 128f, hudPaint,
                )
            } finally {
                holder.unlockCanvasAndPost(canvas)
            }
        }
    }

    override fun onTouchEvent(event: MotionEvent): Boolean {
        val module = py ?: return true
        when (event.actionMasked) {
            MotionEvent.ACTION_DOWN -> {
                maxPointers = 1
                val scale = picScale
                if (scale > 0) {
                    val fx = (event.x - picLeft) / scale
                    val fy = (event.y - picTop) / scale
                    if (fx >= 0 && fy >= 0 && fx < WIDTH && fy < HEIGHT) {
                        module.callAttr("touch_tap", fx, fy)
                        maxPointers = -1  // consumed: not a margin tap
                    }
                }
            }
            MotionEvent.ACTION_POINTER_DOWN -> maxPointers = maxOf(maxPointers, event.pointerCount)
            MotionEvent.ACTION_UP -> {
                if (maxPointers >= 2) module.callAttr("toggle_stress")
                else if (maxPointers == 1) module.callAttr("tap")
                maxPointers = 0
            }
        }
        return true
    }

    companion object {
        const val WIDTH = 320
        const val HEIGHT = 200
    }
}
