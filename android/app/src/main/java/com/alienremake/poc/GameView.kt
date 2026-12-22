package com.alienremake.poc

import android.content.Context
import android.graphics.Bitmap
import android.graphics.Canvas
import android.graphics.Color
import android.graphics.Paint
import android.graphics.Rect
import android.graphics.RectF
import android.util.Log
import android.view.MotionEvent
import android.view.SurfaceHolder
import android.view.SurfaceView
import com.chaquo.python.PyObject
import java.nio.ByteBuffer
import kotlin.math.abs
import kotlin.math.hypot

/**
 * Shows the newest 320x200 frame from Python, scaled to fit, with the touch
 * controls in the margins beside it (never over the picture).
 *
 * Python hands over the desktop renderer's own window as RGB, three bytes a
 * pixel: the whole screen at C64 resolution (border, field, and the CRT look
 * when the options screen has it on), so what is shown is the desktop's
 * picture exactly; this view only packs it and scales it by a whole number.
 * The draw thread polls for a new frame every display refresh and counts how
 * many new frames it actually puts on screen per second ("shown").
 *
 * Touch (docs/ANDROID_INPUT.md, DEC-048). Nothing here decides what a touch
 * means; each is handed to Python, which posts the event a desktop player
 * would have produced:
 *  - a finger landing on the picture: a left click there (UPDATED only; the
 *    desktop drops it under ORIGINAL);
 *  - left margin: the stick, 8 ways, held = the desktop's joystick repeat;
 *  - right margin: FIRE (Space), BACK (Escape), and a strip of the keys the
 *    current screen reads, labelled in the game's own charset.
 */
class GameView(context: Context) : SurfaceView(context), SurfaceHolder.Callback {
    @Volatile var status: String = "Starting..."
    @Volatile var showHud: Boolean = true
    @Volatile private var py: PyObject? = null
    /** Frames pushed by the game loop; null = ask Python for them (the old way). */
    @Volatile var sink: FrameSink? = null
    @Volatile private var running = false
    private var thread: Thread? = null

    // The newest frame, and where the 320x200 field sits inside it.
    private var bitmap = Bitmap.createBitmap(WIDTH, HEIGHT, Bitmap.Config.ARGB_8888)
    private var argb = IntArray(WIDTH * HEIGHT)
    private var frameW = WIDTH
    private var frameH = HEIGHT
    private var fieldX = 0
    private var fieldY = 0
    private val pixelPaint = Paint().apply { isFilterBitmap = false; isAntiAlias = false }
    private val hudPaint = Paint().apply {
        color = Color.WHITE; textSize = 34f; isAntiAlias = true
        setShadowLayer(4f, 0f, 0f, Color.BLACK)
    }
    private val linePaint = Paint().apply { style = Paint.Style.STROKE; isAntiAlias = true }
    private val fillPaint = Paint().apply { style = Paint.Style.FILL; isAntiAlias = true }
    private val labelPaint = Paint().apply { isFilterBitmap = false; isAntiAlias = false }
    private val labels = HashMap<String, Bitmap?>()

    /** Where everything is on screen; rebuilt by the draw thread on a size change. */
    private class Layout(
        val left: Int, val top: Int, val scale: Int,
        val stickX: Float, val stickY: Float, val stickR: Float,
        val fireX: Float, val fireY: Float, val fireR: Float,
        val backX: Float, val backY: Float, val backR: Float,
        val stripLeft: Float, val stripTop: Float, val cell: Float,
    ) {
        fun stripCell(i: Int) = RectF(
            stripLeft + (i % STRIP_COLS) * cell, stripTop + (i / STRIP_COLS) * cell,
            stripLeft + (i % STRIP_COLS + 1) * cell, stripTop + (i / STRIP_COLS + 1) * cell,
        )
    }

    @Volatile private var layout: Layout? = null
    @Volatile private var strip: String = ""
    private var layoutW = 0
    private var layoutH = 0
    private var geometrySent = false

    // Touch state (UI thread), read by the draw thread for feedback only.
    @Volatile private var stickPointer = -1
    @Volatile private var stickDx = 0
    @Volatile private var stickDy = 0
    @Volatile private var knobX = 0f
    @Volatile private var knobY = 0f
    @Volatile private var pressedUntil = 0L
    @Volatile private var pressedWhat = ""
    /** The controls changed (or the surface is new): draw even with no new frame. */
    @Volatile private var dirty = true

    private fun redraw() {
        dirty = true
        sink?.poke()
    }

    init { holder.addCallback(this) }

    fun attach(module: PyObject) {
        py = module
    }

    override fun surfaceCreated(holder: SurfaceHolder) {
        running = true
        dirty = true
        thread = Thread(::drawLoop, "draw").also { it.start() }
    }

    override fun surfaceChanged(holder: SurfaceHolder, format: Int, width: Int, height: Int) {
        redraw()
    }

