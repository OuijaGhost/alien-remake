# Python calls these by name (render/pglite_mixer.py's sink: load, play, stop,
# and the self-test's pull). R8 must not rename or remove them: a renamed
# method is an AttributeError in Python on the first sound effect.
-keep class com.alienremake.poc.SfxMixer { public *; }
# The game loop calls FrameSink.frame and FrameSink.stats by name.
-keep class com.alienremake.poc.FrameSink { public *; }
