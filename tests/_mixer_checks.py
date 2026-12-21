"""Run by `test_pglite_mixer.py` in a subprocess: the desktop's own sound
code (`render/audio.py`) on `render.pglite` with its mixer enabled."""

from __future__ import annotations

import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent / "src"))
sys.path.insert(0, str(HERE))

from alien_remake.render import pglite, pglite_mixer  # noqa: E402

pglite.install()
pglite.enable_mixer()

import os  # noqa: E402
import tempfile  # noqa: E402

# No pre-rendered clips: the effect is synthesised, as on a machine that has
# not run --derive-assets.
os.chdir(tempfile.mkdtemp())
os.environ["ALIEN_REMAKE_ASSETS"] = os.getcwd()

from alien_remake.audio import sfx  # noqa: E402
from alien_remake.core import sound  # noqa: E402
from alien_remake.render.pygame_app import PygameRenderer  # noqa: E402
from alien_remake.render.tiles import load  # noqa: E402

sys.path.insert(0, str(HERE))
from _render_scenarios import _playing  # noqa: E402

CHARSET = HERE.parent / "out" / "charset.bin"
r = PygameRenderer(scale=1, tiles=load(CHARSET), intro_wav=None,
                   reference_dir=Path("does-not-exist"))
flow = _playing("FULL")
r.draw(flow)
state = flow.sim.state

assert pglite_mixer.pull(100) in (None, bytes(200))
move = next(c for c in ("movement",) if c in sfx.EFFECTS)
crew_id = next(iter(state.crew))
r._menu.select_crew_directly(crew_id)  # type: ignore[union-attr]
state.sound_cues.append(sound.SoundCue(sound.MOVEMENT))
played = r.play_sound_cues(state)
assert played == (sound.MOVEMENT,), played
want = sfx.render(move, sample_rate=sfx.EXPORT_SAMPLE_RATE)
got = pglite_mixer.pull(2000)
assert got is not None and any(got)
assert got == want[:4000], "the mix is not the movement effect's own samples"
print("ok movement cue")

state.sound_cues.clear()
pglite_mixer.stop()
state.sound_cues.append(sound.SoundCue(sound.ATTACK_ALERT, crew_id))
assert sound.ATTACK_ALERT in r.play_sound_cues(state)
siren = sfx.render("attack_alert", sample_rate=sfx.EXPORT_SAMPLE_RATE)
frames = len(siren) // 2
assert pglite_mixer.pull(frames) is not None
again = pglite_mixer.pull(500)          # past the clip's end: it loops
assert again is not None and any(again)
print("ok looped siren")