    override fun surfaceDestroyed(holder: SurfaceHolder) {
        running = false
        sink?.poke()
        thread?.join()
    }

    private fun makeLayout(w: Int, h: Int, module: PyObject?): Layout {
        val density = resources.displayMetrics.density
        // The largest whole scale that still leaves room for the controls.
        val minMargin = (MIN_MARGIN_DP * density).toInt()
        var scale = minOf(w / WIDTH, h / HEIGHT).coerceAtLeast(1)
        while (scale > 1 && (w - WIDTH * scale) / 2 < minMargin) scale--
        val left = (w - WIDTH * scale) / 2
        val top = (h - HEIGHT * scale) / 2
        val m = left.toFloat()
        val right = (left + WIDTH * scale).toFloat()
        val cell = m / STRIP_COLS
        val made = Layout(
            left, top, scale,
            stickX = m / 2, stickY = h * 0.62f, stickR = minOf(m * 0.42f, h * 0.30f),
            fireX = right + m / 2, fireY = h * 0.47f, fireR = minOf(m * 0.34f, h * 0.16f),
            backX = right + m / 2, backY = h * 0.15f, backR = minOf(m * 0.22f, h * 0.10f),
            stripLeft = right, stripTop = h - 2 * cell - h * 0.02f, cell = cell,
        )
        geometrySent = false
        Log.i("AlienProof", "layout pic ${made.left},${made.top} x${made.scale} " +
            "stick ${made.stickX.toInt()},${made.stickY.toInt()} r${made.stickR.toInt()} " +
            "fire ${made.fireX.toInt()},${made.fireY.toInt()} " +
            "back ${made.backX.toInt()},${made.backY.toInt()} " +
            "strip ${made.stripLeft.toInt()},${made.stripTop.toInt()} cell ${made.cell.toInt()}")
        return made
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
            val pushed = sink
            if (module != null && pushed != null) {
                // Nothing new to show: sleep until there is. The game pushes
                // only frames that differ, so a still picture costs no
                // redraws; a touched control, a flash ending and the
                // read-out (twice a second) wake it too.
                if (pushed.seq == lastSeq && !dirty) {
                    val flashLeft = (pressedUntil - System.nanoTime()) / 1_000_000L
                    pushed.await(lastSeq, if (flashLeft > 0) flashLeft + 1 else 250L)
                }
                dirty = false
                // The game loop left the frame here: no call into Python.
                val seq = pushed.seq
                val f = pushed.latest
                if (f != null && seq != lastSeq) {
                    val t0 = System.nanoTime()
                    if (f.width != frameW || f.height != frameH) {
                        frameW = f.width
                        frameH = f.height
                        bitmap = Bitmap.createBitmap(frameW, frameH, Bitmap.Config.ARGB_8888)
                    }
                    // Already R, G, B, A, the bitmap's own layout: one copy.
                    bitmap.copyPixelsFromBuffer(java.nio.ByteBuffer.wrap(f.pixels))
                    fieldX = f.fieldX
                    fieldY = f.fieldY
                    border = f.border
                    strip = f.strip
                    convertMs = convertMs * 0.9 + (System.nanoTime() - t0) / 1e6 * 0.1
                    lastSeq = seq
                    val now = System.nanoTime()
                    shownAt.addLast(now)
                    while (shownAt.size > 1 && now - shownAt.first() > 1_000_000_000L) shownAt.removeFirst()
                }
                val now = System.nanoTime()
                if (now - hudAt > 500_000_000L) {
                    hud = pushed.stats
                    hudAt = now
                    Log.i("AlienProof", "$hud | shown ${shownAt.size} fps convert %.2f ms strip [$strip] sfx plays ${SfxMixer.live.plays} u${SfxMixer.live.underruns}".format(convertMs))
                }
            } else if (module != null) {
                val result = module.callAttr("take_frame", lastSeq).asList()
                val seq = result[0].toInt()
                val data = result[1]
                strip = result[3].toString()
                if (data != null && seq != lastSeq) {
                    val t0 = System.nanoTime()
                    val bytes = data.toJava(ByteArray::class.java)
                    val w = result[4].toInt()
                    val h = result[5].toInt()
                    if (w != frameW || h != frameH) {
                        frameW = w
                        frameH = h
                        argb = IntArray(w * h)
                        bitmap = Bitmap.createBitmap(w, h, Bitmap.Config.ARGB_8888)
                    }
                    fieldX = result[6].toInt()
                    fieldY = result[7].toInt()
                    var j = 0
                    for (i in argb.indices) {
                        argb[i] = (0xFF shl 24) or
                            ((bytes[j].toInt() and 0xFF) shl 16) or
                            ((bytes[j + 1].toInt() and 0xFF) shl 8) or
                            (bytes[j + 2].toInt() and 0xFF)
                        j += 3
                    }
                    bitmap.setPixels(argb, 0, frameW, 0, 0, frameW, frameH)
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
                    Log.i("AlienProof", "$hud | shown ${shownAt.size} fps convert %.2f ms strip [$strip] sfx plays ${SfxMixer.live.plays} u${SfxMixer.live.underruns}".format(convertMs))
                }
            }
            val canvas = holder.lockHardwareCanvas() ?: continue
            try {
                if (layout == null || canvas.width != layoutW || canvas.height != layoutH) {
                    layoutW = canvas.width
                    layoutH = canvas.height
                    layout = makeLayout(layoutW, layoutH, module)
                }
                val lay = layout!!
                if (module != null && !geometrySent) {
                    // Python may attach after the first layout.
                    module.callAttr(
                        "set_touch_geometry", lay.scale, resources.displayMetrics.density,
                        layoutW, layoutH,
                    )
                    geometrySent = true
                }
                canvas.drawColor(border)
                if (module != null) {
                    // Placed so the field lands on the picture's place; the
                    // rest of the frame is the border around it.
                    val l = lay.left - fieldX * lay.scale
                    val t = lay.top - fieldY * lay.scale
                    canvas.drawBitmap(
                        bitmap, null,
                        Rect(l, t, l + frameW * lay.scale, t + frameH * lay.scale), pixelPaint,
                    )
                    drawControls(canvas, lay, border, module)
                }
                if (!showHud && hud.startsWith("Traceback")) {
                    // The game loop stopped. Say so even where the read-out is
                    // hidden: a frozen picture with no word is worse.
                    canvas.drawText("The game stopped: " + hud.trim().lines().last(), 24f, 44f, hudPaint)
                }
                if (showHud) {
                    canvas.drawText(status, 24f, 44f, hudPaint)
                    canvas.drawText(hud, 24f, 86f, hudPaint)
                    canvas.drawText(
                        "shown ${shownAt.size} fps  convert %.2f ms  x${lay.scale}".format(convertMs),
                        24f, 128f, hudPaint,
                    )
                }
            } finally {
                holder.unlockCanvasAndPost(canvas)
            }
        }
    }

    /** The label in the game's charset, as an alpha mask; null if it has none. */
    private fun label(text: String, module: PyObject): Bitmap? {
        if (labels.containsKey(text)) return labels[text]
        val got = module.callAttr("label", text)
        val made = if (got == null) null else {
            val parts = got.asList()
            val bw = parts[0].toInt()
            val bh = parts[1].toInt()
            Bitmap.createBitmap(bw, bh, Bitmap.Config.ALPHA_8).also {
                it.copyPixelsFromBuffer(ByteBuffer.wrap(parts[2].toJava(ByteArray::class.java)))
            }
        }
        labels[text] = made
        return made
    }

    private fun drawLabel(canvas: Canvas, text: String, cx: Float, cy: Float, maxW: Float, module: PyObject) {
        val mask = label(text, module)
        if (mask == null) {
            canvas.drawText(text, cx - hudPaint.measureText(text) / 2, cy + 12f, hudPaint)
            return
        }
        // Whole-number scale, as the picture: hard pixels.
        val k = (maxW / mask.width).toInt().coerceAtLeast(1)
        val bw = mask.width * k
        val bh = mask.height * k
        val l = (cx - bw / 2).toInt()
        val t = (cy - bh / 2).toInt()
        canvas.drawBitmap(mask, null, Rect(l, t, l + bw, t + bh), labelPaint)
    }

    private fun drawControls(canvas: Canvas, lay: Layout, border: Int, module: PyObject) {
        // One ink for every control: black on a light border, white on a dark one.
        val lum = 0.299 * Color.red(border) + 0.587 * Color.green(border) + 0.114 * Color.blue(border)
        val ink = if (lum > 140) Color.BLACK else Color.WHITE
        val stroke = (resources.displayMetrics.density * 2f)
        linePaint.color = ink; linePaint.strokeWidth = stroke
        labelPaint.color = ink
        fillPaint.color = ink
        val pressed = if (System.nanoTime() < pressedUntil) pressedWhat else ""

        // Stick: the base, and the knob where the finger holds it.
        linePaint.alpha = 150
        canvas.drawCircle(lay.stickX, lay.stickY, lay.stickR, linePaint)
        val held = stickPointer >= 0
        fillPaint.alpha = if (held) 150 else 70
        canvas.drawCircle(
            if (held) knobX else lay.stickX, if (held) knobY else lay.stickY,
            lay.stickR * 0.38f, fillPaint,
        )

        // FIRE and BACK.
        for (b in listOf(
            Button("fire", lay.fireX, lay.fireY, lay.fireR),
            Button("back", lay.backX, lay.backY, lay.backR),
        )) {
            if (pressed == b.name) { fillPaint.alpha = 90; canvas.drawCircle(b.x, b.y, b.r, fillPaint) }
            linePaint.alpha = 200
            canvas.drawCircle(b.x, b.y, b.r, linePaint)
            drawLabel(canvas, b.name, b.x, b.y, b.r * 1.5f, module)
        }

        // The key strip: only the keys this screen reads.
        val keys = strip
        for (i in keys.indices) {
            val cell = lay.stripCell(i)
            val inset = lay.cell * 0.08f
            cell.inset(inset, inset)
            val name = keys[i].toString()
            if (pressed == name) { fillPaint.alpha = 90; canvas.drawRect(cell, fillPaint) }
            linePaint.alpha = 200
            canvas.drawRect(cell, linePaint)
            drawLabel(canvas, name, cell.centerX(), cell.centerY(), cell.width() * 0.6f, module)
        }
    }

    private class Button(val name: String, val x: Float, val y: Float, val r: Float)

    private fun flash(what: String) {
        pressedWhat = what
        pressedUntil = System.nanoTime() + 150_000_000L
        redraw()
    }

    /** The stick's direction from where the finger is: 8 ways, with a dead centre. */
    private fun moveStick(lay: Layout, x: Float, y: Float, module: PyObject) {
        val vx = x - lay.stickX
        val vy = y - lay.stickY
        val d = hypot(vx, vy)
        val reach = minOf(d, lay.stickR)
        knobX = if (d > 0) lay.stickX + vx / d * reach else lay.stickX
        knobY = if (d > 0) lay.stickY + vy / d * reach else lay.stickY
        var dx = 0
        var dy = 0
        if (d > lay.stickR * STICK_DEAD) {
            // 45-degree sectors: an axis counts once it is past sin(22.5 deg) of the push.
            if (abs(vx) > d * 0.3827f) dx = if (vx > 0) 1 else -1
            if (abs(vy) > d * 0.3827f) dy = if (vy > 0) 1 else -1
        }
        if (dx != stickDx || dy != stickDy) {
            stickDx = dx
            stickDy = dy
            module.callAttr("touch_stick", dx, dy)
        }
        redraw()        // the knob follows the finger
    }

    private fun pointerDown(lay: Layout, id: Int, x: Float, y: Float, module: PyObject) {
        val fx = (x - lay.left) / lay.scale
        val fy = (y - lay.top) / lay.scale
        if (fx >= 0 && fy >= 0 && fx < WIDTH && fy < HEIGHT) {
            module.callAttr("touch_tap", fx, fy)
            return
        }
        if (x < lay.left) {
            if (stickPointer < 0) {
                stickPointer = id
                moveStick(lay, x, y, module)
            }
            return
        }
        if (hypot(x - lay.fireX, y - lay.fireY) <= lay.fireR * 1.15f) {
            flash("fire"); module.callAttr("touch_fire"); return
        }
        if (hypot(x - lay.backX, y - lay.backY) <= lay.backR * 1.25f) {
            flash("back"); module.callAttr("touch_back"); return
        }
        val keys = strip
        for (i in keys.indices) {
            if (lay.stripCell(i).contains(x, y)) {
                val name = keys[i].toString()
                flash(name); module.callAttr("touch_key", name); return
            }
        }
    }

    private fun releaseStick(module: PyObject) {
        stickPointer = -1
        redraw()
        if (stickDx != 0 || stickDy != 0) {
            stickDx = 0
            stickDy = 0
            module.callAttr("touch_stick", 0, 0)
        }
    }

    override fun onTouchEvent(event: MotionEvent): Boolean {
        val module = py ?: return true
        val lay = layout ?: return true
        when (event.actionMasked) {
            MotionEvent.ACTION_DOWN, MotionEvent.ACTION_POINTER_DOWN -> {
                val i = event.actionIndex
                pointerDown(lay, event.getPointerId(i), event.getX(i), event.getY(i), module)
            }
            MotionEvent.ACTION_MOVE -> {
                val i = if (stickPointer >= 0) event.findPointerIndex(stickPointer) else -1
                if (i >= 0) moveStick(lay, event.getX(i), event.getY(i), module)
            }
            MotionEvent.ACTION_UP, MotionEvent.ACTION_POINTER_UP -> {
                if (event.getPointerId(event.actionIndex) == stickPointer) releaseStick(module)
            }
            MotionEvent.ACTION_CANCEL -> releaseStick(module)
        }
        return true
    }

    companion object {
        const val WIDTH = 320
        const val HEIGHT = 200
        /** Keys per row of the strip. */
        const val STRIP_COLS = 3
        /** The least room each side of the picture for the controls, in dp. */
        const val MIN_MARGIN_DP = 96
        /** How far from the centre, as a share of the stick's radius, a push starts. */
        const val STICK_DEAD = 0.30f
    }
}
