"""Measure the desktop app as a whole (efficiency goal, box D1).

Runs the real loop (`run_app`) with the real renderer on real pygame, the way
`python -m alien_remake` does, for a fixed number of seconds on one screen,
and reports what it cost: CPU seconds per second of running, resident
memory, frames presented. No window is shown unless ``--window`` is given
(SDL's dummy video driver), so the figures are this program's own work and
leave out what the desktop compositor does with a real window.

    python tools/perf/desktop_profile.py [--seconds 20] [--window] [--scale 3]

One line per combination of screen (title, play), preset and CRT setting.
"""

from __future__ import annotations

import argparse
import os
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "src"))


def measure(screen: str, profile: str, crt: str, seconds: float,
            scale: int) -> dict[str, float]:
    import psutil

    from alien_remake.app import run_app
    from alien_remake.core.flow import GameFlow, GameMode, Screen
    from alien_remake.render.pygame_app import PygameRenderer
    from alien_remake.render.tiles import load
    from alien_remake.session import build_flow

    renderer = PygameRenderer(scale=scale, tiles=load(ROOT / "out" / "charset.bin"),
                              intro_wav=None, reference_dir=ROOT / "does-not-exist")
    model = GameFlow().options
    model.apply_profile(profile)
    values = dict(model.values)
    values["crt"] = crt
    flow = build_flow(renderer, values, seed=1984)
    if screen == "play":
        flow._start(GameMode.FULL)
        flow.screen = Screen.PLAYING
    else:
        flow.screen = Screen.TITLE
    presents = [0]
    import pygame
    real_flip = pygame.display.flip

    def counting_flip() -> None:
        presents[0] += 1
        real_flip()

    pygame.display.flip = counting_flip  # type: ignore[assignment]
    proc = psutil.Process()
    try:
        run_app(flow, renderer, frame_hz=30.0, max_frames=30)      # warm up
        rss_start = proc.memory_info().rss / 1e6
        presents[0] = 0
        cpu0, wall0 = time.process_time(), time.perf_counter()
        frames = run_app(flow, renderer, frame_hz=30.0,
                         max_frames=int(seconds * 30))
        cpu, wall = time.process_time() - cpu0, time.perf_counter() - wall0
        rss = proc.memory_info().rss / 1e6
    finally:
        pygame.display.flip = real_flip  # type: ignore[assignment]
        renderer.close()
    return {"cpu": cpu / wall, "fps": frames / wall,
            "presents": presents[0] / wall, "rss": rss, "wall": wall,
            "grew": rss - rss_start}


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--seconds", type=float, default=20.0)
    parser.add_argument("--window", action="store_true")
    parser.add_argument("--scale", type=int, default=3)
    parser.add_argument("--only", default="")
    args = parser.parse_args()
    if not args.window:
        os.environ.setdefault("SDL_VIDEODRIVER", "dummy")
    os.environ.setdefault("SDL_AUDIODRIVER", "dummy")
    print(f"{'screen':6s} {'preset':9s} {'crt':7s} {'cpu/s':>7s} {'frames/s':>9s} "
          f"{'presents/s':>11s} {'rss MB':>7s} {'grew MB':>8s}")
    for screen in ("play", "title"):
        for profile in ("original", "updated"):
            for crt in ("off", "subtle", "full"):
                name = f"{screen}-{profile}-{crt}"
                if args.only and args.only not in name:
                    continue
                m = measure(screen, profile, crt, args.seconds, args.scale)
                print(f"{screen:6s} {profile:9s} {crt:7s} {m['cpu'] * 100:6.1f}% "
                      f"{m['fps']:9.1f} {m['presents']:11.1f} {m['rss']:7.0f} "
                      f"{m['grew']:8.1f}",
                      flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
