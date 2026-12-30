package com.alienremake.poc

import android.media.AudioAttributes
import android.media.AudioFormat
import android.media.AudioTrack
import com.chaquo.python.PyObject

/**
 * Plays the title tune six jiffies (100 ms) at a time from Python's
 * `music_chunk`: the game's own player emulated live on the first launch,
 * then the loop cut it cached. `null` means the screen has no music: the
 * track is stopped and its buffer dropped at once, as the desktop stops.
 */
class MusicThread(
    private val py: PyObject,
    /** Null on the debug pull path: the thread then polls, as it used to. */
    private val sink: FrameSink? = null,
) : Thread("music") {
    @Volatile var paused = false
    /** Cleared when the activity is destroyed: the thread ends and frees its track. */
    @Volatile var running = true
    @Volatile var underruns = 0

    override fun run() {
        val rate = py.callAttr("music_rate").toInt()
        val minBuf = AudioTrack.getMinBufferSize(
            rate, AudioFormat.CHANNEL_OUT_MONO, AudioFormat.ENCODING_PCM_16BIT,
        )
        val track = AudioTrack.Builder()
            .setAudioAttributes(
                AudioAttributes.Builder()
                    .setUsage(AudioAttributes.USAGE_GAME)
                    .setContentType(AudioAttributes.CONTENT_TYPE_MUSIC)
                    .build(),
            )
            .setAudioFormat(
                AudioFormat.Builder()
                    .setSampleRate(rate)
                    .setEncoding(AudioFormat.ENCODING_PCM_16BIT)
                    .setChannelMask(AudioFormat.CHANNEL_OUT_MONO)
                    .build(),
            )
            // Half a second of headroom: enough to ride out a GC or a busy frame.
            .setBufferSizeInBytes(maxOf(minBuf, rate))
            .setTransferMode(AudioTrack.MODE_STREAM)
            .build()
        track.play()
        while (running) {
            if (paused) {
                if (track.playState == AudioTrack.PLAYSTATE_PLAYING) track.pause()
                sleep(50)
                continue
            }
            val chunk = py.callAttr("music_chunk", 6)
            if (chunk == null) {
                if (track.playState == AudioTrack.PLAYSTATE_PLAYING) {
                    track.pause()
                    track.flush()
                }
                // Nothing to play on this screen. The game loop says when
                // that changes; the timeout only bounds a missed wake-up.
                // (Told the tune is wanted but given none: the two disagree for
                // a frame at a change of screen, so ask again shortly.)
                if (sink == null || sink.musicWanted) sleep(30) else sink.awaitMusic(500)
                continue
            }
            if (track.playState != AudioTrack.PLAYSTATE_PLAYING) track.play()
            val pcm = chunk.toJava(ByteArray::class.java)
            track.write(pcm, 0, pcm.size)
            underruns = track.underrunCount
            py.callAttr("note_underruns", underruns)
        }
        track.release()
    }
}
