"""Record a scripted touch session on `render.pglite`, as the phone does.

``python _trace_record.py OUT PROFILE [PLAY_PASSES]`` writes a trace
(`render/trace.py`) of a whole session driven only through
`render.touch.TouchInput`: the front end walked with the key strip and FIRE,
then a game played with the stick, FIRE, BACK and taps on panel rows and room
markers. `test_trace_replay.py` replays it on real pygame.

The clock is a counter (one frame per pass), so the session is the same every
time; on the phone the recorder is given the real clock instead.
"""

from __future__ import annotations

import sys
from pathlib import Path
from typing import Any

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent / "src"))
sys.path.insert(0, str(HERE))

from alien_remake.render import pglite  # noqa: E402

pglite.install()

from _render_scenarios import CHARSET, NO_ART  # noqa: E402

from alien_remake.app import run_app  # noqa: E402
from alien_remake.core import options as options_module  # noqa: E402
from alien_remake.core.flow import GameFlow, Screen  # noqa: E402
from alien_remake.render.pygame_app import PygameRenderer  # noqa: E402
from alien_remake.render.tiles import load  # noqa: E402
from alien_remake.render.touch import TouchInput  # noqa: E402
from alien_remake.render.trace import Recorder  # noqa: E402
from alien_remake.session import build_flow  # noqa: E402

SEED = 1984
FRAME = 1.0 / 30.0


class Session:
    """`AppRenderer`: the renderer on pglite, touched by a script, recorded."""

    def __init__(self, out: Any, profile: str, play_passes: int) -> None:
        self.renderer = PygameRenderer(scale=1, tiles=load(CHARSET),
                                       intro_wav=None, reference_dir=NO_ART)
        self.touch = TouchInput(self.renderer)
        self.touch.set_geometry(5, 2.625)             # the Pixel's, at 1080p
        # ... and its whole screen as the renderer's window, as on the phone.
        pglite.post(pglite.resize_event(481, 216))
        values = GameFlow().options.values
        model = GameFlow().options
        model.apply_profile(profile)
        assert options_module.profile_of(model.values) == profile
        values = dict(model.values)
        # The CRT look is presentation: it changes no state, panel or screen,
        # which is all a trace compares, and running its chain on every pass
        # of the recording and of the replay took the two tests from 15 s to
        # 95 s. Its pixels are checked by `test_pglite_parity.py`'s window
        # frames instead.
        values["crt"] = "off"
        self.flow = build_flow(self.renderer, values, seed=SEED)
        self.passes = 0
        self.play = 0
        self.play_passes = play_passes
        self.recorder = Recorder(out, lambda: self.passes * FRAME, seed=SEED,
                                 options=values)

    # --- the script: what the player's fingers do before this pass ---------
    def _front_end(self, screen: Screen) -> None:
        if self.passes % 12:
            return
        strip = self.touch.strip_keys(self.flow)
        if screen is Screen.GAME_SELECTION:
            self.touch.key("1", self.flow)
        elif "N" in strip:
            self.touch.key("N", self.flow)
        elif "1" in strip:
            self.touch.key("1", self.flow)
        elif screen in (Screen.BOOT, Screen.NOTICE, Screen.INTRO_LEGEND,
                        Screen.INSTRUCTION_PAGES):
            self.touch.fire()

    def _tap_row(self, index: int) -> None:
        r = self.renderer
        if index < len(r._panel_placement):
            self.touch.tap(30 * 8 + 4.5, r._panel_placement[index] * 8 + 3.5)

    def _tap_room(self, which: int) -> None:
        hot = self.renderer._hot
        if hot:
            rect = hot[which % len(hot)][0]
            self.touch.tap(rect.centerx + 0.5, rect.centery + 0.5)

    def _play(self) -> None:
        p = self.play % 240                 # an eight-second cycle
        cycle = self.play // 240
        t = self.touch
        if p == 10:
            t.stick(0, 1)                   # hold down: the cursor runs
        elif p == 40 + 4 * (cycle % 5):
            t.stick(0, 0)
        elif p == 62:
            t.fire()                        # whatever row it stopped on
        elif p == 80:
            self._tap_row(2 + cycle % 7)    # a crew row (UPDATED only)
        elif p == 100:
            t.stick(0, 1)
        elif p == 108 + 3 * (cycle % 4):
            t.stick(0, 0)
        elif p == 124:
            t.fire()
        elif p == 140:
            self._tap_room(cycle)           # a room marker (UPDATED only)
        elif p == 160:
            t.stick(0, -1)
        elif p == 170:
            t.stick(-1, 0)                  # left: back, by the stick
        elif p == 174:
            t.stick(0, 0)
        elif p == 190:
            t.fire()
        elif p == 215:
            t.back()
        elif p == 230:
            t.stick(1, 1)                   # a diagonal
        elif p == 236:
            t.stick(0, 0)

    # --- AppRenderer --------------------------------------------------------
    def poll_input(self, screen: Screen) -> list[Any]:
        if screen is Screen.PLAYING:
            self._play()
            self.play += 1
        elif screen is Screen.ENDED:
            if self.passes % 12 == 0:
                self.touch.fire()
        else:
            self._front_end(screen)
        events = self.renderer.poll_input(screen)
        self.recorder.polled(self.renderer)
        return events

    def poll_orders(self) -> list[Any]:
        return self.renderer.poll_orders()

    def poll_special_options(self) -> list[Any]:
        return self.renderer.poll_special_options()

    def poll_skip_turn(self) -> bool:
        return self.renderer.poll_skip_turn()

    def select_crew(self, crew_id: str) -> None:
        self.renderer.select_crew(crew_id)

    def play_sound_cues(self, state: Any) -> Any:
        return self.renderer.play_sound_cues(state)

    def draw(self, flow: GameFlow) -> None:
        self.renderer.draw(flow)
        self.recorder.drawn(flow, self.renderer)
        self.passes += 1

    def should_quit(self) -> bool:
        return self.play >= self.play_passes or self.passes >= 6000

    def close(self) -> None:
        pass


def main(out: str, profile: str, play_passes: int) -> None:
    with open(out, "w", encoding="utf-8") as handle:
        session = Session(handle, profile, play_passes)
        run_app(session.flow, session, frame_hz=30.0,  # type: ignore[arg-type]
                now=session.recorder.clock, sleep=lambda _s: None)
    print(f"recorded {session.passes} passes, {session.play} in play")


if __name__ == "__main__":
    main(sys.argv[1], sys.argv[2],
         int(sys.argv[3]) if len(sys.argv) > 3 else 1500)
