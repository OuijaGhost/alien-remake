"""The order pipeline: a player command, from the panel to the world.

Split out of the 1,980-line `sim.py` (DISC-196). One order's life:

    queue_order()      the panel hands us an Order; it overwrites any pending
                       one for that crew member and arms their turn timer
    _process_orders()  each tick, whoever is due gets one step
    _apply_order()     dispatch on verb: MOVE / USE / GET / ATTACK / ...
    _resolve_*()       the verb's own rules

Two things worth knowing before editing here:

- **An order is a standing intention, not an action.** MOVE re-runs one room per
  turn until it arrives, re-arming the crew member's timer each step. Collapsing
  that into a single event at click time is the mistake this project has made
  most often.
- **Orders can be silently dropped.** The android ignores them, and a panicking
  or incapacitated crew member never reaches the dispatch. Both are ROM
  behaviour, not bugs.
"""

from __future__ import annotations

import random
from collections import deque

from .. import constants, gamedata_snapshot
from ..alien import (
    begin_alien_action,
    JONES_ROLL_SIDES,
    add_room_damage,
    advance_alien,
    jones_dest,
    panic_dest,
    resolve_attack,
    restore_stowed_char,
    spawn_alien,
    tracker_zone,
    weapon_would_breach,
)
from ..constants import (
    AUTO_DESTRUCT_OVERRIDE_ABOVE,
    AUTO_DESTRUCT_SUBTICKS,
    AUTO_DESTRUCT_TICKS,
    CROWD_THRESHOLD,
    FEAR_BUMP_CORPSE,
    FEAR_BUMP_CROWDED,
    HULL_BREACH_THRESHOLD,
    ITEM_DESTROYED_ON_ATTACK,
    ROOM_CAPACITY,
    ROOM_DAMAGE_PER_ATTACK,
    ROOM_DAMAGE_PER_ATTACK_HARPOON,
)
from ..crew import (
    CARRY_CAPACITY,
    CrewMember,
    assign_start_rooms,
    default_crew,
    morale_word,
)
from ..items import spawn_items
from ..map import Direction, ShipMap, move_cursor, shortest_room_path
from ..modes import DeathVariant, GameMode, choose_android, choose_opening_death
from ..nostromo import nostromo_ship
from ..sound import (
    AIRLOCK,
    ATTACK_ALERT,
    GRILLE,
    MOVEMENT,
    TRACKER_ALARM,
    SoundCue,
)
from ..orders import (
    SURVIVING_OUTCOMES,
    Order,
    OrderOutcome,
    OrderType,
)
from ..special_options import SpecialOption, SpecialOptionType
from ..state import GamePhase, GameState, WinRoute
from .protocol import SimulationState


