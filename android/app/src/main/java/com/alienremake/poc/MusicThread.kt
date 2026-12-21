package com.alienremake.poc

import android.media.AudioAttributes
import android.media.AudioFormat
import android.media.AudioTrack
import com.chaquo.python.PyObject

/**
 * Plays the title tune as Python emulates it: the game's own 6502 player and
 * the SID model, six jiffies (100 ms) at a time, streamed into an AudioTrack.
 * Nothing is pre-rendered. If Python cannot keep up the track underruns, and
 * the HUD shows the count.
 */
class MusicThread(private val py: PyObject) : Thread("music") {
    @Volatile var paused = false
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
        while (true) {
            if (paused) {
                if (track.playState == AudioTrack.PLAYSTATE_PLAYING) track.pause()
                sleep(50)
                continue
            }
            if (track.playState != AudioTrack.PLAYSTATE_PLAYING) track.play()
            val pcm = py.callAttr("music_chunk", 6).toJava(ByteArray::class.java)
            track.write(pcm, 0, pcm.size)
            underruns = track.underrunCount
            py.callAttr("note_underruns", underruns)
        }
    }
}
