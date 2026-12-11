# FAITHFULNESS.md — the remake's provenance ledger

The FV program's deliverable (`todo.md` → "★ FV", DECISIONS D-023). One table per
audited module: **every** behaviour/constant/table in `src/alien_remake/` carries a
provenance tag, so "does the remake match the original?" is answerable by reading,
not by hoping.

| Tag | Meaning |
|---|---|
| `[C $addr]` | Traces to a named routine/table in the disassembly. **This is the goal.** |
| `[?]` | Genuinely needs the running game to settle. Must cite its FV-2 item. |
| `[INVENTED]` | No basis in the code. **Must be removed or replaced** — never ships knowingly. |
| `[REMAKE]` | Scaffolding with no original counterpart (test seams, synthetic-map fallbacks). Legitimate, but must be inert on the real ship. |

A module is **FV-clean** only when it has zero `[INVENTED]` and every `[?]` is filed
with the exact cell/capture that closes it.

## Current status (2026-08-16)

| | |
|---|---|
| `[C $addr]` citations in `src/alien_remake` | **474** `[C` tags; **1,413** distinct `$xxxx` addresses cited (recounted 2026-12-10) |
| `[INVENTED]` | **0** — pinned by `test_no_live_invented_marker_survives_in_the_source` |
| `[?]` | **35** grep hits in 13 files (8 in `constants.py`); most are prose recording a closed one. Every open one is a `PV-nn` in `todo.md` (PV-40..45) |
| subroutines reached but unexplained | 0 (`UNDOCUMENTED.md`) |
| bytes of `ALIEN.prg` unclassified | **0** — the codemap census accounts for all 40,961 |

The census splits as: 8,192 graphics bank (decoded to charset + sprites), 15,775
reached as code, 12,064 data tables/text/templates, 4,930 `$FF` work-RAM and
padding. Nothing falls outside those four.

Coverage is not the same as correctness. This paragraph used to say **no win
route is reachable**, citing DISC-199 — a claim DISC-204 closed the same day by
finding the cause (the hull-breach test is a strict *equality*, `$5658 CMP #$14`,
on a counter that only ever INCs, so a room that overshot 20 became permanently
safe). The note outlived its own fix by eight days.

All three routes are now demonstrated end to end in `tests/test_winnability.py`
(DISC-253): ALIEN_KILLED by a scripted hunter, EVACUATED once the survivors fit
the evac room's capacity, and ALIEN_AIRLOCKED by venting a wounded creature.

### Where the remaining `[?]` are

Run `grep -rn '\[?\]' src/alien_remake` for the live list — but note that a few
hits are prose recording a `[?]` that was *closed*, so grep overcounts. Re-audited
2026-08-16; what is genuinely open falls into three groups.

**Structural — a known divergence, reasoned and deliberate:**

- **The hull-breach check shape.** The ROM gates *pre-add, per hit* and tests a
  strict equality (`$5658 CMP #$14`); the remake checks post-add, per tick,
  with `>=`. This is not an oversight: DISC-204 showed the equality is why a
  room that overshot 20 became permanently safe and the game unwinnable, and
  the remake's damage can arrive in a single 15-point harpoon step. Closing the
  gap means restructuring the check, not editing a constant.

**Open, each filed as a `PV-nn` (re-audited 2026-12-10):**

- PV-40: a stale encounter latch with nobody left (`alien.py`, `$4161`/`$41C4`).
- PV-41: `$650C` = 2 for broken crew in the ducts with the Alien (`$51C7`).
- PV-42: the net/cat-box swap special (`$8478-$848B`).
- PV-43: who else dies when the harpoon is fired from a duct (`$4A53`).
- PV-44: how to present `delay_long`'s 3.5 s world freeze under a banner.
- PV-45: how long `find_witness`'s row-23 "Grille bursts open" stays up.
- `LOADING_PLAY_TICKS`: drive I/O, not a ROM constant (DISC-238).

**Closed by the oracle, 2026-12-10:** front-end card durations (DISC-356),
the breach spiral's pace (DISC-357), the joystick repeat rate (DISC-358), the
heartbeat and tracker pulse periods (DISC-359), the extinguisher (DISC-360),
the damage read-out (DISC-361), the custom charset's apostrophe (DISC-362).

**Removed from this list (2026-08-16):** "the panic-wander precedence — three
ROM paths reach `char_wander` and which wins when several apply is unresolved".
No live `[?]` corresponds to it any more; the revealed android's turn is decoded
as an explicit ordered branch chain (`$52FC`/`$5309`/`$5311`/`$5339`) in
`sim/__init__.py`, where the ROM's own branch order *is* the precedence.

### The module-by-module audit

The July 2026 FV programme's full per-module record — what was traced, what was
`[?]`, what was invented and removed — is in
`archive/history/faithfulness-audit-2026-07.md`. It is the reasoning behind most
of the citations in the source, but it is frozen: module boundaries and several
of its conclusions have moved since.
