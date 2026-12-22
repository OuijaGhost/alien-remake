package com.alienremake.poc

/**
 * Where the game loop leaves each finished frame for the draw thread.
 *
 * Python calls [frame] once per frame, from the game loop's own thread, with
 * the renderer's window already in the bitmap's byte order (R, G, B, A). The
 * draw thread reads [latest] when [seq] has moved. So the draw thread never
 * calls Python: it used to ask for a frame on every display refresh, and each
 * of those calls took the interpreter lock from the game loop.
 */
class FrameSink {
    class Frame(
        val pixels: ByteArray, val width: Int, val height: Int,
        val fieldX: Int, val fieldY: Int, val border: Int, val strip: String,
    )

    @Volatile var latest: Frame? = null
        private set
    @Volatile var seq = 0
        private set
    /** The read-out line, refreshed by the game loop about twice a second. */
    @Volatile var stats = ""
        private set

    fun frame(
        pixels: ByteArray, width: Int, height: Int, fieldX: Int, fieldY: Int,
        border: Int, strip: String,
    ) {
        latest = Frame(pixels, width, height, fieldX, fieldY, border, strip)
        seq++
    }

    fun stats(text: String) {
        stats = text
    }
}
