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

    private val lock = Object()

    fun frame(
        pixels: ByteArray, width: Int, height: Int, fieldX: Int, fieldY: Int,
        border: Int, strip: String,
    ) {
        synchronized(lock) {
            latest = Frame(pixels, width, height, fieldX, fieldY, border, strip)
            seq++
            lock.notifyAll()
        }
    }

    /** Wake the draw thread although no frame came (a control changed). */
    fun poke() {
        synchronized(lock) { lock.notifyAll() }
    }

    /**
     * Wait until a frame newer than [last] is here, someone [poke]s, or
     * [millis] pass. The draw thread sleeps here when it has nothing new to
     * show: the game only pushes a frame that differs from the one before.
     */
    fun await(last: Int, millis: Long) {
        synchronized(lock) {
            if (seq == last && millis > 0) lock.wait(millis)
        }
    }

    fun stats(text: String) {
        stats = text
    }

    /** Whether the screen the game is on has the tune (true until told). */
    @Volatile var musicWanted = true
        private set
    private val musicLock = Object()

    /**
     * The game loop says when the tune starts and stops being wanted, so the
     * music thread can sleep through play instead of asking Python thirty
     * times a second whether there is anything to play.
     */
    fun music(wanted: Boolean) {
        synchronized(musicLock) {
            musicWanted = wanted
            musicLock.notifyAll()
        }
    }

    /** Sleep until the tune is wanted, or [millis] pass. */
    fun awaitMusic(millis: Long) {
        synchronized(musicLock) {
            if (!musicWanted) musicLock.wait(millis)
        }
    }
}