class OrderMixin(SimulationState):
    """`Simulation`'s order pipeline. Mixed in by `sim/__init__.py`."""

    def queue_order(self, order: Order) -> None:
        """Accept a player order — **[C $7B02-$7B69] D-168/PV-34.**

        Two things the ROM does that a queue does not. Issuing an order
        **overwrites** whatever that character had pending — `$7B02` zeroes
        both `$650C,Y` (the action code) and `$64EE,Y` (the clock) before the
        new action is armed, so there is exactly one pending action per
        character and re-ordering restarts the countdown. And the clock is
        armed **here**, at issue time (`$7B69 LDA #$40 / STA $64EE,Y / JSR
        compute_action_delay`), not lazily when the order is first serviced.

        The remake's `_orders` list could hold several live orders for the
        same character at once, which is how two conflicting MOVE_TOs ended up
        racing each other.
        """
        crew = self.state.crew.get(order.crew_id)
        # $7B02: drop any pending action for this character first.
        keep = [o for o in self._orders if o.crew_id != order.crew_id]
        self._orders.clear()
        self._orders.extend(keep)
        self._orders.append(order)
        if crew is not None:
            # `$7B02-$7B0A` (DISC-345): every panel row but QUIT zeroes the
            # pending action and its countdown first. GET, LEAVE, the swap and
            # the in-hand row act at once and arm nothing.
            if order.type in (OrderType.GET_ITEM, OrderType.LEAVE_ITEM,
                              OrderType.SELECT_ITEM, OrderType.HOLD):
                crew.step_timer = 0
                return
            if order.type is OrderType.ATTACK_ANDROID:
                crew.step_timer = constants.ATTACK_ANDROID_TICKS  # $5422, no delay
                return
            crew.step_timer = (                                   # $7B69
                self._action_base_ticks(order, crew)
                + self._action_delay_for(crew)                    # $7B6E
            )
    @property
    def pending_orders(self) -> int:
        """How many queued orders are awaiting a (further) tick."""
        return len(self._orders)
    # --- order processing (PCS) --------------------------------------------
    def _apply_order(self, order: Order) -> OrderOutcome:
        """Apply an *obeyed* order to the world; return the resulting outcome.

        Only called once the PCS gate says OBEY. ``MOVE_TO`` steps one room along
        the shortest room path (GAME_SPEC §3) and stays queued until it arrives;
        ``REMOVE_GRILL`` opens the grille(s) in the crew's room; ``GET_ITEM``/
        ``LEAVE_ITEM`` move an :class:`~alien_remake.core.items.ItemInstance`
        between a room and the crew's hand (GAME_SPEC §10); ``ATTACK``
        resolves combat against the Alien (see ``_resolve_attack_order``).
        """
        crew = self.state.crew[order.crew_id]
        if crew.room_id is None:
            return OrderOutcome.BLOCKED
        if self._android_ignores_order(crew, order):
            # [C $5294-$5299] D-080b: the pending action is zeroed and skipped.
            # No message and no refusal — the order simply evaporates, which is
            # what a player experiences as "it stopped responding to my input".
            return OrderOutcome.BLOCKED

        if order.type is OrderType.MOVE_TO:
            assert order.target is not None  # INVALID-checked upstream
            if crew.room_id == order.target:
                crew.in_duct = False
                crew.step_timer = 0
                return OrderOutcome.COMPLETED
            # **[C $779C] P-5 — which graph the step uses depends on where the
            # crew member is.** The game offers only *direct* connections, from
            # the routing graph on the surface (`$7860`) or the compass graph
            # inside a duct (`$81EF`). A duct step is additionally gated on the
            # room's grille being open — that is what REMVGRILLE is for.
            duct_step = self._duct_step_target(crew, order.target)
            if duct_step is not None:
                next_room = duct_step
                path = [crew.room_id, next_room]
            else:
                walk = shortest_room_path(self.ship, crew.room_id, order.target)
                if walk is None or len(walk) < 2:
                    crew.step_timer = 0
                    return OrderOutcome.BLOCKED
                path, next_room = walk, walk[1]
            # **[C $7B69] P3-2 — the real room-move duration.** The move
            # handler loads a flat `#$40` (64) into `$64EE,Y` and *then* calls
            # `compute_action_delay`, which ADDS the per-slot and per-health
            # terms. Healthy that is ~71 ticks (~9 s at 7.886 Hz); on 2 health
            # it is ~119 (~15 s). This used to use the `$6586` table alone
            # (3-4 ticks, half a second) — about 18x too fast, which is why
            # movement read as instant.
            # **D-168/PV-34** — the countdown is not run here any more. It is
            # armed by `queue_order` (`$7B69`) and decremented once per pass by
            # `_pump_characters` (`$7226`), so a move, a panic roll and the
            # android's turn all read the same `$64EE,Y`. A direct
            # `_apply_order` call with a zero clock acts immediately, which is
            # what the unit tests want.
            if crew.step_timer > 0:
                return OrderOutcome.IN_TRANSIT
            # **DISC-341** - the order is carried out at the countdown's end,
            # after `resolve_char_move`'s composure gate (`$5170`) and through
            # `dispatch_char_action`'s refusals (`$728F`, 32 passes).
            took = self._low_composure_turn(crew)
            if took is not None:
                return took
            if duct_step is not None:
                # $7337-$735B, in slot order: someone up in that duct cell
                # refuses the step; someone down in it is a body found
                # (`$7352 STY $6509`, DISC-362) - the last one found wins.
                for c in self.state.crew.values():
                    if c is crew or not c.in_duct or c.room_id != next_room:
                        continue
                    if c.health >= constants.CREW_INCAPACITATED_BELOW:
                        crew.step_timer = constants.REFUSED_MOVE_TICKS
                        return OrderOutcome.IN_TRANSIT
                    self.state.corpse_found = c.id
            elif self._surfaced_slots_in(next_room) >= constants.DISPATCH_ROOM_FULL:
                crew.step_timer = constants.REFUSED_MOVE_TICKS      # $728B/$728F
                return OrderOutcome.IN_TRANSIT
            # **[C, D-083] the duct step.** A step between two rooms with no
            # door between them went through the ducts — the ROM's per-character
            # `$6501,Y` flag, surfaced by `place_selected_char_sprite ($6667)`,
            # which colours the portrait from exactly this flag.
            #
            # D-083 replaces the old "room -> junction -> ... -> room" guess:
            # the original's ducts join **rooms directly** via four compass
            # tables (`ShipMap.duct_exits`), and a move is a duct move exactly
            # when the destination is a duct neighbour rather than a door one.
            # The ROM marks such a destination by setting bit 7 on it and then
            # `$7373 SBC #$80 / STA $7935,Y / LDA #$01 / STA $6501,Y`.
            # P2-2: `in_duct` is no longer *derived* from the step. A duct
            # step is only offered to someone already inside (see
            # `_duct_step_target`), and getting in or out is `_use_grille`.
            crew.room_id = next_room
            if crew.room_id == order.target:
                return OrderOutcome.COMPLETED
            # Not there yet: re-arm for the next leg. `resolve_char_move` does
            # the same (`$5193 STA $64E6,Y` then `$519B LDA #$28 / STA
            # $64EE,Y`) — one link per action, never a free multi-room walk.
            crew.step_timer = (
                constants.MOVE_ACTION_TICKS + self._action_delay_for(crew)
            )
            return OrderOutcome.IN_TRANSIT

        if order.type is OrderType.GET_JONES:
            # [C $8784] P8-3/D-160. The menu layer only offers this row when
            # `guard_6580`'s gates pass, which is the remake's analogue of
            # `$8787 CMP #$A0` (the option actually being on screen).
            return (
                OrderOutcome.COMPLETED if self._catch_jones(crew.id)
                else OrderOutcome.BLOCKED      # a missed roll costs the attempt
            )

        if order.type is OrderType.USE_GRILLE:
            # [C $86F0/$8729] P2-2: crossing an already-open grille, chosen
            # from the MOVE TO column. Never implicit.
            return self._use_grille(crew)

        if order.type is OrderType.REMOVE_GRILL:
            opened = [
                g for g in self.ship.grilles if g.room_id == crew.room_id
            ]
            if not opened:
                crew.step_timer = 0
                return OrderOutcome.BLOCKED
            # **[C $845A-$8465] D-166 — it is not instant; it is the SLOWEST
            # action in the game.** The handler loads the per-character table
            # `$403A,Y` into `$64EE,Y` and adds `compute_action_delay` on top,
            # exactly as the move does with its flat `#$40`. That is 80 passes
            # (~10 s) for Parker or Brett and **180 (~23 s)** for Ripley or
            # Lambert, before the health term. The remake opened the grille on
            # the same tick the order was issued, which removed both the
            # commitment and the characterisation.
            if crew.step_timer > 0:                     # D-168: pumped, not
                return OrderOutcome.IN_TRANSIT          #   self-decremented
            took = self._low_composure_turn(crew)       # $5170 first (DISC-341)
            if took is not None:
                return took
            for g in opened:
                g.is_open = True
            # **[C $8757-$8776, $4730] DISC-364.** Outside the selected
            # character's room (`$876B CPY $64F7`), the first slot standing
            # there on the other side of the grille (`$6501` differs) - any
            # slot, alive or not - sees "<room> Grille bursts open".
            selected = self.state.crew.get(self.state.selected_crew_id or "")
            if selected is None or selected.room_id != crew.room_id:
                if any(c is not crew and c.room_id == crew.room_id
                       and c.in_duct != crew.in_duct
                       for c in self.state.crew.values()):
                    self.state.grille_witness_room = crew.room_id
            return OrderOutcome.COMPLETED

        if order.type is OrderType.GET_ITEM:
            assert order.target is not None  # INVALID-checked upstream
            item = self.state.items.get(order.target)
            if item is None or item.holder is not None or item.room_id != crew.room_id:
                return OrderOutcome.BLOCKED
            # [C $829A/$829B] P2-16: two hands, and no more.
            if len(crew.carried) >= CARRY_CAPACITY:
                return OrderOutcome.BLOCKED
            item.room_id = None
            item.holder = crew.id
            if not crew.carried:
                # `$85A3`: hand 1 (`$829A`) was empty - the item goes to hand
                # and `scripted_event_check` code 2 runs (`$85B1-$85B6`).
                crew.carried.append(item.id)
                self._apply_item_composure(crew, item.type_id, +1)
            else:
                # `$85C8-$85D5` (DISC-345): into the spare (`$829B`), no event;
                # the item in hand stays in hand. (`holding` is carried[-1].)
                crew.carried.insert(0, item.id)
            # GET takes no time (DISC-345): it never touches `$64EE,Y`.
            return OrderOutcome.COMPLETED

        if order.type is OrderType.LEAVE_ITEM:
            # **[C $8512] P2-16 — LIFO.** `LDY $829B / CPY #$FF / BEQ $8527`
            # tries one specific slot *first* and only falls back to the other
            # when it is empty, so the two carried items do not come off in
            # pickup order. Play confirms which way round: pick up the
            # incinerator then the tracker and it is the **tracker** — the most
            # recent — that is put down first.
            if not crew.carried:
                return OrderOutcome.BLOCKED
            # `drop_item $84FB` (DISC-345): the spare (`$829B`) goes first, with
            # no event (`$8512-$8524`); only dropping the item in hand runs
            # event 3 (`$8530-$8535`). No time is taken.
            spare = len(crew.carried) > 1
            item = self.state.items.get(crew.carried.pop(0 if spare else -1))
            if item is not None:
                item.holder = None
                item.room_id = crew.room_id
                if not spare:
                    self._apply_item_composure(crew, item.type_id, -1)
            return OrderOutcome.COMPLETED

        if order.type in (OrderType.ATTACK, OrderType.USE):
            # **DISC-344.** `$48F4-$4901` only arms the action (`$64EE,Y` =
            # `$28` + `compute_action_delay`, `$650C,Y` = 2): it is carried out
            # when the countdown runs out (`$7226-$7239`), after the composure
            # gate, and adds no second delay.
            if crew.step_timer > 0:
                return OrderOutcome.IN_TRANSIT
            took = self._low_composure_turn(crew)
            if took is not None:
                return took
            if order.type is OrderType.ATTACK:
                return self._resolve_attack_order(crew.id, crew.room_id)
            return self._resolve_use_order(crew, crew.room_id)

        if order.type is OrderType.SELECT_ITEM:
            # **[C $829A/$829B] Bring the spare to hand (DISC-261).** The ROM
            # keeps two carry slots and every action reads the first; `$4679`
            # reaches the second only by copying `$829B` over `$829A`. Choosing
            # the lower panel row does that copy permanently.
            #
            # No action delay: this is a change of grip, not a turn. Charging
            # for it would make carrying two items strictly worse than one.
            if order.target is None or order.target not in crew.carried:
                return OrderOutcome.BLOCKED
            old = self.state.items.get(crew.holding) if crew.holding else None
            crew.holding = order.target
            new = self.state.items.get(order.target)
            # `guard_829a_ff $8469` -> `$4674-$4693` (DISC-345): event 2 for the
            # new item in hand, event 3 for the old one. [?] The `$8478-$848B`
            # net/cat-box case (to `$88..` while Jones is free) is not modelled.
            if new is not None and old is not new:
                self._apply_item_composure(crew, new.type_id, +1)
                if old is not None:
                    self._apply_item_composure(crew, old.type_id, -1)
            return OrderOutcome.COMPLETED

        if order.type is OrderType.ATTACK_ANDROID:
            # **[C $5439-$5470] DISC-347.** Carried out at the countdown's end
            # (action code 3 -> `sub_char_special` -> `$5439`): the attacker
            # must share the android's room (`$544B`), with effective
            # composure >= 2 (`$5459`) and health >= 2 (`$5460`); then the
            # android takes a wound (`alien_wound_crew $5354`). Else the order
            # is cleared with no effect (`$5450`).
            if crew.step_timer > 0:
                return OrderOutcome.IN_TRANSIT
            android = self.state.crew.get(self.state.android_id or "")
            if (android is None or not android.alive
                    or android.room_id != crew.room_id
                    or self.effective_composure(crew) < 2
                    or crew.health < constants.CREW_INCAPACITATED_BELOW):
                return OrderOutcome.BLOCKED
            android.wound()
            if not android.alive:
                self.state.just_collapsed.add(android.id)            # $53A4
            return OrderOutcome.COMPLETED

        if order.type is OrderType.HOLD:
            # The in-hand row (row 9): `$8417 BEQ` - nothing at all, beyond the
            # cancel every row but QUIT does (`queue_order`, DISC-345).
            return OrderOutcome.COMPLETED

        raise AssertionError(f"unhandled order type: {order.type}")  # pragma: no cover
    def _resolve_use_order(self, crew: CrewMember, room_id: str) -> OrderOutcome:
        """Resolve a ``USE`` of the held item — the effect depends on the item.

        FV-1.5 provenance (docs/re/FAITHFULNESS.md): the utility effects are the
        modelled ones — the **tracker** takes a reading (one room's movement
        latch, DISC-348), the **extinguisher** silences the room's alarm for one
        charge and never repairs damage (D-066, DISC-360),
        the **cat box** catches Jones. There is **no "stun"** — the earlier "net /
        electric prod stun it" comment described a mechanic FV-1.1 removed.

        **D-033 (2026-07-24), resolves the old "USE-vs-ATTACK for weapons is
        `[?]`" note:** tracing `sub_char_special ($8749)`'s default branch (any
        pending action that isn't the grille-open or `$5439` cases) leads
        straight into `$4911`→`resolve_attack ($4940)` — there is only **one**
        combat/item-effect dispatcher in the ROM, reached the same way whether
        the queued action came from ATTACK or a weapon-like USE. So the fallback
        below is confirmed correct, not a guess: net/spanner/thermlance/the
        weapons really do attack when "used". The **net is not message-only** —
        it entangles the Alien (delays its move timer) and is consumed, same
        real effect whether reached via USE or ATTACK (`constants.
        ALIEN_NET_ENTANGLE_TICKS`, `alien.resolve_attack`). The tracker's own
        smash-on-attack (+1 wound, destroyed) only fires via the literal ATTACK
        order, since USE routes tracker to `_use_tracker`'s scan instead — that
        split is real too (the ROM's scan and smash are different code paths).
        Charge-based items (extinguisher `$4B37`=3, laser=10) spend one charge
        on a successful use and jam once exhausted ("…IS EXAUSTED/EMPTY").
        """
        item = self.state.items.get(crew.holding) if crew.holding is not None else None
        if item is None:
            return OrderOutcome.BLOCKED
        if item.exhausted:
            # **[C $4B57/$4B94] "...IS EXAUSTED/EMPTY" - the ROM's own message
            # for a charge-based item run dry.** Only reachable via USE today;
            # the literal ATTACK order does not check charges at all (a
            # separate, already-filed gap - see `resolve_attack`'s docstring).
            if item.type_id == "fire_extng":
                self._post_notice(
                    constants.NOTICE_EXTINGUISHER_EMPTY.format(name=crew.name)
                )
            elif item.type_id == "laser_pist":
                self._post_notice(
                    constants.NOTICE_LASER_EXHAUSTED.format(name=crew.name)
                )
            return OrderOutcome.BLOCKED
        t = item.type_id
        # **[C $8787] D-153 — a catcher used where Jones is tries the catch.**
        # `$879A CMP #$10` (the NET) and `$87C9 CMP #$11` (the CAT BOX) are
        # both accepted, so the net has two jobs: it catches the cat here, and
        # still entangles the Alien through the ordinary attack path below
        # when Jones is not the thing in front of you (D-033). Routing the net
        # straight to `_resolve_attack_order` meant it could never catch him.
        # **P8-3/D-160 (2026-08-07): the USE shortcut is GONE.** D-153 routed a
        # net/box USE where Jones stands into `_catch_jones`. `$8784` is not
        # reachable from USE at all — `route_command ($8437)` reaches it from
        # **panel row 15**, and its own `LDA $0676 / CMP #$A0` gate means the
        # option has to be on screen. USE of either item goes where every other
        # item goes, `resolve_attack ($4940)`. The catch now lives on
        # `OrderType.GET_JONES`.
        if t == "tracker":
            outcome = self._use_tracker(crew.id)
        elif t == "fire_extng":
            outcome = self._use_extinguisher(room_id)
        else:
            # Any other item (weapons + net/spanner/thermlance) attacks — D-033
            # confirms USE and ATTACK share the same ROM dispatcher for these,
            # not a guess. Damage/effect is deterministic per item
            # (constants.ITEM_ATTACK_DAMAGE / ALIEN_NET_ENTANGLE_TICKS).
            outcome = self._resolve_attack_order(crew.id, room_id)
        # Spend a charge only on a use that actually took effect - except the
        # laser, whose charge the attack dispatcher spends itself (DISC-344).
        if (item.uses_left is not None and outcome is OrderOutcome.COMPLETED
                and t != "laser_pist"):
            item.uses_left = max(0, item.uses_left - 1)
        return outcome
    def _tracker_detects(self, holder: CrewMember) -> bool:
        """Does a tracker held by ``holder`` read anything? — **[C $8D71,
        $8F0B, $8F1B] D-150.**

        The range is `alien.tracker_zone`: the holder's own room plus its
        five route-table neighbours (`$6565..$656A`). Within that zone the
        ROM applies two different rules, and the distinction is the whole
        point of the device:

        * **The holder's own room** (`X == 0`, `$8F2D-$8F3B`) only reads a
          character who is **inside a duct** (`$6501,Y != 0`) and alive — you
          can already see anyone standing next to you, so only something in
          the walls registers.
        * **A neighbouring room** (`X != 0`, `$8F3E-$8F50`) reads a character
          who is **on the surface**, alive, and whose room genuinely differs
          from the holder's.

        The loop runs slots 0-7, and slot 0 is the **Alien** — so the same
        scan covers the creature and the crew with no special case. Jones is
        checked separately first (`$8DDC LDX #$01` -> `$8F0B`), starting at
        index **1**, i.e. the five neighbours only and never the holder's own
        room, and gated on `$6580` (the cat being loose at all).

        This replaces the old ship-wide "is anything anywhere else?" test,
        which had been an explicit `[?]` placeholder and made the tracker
        read positive essentially always.
        """
        room = holder.room_id
        if room is None:
            return False
        zone = tracker_zone(room)
        if not zone:
            # Synthetic test maps aren't in the ROM's route tables; fall back
            # to the ship's own direct connections so the zone rule still
            # applies (same spirit as `_room_marker_px`'s grid fallback).
            zone = [room] + list(self.ship.door_neighbors(room))
        neighbours = zone[1:]

        # Jones first ($8F0B, X = 1..5: neighbours only).
        if (
            not self.state.jones_caught
            and self.state.jones_room_id is not None
            and self.state.jones_room_id in neighbours
        ):
            return True

        # Then every character slot; slot 0 is the Alien ($8F1B).
        actors: list[tuple[str | None, bool, bool]] = []
        alien = self.state.alien
        if alien is not None:
            actors.append((alien.room_id, getattr(alien, "in_duct", False),
                           alien.alive))
        for crew in self.state.crew.values():
            if crew.id == holder.id:
                continue
            actors.append((crew.room_id, crew.in_duct, crew.alive))

        for actor_room, in_duct, alive in actors:
            if actor_room is None or not alive:
                continue
            if actor_room == room:
                if in_duct:                      # $8F31: same room, in a duct
                    return True
                continue
            if not in_duct and actor_room in neighbours:   # $8F3E: adjacent
                return True
        return False
    def _scan_trackers(self) -> None:
        """Re-arm or silence the tracker alarm — **[C $72F9/$72FC] D-150.**

        `reset_attack_state ($8C80)` **clears `$64B6`** and `check_6562
        ($8E32)` immediately re-arms it, back to back on every move pass. So
        the alarm is not an event that fires and lingers: it is a **latch
        recomputed from scratch**, armed only while a tracker is actually
        *held* (`resolve_char_display_loc` returns false for an item whose
        location byte is a room rather than `$A0 + slot`) and something is in
        range. Putting the tracker down therefore silences it on the next
        pass — the player's report that it kept tracking after being dropped
        was this recomputation missing.
        """
        # **DISC-348.** `$8E39` takes the two tracker instances in order
        # (`$82E9`, `$82EA`); one held in hand (`$8D71`: location `$A0`+slot)
        # either detects (`select_char_turn`, the alarm) or leaves its
        # holder's location as a reading (`$8E6E STA $656E`, `$8E84 STA
        # $656F`; `$8D8F` adds `$80` in a duct).
        armed = False
        readings: list[tuple[str, bool]] = []
        for item in self.state.items.values():
            if item.type_id != "tracker" or item.holder is None:
                continue
            crew = self.state.crew.get(item.holder)
            if crew is None or crew.holding != item.id or crew.room_id is None:
                continue
            if self._tracker_detects(crew):
                armed = True
            else:
                readings.append((crew.room_id, crew.in_duct))
        self.state.tracker_alarm = armed
        self.state.tracker_readings = readings
    def _use_tracker(self, user_id: str | None = None) -> OrderOutcome:
        """An explicit USE of a held tracker — the same scan, on demand.

        **D-129** established the tracker needs no USE order to work (the
        alarm is armed passively by `check_6562` whenever a move resolves);
        **D-150** replaces this routine's old ship-wide test with the ROM's
        real zone rule (`_tracker_detects`). Kept because USE remains a valid
        order for the item, and the ROM's own scan is what it should run.
        """
        user = self.state.crew.get(user_id) if user_id is not None else None
        if user is None:
            self.state.tracker_alarm = False
            return OrderOutcome.BLOCKED
        self.state.tracker_alarm = self._tracker_detects(user)
        return OrderOutcome.COMPLETED
    def _use_extinguisher(self, room_id: str) -> OrderOutcome:
        """Fire extinguisher: silence the room's damage alarm. **It does NOT repair.**

        **CORRECTED 2026-07-24 (D-044); the old behaviour was an invention.**
        It did `room_damage -= EXTINGUISHER_REPAIR`, i.e. repaired the ship.
        The real FIGHT FIRE handler (`$5889`, the ROM's only extinguisher
        code path) **never touches `$653F`** — the structural-damage
        accumulator — at all. Its only state writes are `$651C,X = 0` (the
        per-room damage *alarm stage*), `$5753,X = 0` (remove the special
        from the menu) and `$64D0 = 0`, then it prints "FIRE OUT" (`$5950`).

        And `damage_room_b ($5587)` only re-raises the alarm when
        `$651C,X == 0` **and** the raw damage is still `>= 4` — which it
        always is, because `$653F` only ever grows. So:

        * a room's structural damage is **permanent**; nothing in the game
          ever reduces it, and enough of it still breaches the hull;
        * the extinguisher is **recurring alarm-silencing**, not a repair —
          the alarm simply comes back on the next damage tick.

        Modelled with a real `state.room_alarm` latch (the `$651C` stage)
        instead of deriving the warning from `room_damage`.
        """
        damage = self.state.room_damage.get(room_id, 0)
        if damage <= 0 or not self.state.room_alarm.get(room_id):
            return OrderOutcome.BLOCKED  # no active fire/alarm to fight
        # `$58CA-$58D2`: STA $651C,X = 0 (alarm cleared) — and *only* that.
        # `room_damage` is deliberately left untouched.
        self.state.room_alarm[room_id] = 0
        return OrderOutcome.COMPLETED
    def _resolve_attack_order(self, crew_id: str, room_id: str) -> OrderOutcome:
        """Resolve an obeyed ``ATTACK`` (GAME_SPEC §5) against the Alien.

        Needs the Alien present in the crew member's room. FV-1.6 [C $4940]:
        damage is **deterministic per item** (``constants.ITEM_ATTACK_DAMAGE``) —
        there is no hit chance. The order outcome is always ``COMPLETED`` (the
        attempt was made) whether or not the item actually wounds. A kill in an
        *open* airlock room blasts the Alien out (win route 3); anywhere else
        it's a plain kill (win route 2).

        D-033: the net (entangle, no wound) and the tracker (+1 wound) are both
        **consumed outright** by this specific use (`clear_object_at_loc2` in the
        ROM, `constants.ITEM_DESTROYED_ON_ATTACK` here) — the item instance is
        removed from the world, not merely charge-decremented.
        """
        alien = self.state.alien
        crew = self.state.crew[crew_id]
        # **[C $4911-$4936] DISC-344** - checked again when the countdown runs
        # out: the Alien in the attacker's room (`$4919`) and duct state
        # (`$4927`), the attacker's health >= 2 (`$4936`); otherwise `$4921 ->
        # $4BD7` clears the order with no effect.
        if (alien is None or not alien.alive or alien.room_id != room_id
                or alien.in_duct != crew.in_duct
                or crew.health < constants.CREW_INCAPACITATED_BELOW):
            return OrderOutcome.BLOCKED
        item = self.state.items.get(crew.holding) if crew.holding is not None else None
        item_type_id = item.type_id if item is not None else None
        if item is None:
            return OrderOutcome.BLOCKED      # DISC-344: nothing in hand, no effect
        # **[C $4AB2-$4ACA] DISC-344 - the laser's and the extinguisher's
        # charge is tested and spent here, on ATTACK as on USE (one dispatcher).**
        if item.uses_left is not None and item_type_id in ("laser_pist", "fire_extng"):
            if item.exhausted:
                self._post_notice((constants.NOTICE_LASER_EXHAUSTED
                                   if item_type_id == "laser_pist"
                                   else constants.NOTICE_EXTINGUISHER_EMPTY
                                   ).format(name=crew.name))
                return OrderOutcome.BLOCKED                    # $4AB7 / $4B94
            item.uses_left -= 1                                # $4ACA DEC $4B37,X
        if item_type_id == "laser_pist" and not crew.in_duct:
            # `$4AE7-$4AED` then `remove_room_object $4BA8`: every item lying
            # in the room is destroyed by the shot (DISC-344).
            for iid in [i.id for i in self.state.items.values()
                        if i.holder is None and i.room_id == room_id]:
                del self.state.items[iid]
        result = resolve_attack(
            alien, item_type_id,
            damage_to_kill=(
                constants.UPDATED_ALIEN_DAMAGE_TO_KILL
                if self.weapon_breach_gates else constants.ALIEN_DAMAGE_TO_KILL
            ),
        )
        # **[C $4940/$4BE0, full disassembly §8.8] resolve_attack's own
        # banner - nothing showed this before now, a completed attack was a
        # state change nobody saw.** The ROM prints "HITS ALIEN" and then,
        # for the two destroyed-on-attack items, a second line naming what
        # broke (`$4B22`/`$4B1E`) - real sequential banners on real hardware.
        # The remake shows one row-24 line at a time (`_post_notice` simply
        # overwrites), so the more specific line wins where there is one.
        notice = constants.NOTICE_HITS_ALIEN
        if item is not None and item_type_id in ITEM_DESTROYED_ON_ATTACK:
            del self.state.items[item.id]
            crew.holding = None
            if item_type_id == "tracker":
                notice = constants.NOTICE_TRACKER_SMASHED
            elif item_type_id == "net":
                notice = constants.NOTICE_NET_USED
        self._post_notice(notice.format(name=crew.name))
        # Acid blood: a landed hit spills acid + firefight damage into the room
        # (full disassembly §8.6 — this is why shooting the Alien wrecks a room).
        # FV-2.6/D-027: the harpoon hits much harder than any other weapon here
        # too (+15 vs +6) — real per-item ROM behaviour, not a guess.
        # **[C $4A87-$4A97, $4AF0-$4B00] DISC-344 - room damage comes from the
        # harpoon (+15) and the laser (+6) only, and only fired on the surface
        # (`$4A13 LDA $6501,Y / BNE` skips it from a duct; the laser's duct
        # path `$4AD5-$4AE4` has no write). Every other wound leaves the room.
        if result.hit and not crew.in_duct and item_type_id in ("harpn_gun", "laser_pist"):
            amount = (
                ROOM_DAMAGE_PER_ATTACK_HARPOON
                if item_type_id == "harpn_gun"
                else ROOM_DAMAGE_PER_ATTACK
            )
            # **[C $4A87 / $4AF0] The ROM's PRE-ADD breach gate.** DEC-044:
            # ORIGINAL never applies this — `self.weapon_breach_gates` is
            # False there, so a landed hit always just adds, exactly the gap
            # DISC-258 recorded. UPDATED turns it on, retuned (DEC-044) so
            # the numbers that made DISC-289's sweep unwinnable no longer
            # apply here: a landed hit reads the room's *current* damage
            # first (`weapon_would_breach`, shared with `app.py`'s DEC-045
            # retreat-is-free check) and — like the ROM's own `JMP
            # hull_breach` — ends the game outright if it is already at/past
            # the gate, rather than adding and waiting for the general
            # post-add equality check in `advance()` to notice on some later
            # tick.
            if (self.weapon_breach_gates
                    and weapon_would_breach(self.state, room_id, item_type_id)):
                self._hull_breach()
            else:
                add_room_damage(self.state, room_id, amount)
        if item_type_id == "harpn_gun" and not result.killed:
            self._harpoon_backblast(crew, room_id)
        # **[C $4987/$49E8 -> $4C3F] DISC-335 - the hunt roll.** A hit the
        # Alien survives (anything but the harpoon) or an extinguisher use
        # jumps to `$4C3F`, the only place the hunt latch is ever set.
        if not result.killed and (
            (result.hit and item_type_id != "harpn_gun")
            or item_type_id == "fire_extng"
        ):
            self._hunt_roll()
        if result.killed:
            room = self.ship.rooms.get(room_id)
            airlocked = bool(
                room is not None
                and room.is_airlock
                and self.state.airlocks_open.get(room_id, False)
            )
            self.state.win_route = (
                WinRoute.ALIEN_AIRLOCKED if airlocked else WinRoute.ALIEN_KILLED
            )
            self.state.phase = GamePhase.WON
        return OrderOutcome.COMPLETED
    def _harpoon_backblast(self, crew: CrewMember, room_id: str) -> None:
        """The harpoon kills its firer and the room - **[C $4A02-$4AAA] DISC-346.**

        Only when the shot does not kill the Alien (`$49FB CMP #$32 / BCC`):

        * the firer: health 0, `$64A9` set, and `relocate_object_b $4B6F`
          destroys what they hold (`$4A02-$4A10`);
        * on the surface (`$4A13 LDA $6501,Y / BNE`), every slot 1-7 standing
          at the room's `$7935` - any duct flag - gets health 0 and loses its
          items, the flag set only for those it took from 2 or more
          (`$4A21-$4A4E`). **ROM quirk `$4A23 CPX $457F`:** the slot index is
          compared with the room number, so in rooms 1-7 the slot whose number
          equals the room's survives;
        * every item lying in the room is destroyed (`$4A73-$4A85`; from a duct
          the items in the duct cell, `$4A53-$4A6E`, which the remake has no
          place for);
        * `$64A3` and `$64FB` are cleared (`$4AA4`, `$4AA7`) and the pass ends
          through `reset_alien_turn` (DISC-331).
        No hunt roll follows. [?] PV-43: who else dies when it is fired from a
        duct (`$4A53` skips the crew sweep; the oracle has not run it).
        """
        def wipe(c: CrewMember, flag: bool) -> None:
            if flag:
                self.state.just_collapsed.add(c.id)                # $64A9
            c.health = 0
            c.alive = False
            for iid in list(c.carried):                            # $4B6F
                self.state.items.pop(iid, None)
            c.carried.clear()

        wipe(crew, True)                                           # $4A02-$4A10
        if not crew.in_duct:
            slugs = gamedata_snapshot.ROOM_SLUGS
            room_no = slugs.index(room_id) if room_id in slugs else -1
            for other in self.state.crew.values():                 # $4A21-$4A4E
                if other is crew or other.room_id != room_id:
                    continue
                if self._slot_of(other) == room_no:
                    continue                                       # $4A23 quirk
                wipe(other, other.health >= constants.CREW_INCAPACITATED_BELOW)
            for iid in [i.id for i in self.state.items.values()    # $4A73-$4A85
                        if i.holder is None and i.room_id == room_id]:
                del self.state.items[iid]
        alien = self.state.alien
        if alien is not None:
            alien.met_crew = False                                 # $4AA4
        self.state.selected_crew_id = None                         # $4AA7

    def _hunt_roll(self) -> None:
        """`$4C3F-$4CC6` - does the wounded Alien turn on its attackers?

        ::

            4C3F  $4781 = 0; list the crew in the Alien's room and duct state
                  with health >= 2 ($4C3C-$4C3E, the first three); for each
                  one whose pending action is ATTACK ($650C,Y = 2):
            4C73    +1 if composure $6571,Y >= 4
            4C80    +1 if the first item it holds is an extinguisher (8-11)
            4C9C  $4781 += $7D45[0] >> 2           ; the Alien's wounds / 4
            4CA8  JSR rng / CMP $4781 / BCC $4CB3  ; roll < $4781 -> hunt
            4CB5  STA $64A0 / STA $64B4            ; provoked, hunting
            4CC3  JSR raise_crowd_fear             ; the crew it lists: +1
            4CC6  JSR alien_ai_dispatch            ; and it decides at once

        `$4781` is scratch, rebuilt from zero here every time. The composure
        test uses `effective_composure`, the remake's `$6571`.
        """
        alien = self.state.alien
        if alien is None or alien.room_id is None:
            return
        attackers = {
            o.crew_id for o in self._orders_in_flight if o.type is OrderType.ATTACK
        }
        listed: list[CrewMember] = []
        threat = 0
        for c in self.state.crew.values():                  # slots 1-7, in order
            if not (c.alive and c.room_id == alien.room_id
                    and c.in_duct == alien.in_duct
                    and c.health >= constants.CREW_INCAPACITATED_BELOW):
                continue
            listed.append(c)
            if c.id not in attackers:
                continue
            if self.effective_composure(c) >= constants.HUNT_ROLL_COMPOSURE:
                threat += 1
            first = next((it for it in self.state.items.values()
                          if it.holder == c.id), None)       # $82E3 in order
            if first is not None and first.type_id == "fire_extng":
                threat += 1
        threat += alien.damage // constants.AGGRESSION_DAMAGE_DIVISOR
        if self.rng.randrange(constants.ALIEN_ROLL_SIDES) >= threat:
            return                                          # $4CB0 clear_char_action
        alien.provoked = alien.hunting = True               # $4CB5 / $4CB8
        # `raise_crowd_fear ($4CE8)`: the first three listed, composure 1-9, +1.
        for c in listed[:3]:
            if 0 < c.fear < constants.COMPOSURE_MAX:
                c.bump_fear(1)
        # `$4CC6 JSR alien_ai_dispatch`: with `$64B4` set, `$89AF` skips
        # `guard_6562` and the chooser runs now.
        begin_alien_action(self.ship, alien, self.rng, self.state)

    def _action_delay_for(self, crew: CrewMember) -> int:
        """`compute_action_delay ($4042)`'s value for this crew member."""
        return constants.action_delay(self._slot_of(crew), crew.health)
    def _apply_item_composure(
        self, crew: CrewMember, type_id: str, sign: int
    ) -> None:
        """Gaining or losing a weapon moves composure - **[C $45E7] D-181.**

        `scripted_event_check` fires on the *transition*: event code 2 when the
        held item changes (`$85B1`) and 3 when it is lost (`$4690`/`$8530`).
        It indexes `$45D3` by the item and either INCs once (`$4665`, effect 0)
        or twice (`$466B` jumping back to `$4662`, effect 1) - mirrored by
        `$4622`/`$4639` on the losing side. So the better the weapon, the more
        it steadies you, and the worse it feels to put down.

        The tracker, net and cat box are exempt (`$45D3` = `$FF`): `$45FD`
        routes the two tracker instances to their `$656E`/`$656F` bookkeeping
        instead, and the other two fall straight to an `RTS`.
        """
        delta = constants.ITEM_COMPOSURE.get(type_id)
        if delta:
            crew.bump_fear(sign * delta)
    def _charge_action_delay(self, crew: CrewMember) -> None:
        """Make the character busy after acting — **[C $4042] P2-7**.

        `compute_action_delay` runs before ATTACK (`$48FC`), USE (`$7B6E`) and
        GET/LEAVE ITEM (`$8460`), and **adds** its result to the character's
        own countdown rather than replacing it. The health term dominates: on
        2 health it is **+48 ticks** (~6 s at the measured main-loop rate), on
        3 it is +16, and from 4 up it is nothing — so a wounded crew member
        becomes markedly slow to do anything at all.
        """
        crew.step_timer += self._action_delay_for(crew)
    def _resolve_order(self, order: Order) -> OrderOutcome:
        """Validate and apply one order.

        1:1 fidelity: there is **no obedience gate** — the decoded program has no
        compliance roll on the order path (D-018: an ordered crew member walks to
        the written destination after their action-timer delay, regardless of
        fear). The old OBEY/DELAY/REFUSE PCS roll was an invention and is gone;
        fear's real effects (tempo, panic branch) are tracked in
        `docs/re/VICE_CHECKS.md` until a live capture calibrates them.
        """
        crew = self.state.crew.get(order.crew_id)
        if crew is None or not crew.alive:
            return OrderOutcome.INVALID
        if order.type in (OrderType.MOVE_TO, OrderType.GET_ITEM) and order.target is None:
            return OrderOutcome.INVALID
        return self._apply_order(order)
    def _process_orders(self) -> None:
        """Consume the order queue for one tick, re-queuing the survivors."""
        pending = list(self._orders)
        self._orders_in_flight = pending
        self._orders.clear()
        outcomes: list[tuple[Order, OrderOutcome]] = []
        for order in pending:
            outcome = self._resolve_order(order)
            outcomes.append((order, outcome))
            if outcome in SURVIVING_OUTCOMES:
                self._orders.append(order)
        self.last_outcomes = outcomes
    def _duct_step_target(self, crew: CrewMember, target: str) -> str | None:
        """``target`` as a **duct** step from ``crew``'s room, or ``None``.

        [C $779C / $81EF] P-5. A duct step is available when the target is one
        of the current room's compass neighbours **and** that room's grille has
        been removed (or burst open by the Alien). Returns ``None`` when the
        move is not a duct move, so the caller falls back to the surface graph.

        The ROM expresses this by handing the mover a destination with **bit 7
        set**; `$7373` strips it and raises `$6501,Y`.
        """
        if crew.room_id is None:
            return None
        # **P2-2, corrected 2026-08-02.** This used to convert a *surface* move
        # into a duct move whenever the target happened to be a duct neighbour
        # and the room's grille was open — so removing a grille and then
        # ordering an ordinary move silently put the crew member into the
        # ducting instead of the room they asked for. The ROM never does that:
        # entering the ducting is its own menu choice, "MOVE TO: GRILLE"
        # (`$8729` writes the label into the MOVE TO column `$046E`), handled
        # by `_use_grille`. A duct step is therefore only ever available to
        # someone **already inside** the ducting.
        if not crew.in_duct:
            return None
        if target not in self.ship.duct_exits(crew.room_id).values():
            return None
        return target
    def _use_grille(self, crew: CrewMember) -> OrderOutcome:
        """Cross this room's grille — **[C $86F0/$8729] P2-2**.

        Once a grille has been removed, `draw_grille_option` stops offering
        "REMVGRILLE" in the SPECIAL column and writes **"GRILLE"** into the
        **MOVE TO** column instead, so crossing it is a destination the player
        picks. It toggles the character between the room and the ducting at the
        same location — in, and back out again — which is also how the in-duct
        menu (`$81EF`, compass directions only) is escaped.

        Blocked while the grille is still in place: that is what REMVGRILLE is
        for, and the ROM simply does not draw the option (`$86FA BEQ`).
        """
        if crew.room_id is None:
            return OrderOutcome.BLOCKED
        grille = next(
            (g for g in self.ship.grilles if g.room_id == crew.room_id), None
        )
        if grille is None or not grille.is_open:
            return OrderOutcome.BLOCKED
        # The crossing is a move (`$650C` = 0, target `room + $80`): it lands
        # when the countdown runs out, through `dispatch_char_action $7244`.
        if crew.step_timer > 0:
            return OrderOutcome.IN_TRANSIT
        took = self._low_composure_turn(crew)           # $5170 first (DISC-341)
        if took is not None:
            return took
        if crew.in_duct:
            # **[C $7271-$72A2] DISC-340 - coming out.** A room already
            # holding 3 surfaced slots refuses the move (`$728F`, 32 passes);
            # otherwise `$7297 LDA $6501,Y / BNE` then `$729C ADC #$01 / $72A2
            # STA $7D55,Y`: leaving the ducts gives +1 composure, uncapped.
            if self._surfaced_slots_in(crew.room_id) >= constants.DISPATCH_ROOM_FULL:
                crew.step_timer = constants.REFUSED_MOVE_TICKS
                return OrderOutcome.IN_TRANSIT
            crew.in_duct = False
            crew.fear += 1
            return OrderOutcome.COMPLETED
        # **[C $7337-$738D] DISC-340 - going in.** Refused (`$728F`, 32 passes)
        # when another crew member with health >= 2 is already in the ducting
        # there (`$7337-$735B`), or when the effective composure is below 2
        # (`$7366 LDA $6571,Y / CMP #$02 / BCS`). The entry costs 1 only when
        # the effective composure is >= 2 and the base is not 0 (`$737E-$738D`).
        # The same `$7337-$735B` slot scan as a duct step: a body lying in
        # that cell is found (`$7352 STY $6509`, DISC-362) until someone up
        # turns up later in slot order and refuses the entry.
        blocked = False
        for c in self.state.crew.values():
            if c is crew or not c.in_duct or c.room_id != crew.room_id:
                continue
            if c.health >= constants.CREW_INCAPACITATED_BELOW:
                blocked = True
                break
            self.state.corpse_found = c.id
        effective = self.effective_composure(crew)
        if blocked or effective < constants.DUCT_ENTRY_COMPOSURE_GATE:
            crew.step_timer = constants.REFUSED_MOVE_TICKS
            return OrderOutcome.IN_TRANSIT
        crew.in_duct = True
        if crew.fear > 0:
            crew.bump_fear(-constants.DUCT_ENTRY_COMPOSURE_COST)
        return OrderOutcome.COMPLETED
    def _action_base_ticks(self, order: Order, crew: CrewMember) -> int:
        """The base duration an order arms `$64EE,Y` with, before the delay.

        **[C] D-168.** Each action code loads its own literal or table entry
        and *then* lets `compute_action_delay` add the per-slot and per-health
        terms on top::

            MOVE        $7B69  LDA #$40      (64)
            REMVGRILLE  $845A  LDA $403A,Y   (80-180, D-166)
            ATTACK/USE  $48F7  LDA #$28      (40)
        """
        if order.type is OrderType.REMOVE_GRILL:
            return constants.grille_action_ticks(self._slot_of(crew))
        if order.type is OrderType.ATTACK_ANDROID:
            return constants.ATTACK_ANDROID_TICKS                 # $5422, flat
        if order.type in (OrderType.ATTACK, OrderType.USE):
            return constants.ATTACK_ACTION_TICKS
        return constants.MOVE_ACTION_TICKS
