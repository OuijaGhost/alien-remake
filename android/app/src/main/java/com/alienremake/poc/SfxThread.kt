package com.alienremake.poc

import android.media.AudioAttributes
import android.media.AudioFormat
import android.media.AudioTrack
import com.chaquo.python.PyObject

/**
 * Plays the game's sound effects: Python's `sfx_chunk` is the desktop's own
 * effect code mixed in numpy (`render/pglite_mixer.py`), 20 ms at a time.
 *
 * Its own track, beside the title tune's, so Android mixes the two and the
 * effects keep a small buffer: an effect is heard within the buffer's length
 * of the frame that raised it. Silence is written while nothing sounds so the
 * track never has to restart.
 */
class SfxThread(private val py: PyObject) : Thread("sfx") {
    @Volatile var paused = false
    /** Cleared when the activity is destroyed: the thread ends and frees its track. */
    @Volatile var running = true

    override fun run() {
        val rate = py.callAttr("sfx_rate").toInt()
        val minBuf = AudioTrack.getMinBufferSize(
            rate, AudioFormat.CHANNEL_OUT_MONO, AudioFormat.ENCODING_PCM_16BIT,
        )
        val chunkFrames = rate / 50
        val track = AudioTrack.Builder()
            .setAudioAttributes(
                AudioAttributes.Builder()
                    .setUsage(AudioAttributes.USAGE_GAME)
                    .setContentType(AudioAttributes.CONTENT_TYPE_SONIFICATION)
                    .build(),
            )
            .setAudioFormat(
                AudioFormat.Builder()
                    .setSampleRate(rate)
                    .setEncoding(AudioFormat.ENCODING_PCM_16BIT)
                    .setChannelMask(AudioFormat.CHANNEL_OUT_MONO)
                    .build(),
            )
            // Small: three chunks, or the device's minimum if that is larger.
            .setBufferSizeInBytes(maxOf(minBuf, chunkFrames * 2 * 3))
            .setPerformanceMode(AudioTrack.PERFORMANCE_MODE_LOW_LATENCY)
            .setTransferMode(AudioTrack.MODE_STREAM)
            .build()
        android.util.Log.i("AlienProof", "sfx track: rate $rate buffer ${track.bufferSizeInFrames} frames")
        while (running) {
            if (paused) {
                if (track.playState == AudioTrack.PLAYSTATE_PLAYING) track.pause()
                sleep(50)
                continue
            }
            val chunk = py.callAttr("sfx_chunk", chunkFrames)
            if (chunk == null) {      // the game has not opened its mixer yet
                sleep(50)
                continue
            }
            if (track.playState != AudioTrack.PLAYSTATE_PLAYING) track.play()
            val pcm = chunk.toJava(ByteArray::class.java)
            track.write(pcm, 0, pcm.size)
            py.callAttr("note_sfx_underruns", track.underrunCount)
        }
        track.release()
    }
}
