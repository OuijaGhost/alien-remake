package com.alienremake.poc

/**
 * Mixes the game's sound effects, natively, off the Python interpreter.
 *
 * Python's `render/pglite_mixer.py` is the game's `pygame.mixer`; on the phone
 * it hands the mixing here (its "sink") so the audio thread never needs the
 * interpreter lock the game loop runs under. Python says which clip starts on
 * which of the eight channels and which channel stops; this class holds the
 * clips and adds them up with the same arithmetic as the numpy mixer, which
 * is SDL's: each voice scaled by `volume / 128` truncated toward zero, the
 * sum clipped to 16 bits. `sfx_selftest` (Python) checks the two mixers give
 * the same bytes on this device at every launch of a debug build.
 */
class SfxMixer {
    private class Voice {
        var pcm: ShortArray? = null
        var pos = 0
        var loops = 0
        var volume = MAX_VOLUME
    }

    private val sounds = HashMap<Int, ShortArray>()
    private val voices = Array(CHANNELS) { Voice() }
    @Volatile var underruns = 0
    @Volatile var plays = 0

    /** A clip's samples: little-endian 16-bit, mono (the mixer's own layout). */
    @Synchronized
    fun load(soundId: Int, pcm: ByteArray, channels: Int) {
        require(channels == 1) { "the effects mixer is mono" }
        val out = ShortArray(pcm.size / 2)
        for (i in out.indices) {
            out[i] = ((pcm[2 * i].toInt() and 0xFF) or (pcm[2 * i + 1].toInt() shl 8)).toShort()
        }
        sounds[soundId] = out
    }

    @Synchronized
    fun play(channel: Int, soundId: Int, loops: Int, volume: Int) {
        val v = voices[channel]
        v.pcm = sounds[soundId]
        v.pos = 0
        v.loops = loops
        v.volume = volume
        plays++
    }

    @Synchronized
    fun stop(channel: Int) {
        voices[channel].pcm = null
    }

    /** The next `out.size` frames of the mix. Returns whether anything sounded. */
    @Synchronized
    fun mix(out: ShortArray): Boolean {
        var live = false
        for (v in voices) if (v.pcm != null) live = true
        if (!live) {
            out.fill(0)
            return false
        }
        val acc = IntArray(out.size)
        for (v in voices) {
            val pcm = v.pcm ?: continue
            if (pcm.isEmpty()) { v.pcm = null; continue }
            var filled = 0
            while (filled < out.size) {
                val take = minOf(out.size - filled, pcm.size - v.pos)
                if (v.volume == MAX_VOLUME) {
                    for (i in 0 until take) acc[filled + i] += pcm[v.pos + i].toInt()
                } else {
                    // Int division truncates toward zero, as SDL_MixAudioFormat does.
                    for (i in 0 until take) acc[filled + i] += pcm[v.pos + i] * v.volume / MAX_VOLUME
                }
                filled += take
                v.pos += take
                if (v.pos >= pcm.size) {
                    if (v.loops == 0) { v.pcm = null; break }
                    if (v.loops > 0) v.loops--
                    v.pos = 0
                }
            }
        }
        for (i in out.indices) out[i] = acc[i].coerceIn(-32768, 32767).toShort()
        return true
    }

    /** `frames` of the mix as little-endian bytes: the self-test's view of [mix]. */
    fun pull(frames: Int): ByteArray {
        val shorts = ShortArray(frames)
        mix(shorts)
        val out = ByteArray(frames * 2)
        for (i in shorts.indices) {
            out[2 * i] = shorts[i].toByte()
            out[2 * i + 1] = (shorts[i].toInt() shr 8).toByte()
        }
        return out
    }

    companion object {
        const val CHANNELS = 8
        const val MAX_VOLUME = 128
        /** The one the game plays through. */
        val live = SfxMixer()
    }
}
