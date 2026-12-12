"""The endgame COMPETENCE RATING (D-070, `$60A9`-`$62B5`).

Every expected number here is read off the ROM's own ending routine, with the
address inline, so a drift shows up as a citation mismatch rather than a taste
argument.

**DISC-351.** The base is `select_outcome`'s: 5 when the Alien's wound cell is
at 50 or more (`$60D8`), else 120 (clamped to 0 at `$621D`) unless `$64CF` -
the ship flag set by SCUTTLE and by a hull breach - is set, in which case 5
(120 again if the Alien launched aboard the NARCISSUS). The ship-condition term
is added only while `$64CF` is clear (`$6229`), not "on a loss".
"""

from __future__ import annotations

from alien_remake.core import scoring
from alien_remake.core.alien import Alien
from alien_remake.core.crew import CrewMember, Role
from alien_remake.core.scoring import competence_rating
from alien_remake.core.state import GamePhase, GameState


def _member(cid: str, health: int, fear: int = 4) -> CrewMember:
    return CrewMember(cid, cid.upper(), Role.CAPTAIN, "A", health=health, fear=fear)


def _scuttled(*crew: CrewMember) -> GameState:
    """`$64CF` set, the crew escaped aboard the launched NARCISSUS and the Alien
    left behind: base 5 (`$60DF`), no ship term. (Crew not aboard would be
    zeroed by `draw_ending_survivors $62EA` - DISC-352.)"""
    for c in crew:
        c.room_id = "narcissus"
    return GameState(phase=GamePhase.WON, crew={c.id: c for c in crew},
                     ship_destructing=True, narcissus_launched=True,
                     alien=Alien(room_id="mess"))


def test_constants_cite_the_rom() -> None:
    assert scoring.SURVIVOR_POINTS == 4      # $61BB ADC #$04
    assert scoring.UNWOUNDED_BONUS == 1      # $61CA INC $6411
    assert scoring.INSANE_PENALTY == 3       # $61FA SBC #$03
    assert scoring.DAMAGE_BUDGET == 70       # $6265 CMP #$46
    assert scoring.DAMAGE_MINOR_ADD == 10    # $6251 ADC #$0A
    assert scoring.DAMAGE_MAJOR_ADD == 25    # $625D ADC #$19
    assert scoring.SCORE_OVERFLOW_AT == 101  # $621D CMP #$65
    assert scoring.ROOM_SLOTS == 34          # $626A CPY #$22


def test_healthy_survivor_scores_five() -> None:
    """$61BB +4 for surviving, $61CA +1 more at health >= 4 (on base 5)."""
    assert competence_rating(_scuttled(_member("a", health=5))) == 5 + 5


def test_wounded_survivor_scores_four() -> None:
    """health 2-3 clears the $61B0 floor but misses the $61C6 bonus."""
    assert competence_rating(_scuttled(_member("a", health=3))) == 5 + 4


def test_incapacitated_crew_score_nothing() -> None:
    """$61B0 CMP #$02 / BCC -> skipped entirely, not counted as a survivor."""
    assert competence_rating(_scuttled(_member("a", health=1))) == 5
    assert competence_rating(_scuttled(_member("a", health=0))) == 5


def test_insane_survivor_costs_three() -> None:
    """$61E2 reads composure; exactly 0 appends "IS INSANE" and $61FA subtracts 3."""
    sane = _member("a", health=5, fear=4)
    insane = _member("b", health=5, fear=0)
    assert insane.is_insane and not sane.is_insane
    assert competence_rating(_scuttled(sane)) == 5 + 5
    assert competence_rating(_scuttled(insane)) == 5 + 5 - 3


def test_scores_accumulate_across_the_roster() -> None:
    state = _scuttled(
        _member("a", health=6),          # +5
        _member("b", health=2),          # +4
        _member("c", health=5, fear=0),  # +5 -3
        _member("d", health=1),          # skipped
    )
    assert competence_rating(state) == 5 + 5 + 4 + (5 - 3)


def test_overflow_clamps_to_zero() -> None:
    """$621D CMP #$65 / BCS -> LDA #$00. 5 + 21 healthy survivors is 110."""
    crew = [_member(f"c{i}", health=5) for i in range(21)]
    assert competence_rating(_scuttled(*crew)) == 0


# --- the ship-condition term, only while $64CF is clear ($6229 gate) ---------

def _alien_dead_unscuttled(damage: dict[str, int], *crew: CrewMember) -> GameState:
    """The Alien killed (wound cell >= 50, base 5) with `$64CF` clear, so the
    ship term is added: measured by the verifier, 5 + 25 + 67 = 97."""
    return GameState(
        phase=GamePhase.WON,
        crew={c.id: c for c in crew},
        room_damage=damage,
        alien=Alien(room_id=None, alive=False, damage=50),
    )


def test_undamaged_ship_earns_the_full_budget() -> None:
    """$626E: `70 - $640F`, and an untouched ship has $640F == 0."""
    assert competence_rating(_alien_dead_unscuttled({}, _member("a", health=5))) == 5 + 5 + 70


def test_minor_and_major_damage_use_the_rom_bands() -> None:
    """A room at 5-14 adds its raw value +10; at 15+ it adds raw +25."""
    live = _member("a", health=3)          # +4, no unwounded bonus, base 5
    assert competence_rating(_alien_dead_unscuttled({"r": 6}, live)) == 5 + 4 + 70 - 16
    assert competence_rating(_alien_dead_unscuttled({"r": 20}, live)) == 5 + 4 + 70 - 45
    assert competence_rating(_alien_dead_unscuttled({"r": 4}, live)) == 5 + 4 + 70 - 4


def test_a_wrecked_ship_forfeits_the_bonus_entirely() -> None:
    """$6265 BCS $627B stops the walk and skips $626E - NO bonus, not a bonus
    of zero. Two rooms at 20 reach 90, past the 70 budget."""
    state = _alien_dead_unscuttled({"a": 20, "b": 20}, _member("x", health=5))
    assert competence_rating(state) == 5 + 5


def test_the_ship_term_is_skipped_while_the_ship_flag_is_set() -> None:
    """$6229 LDA $64CF / BNE -> $627B. The same damage scores differently."""
    crew = _member("a", health=5)
    scuttled = _alien_dead_unscuttled({"r": 4}, crew)
    scuttled.ship_destructing = True
    scuttled.narcissus_launched = True
    crew.room_id = "narcissus"            # aboard, or $62EA zeroes them
    assert competence_rating(scuttled) == 5 + 5
    crew.room_id = "A"
    assert competence_rating(_alien_dead_unscuttled({"r": 4}, crew)) == 5 + 5 + (70 - 4)


# --- the base score (D-077, DISC-351) ----------------------------------------

def test_an_unscuttled_ending_with_the_alien_alive_rates_zero() -> None:
    """$60F9 with $64CF clear -> $611C: 120, THE ALIEN AND ITS EGGS ARE
    UNLEASHED, clamped to 0 at $621D whatever the survivors did."""
    st = GameState(phase=GamePhase.WON, crew={"a": _member("a", health=6)},
                   alien=Alien(room_id="mess"))
    assert competence_rating(st) == 0


def test_a_hull_breach_rates_05() -> None:
    """hull_breach writes 100 to the Alien's cell (`$5DC1`) and sets `$64CF`:
    THE ALIEN IS DEAD, ALL CREW LOST, base 5, no ship term - 05. Corroborated
    by a live capture of exactly "Competence Rating: 05%"."""
    st = GameState(phase=GamePhase.LOST, crew={"a": _member("a", health=1)},
                   alien=Alien(room_id="mess", damage=100), ship_destructing=True)
    assert competence_rating(st) == 5


def test_no_survivors_seeds_120_which_clamps_to_zero() -> None:
    """$611C `LDA #$78` = 120, deliberately past the $621D clamp, so the
    eggs-unleashed ending scores 0."""
    from alien_remake.core.scoring import SCORE_EGGS_UNLEASHED

    assert SCORE_EGGS_UNLEASHED >= 101
    st = GameState(phase=GamePhase.WON, crew={"a": _member("a", health=0)})
    assert competence_rating(st) == 0


def test_crew_left_on_a_destroyed_ship_do_not_survive() -> None:
    """**[C $62EA-$630D] DISC-352.** With `$64CF` set (and no android still up
    elsewhere), `draw_ending_survivors` zeroes the health of everyone not
    aboard a launched NARCISSUS before the survivors are counted."""
    aboard, left = _member("a", health=6), _member("b", health=6)
    state = _scuttled(aboard)
    state.crew["b"] = left                # still in room "A"
    assert competence_rating(state) == 5 + 5


def test_without_a_launch_the_alien_kills_everyone() -> None:
    """**[C $612E-$614D] DISC-352.** On the base-120 path every non-android
    slot in the Alien's room - or every one, if nothing launched - is zeroed;
    the score clamps to 0 anyway, but the end screen reads the same cells."""
    st = GameState(phase=GamePhase.WON, crew={"a": _member("a", health=6)},
                   alien=Alien(room_id="mess"))
    assert scoring._select_outcome(st)[2]["a"] == 0
