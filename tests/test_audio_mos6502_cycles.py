"""PV-46: the intro's 6502 core counts NMOS cycles."""

from alien_remake.audio.mos6502 import Cpu, MemoryBus


def _run(code: bytes, steps: int, **regs: int) -> Cpu:
    bus = MemoryBus()
    bus.load(0x1000, code)
    cpu = Cpu(bus)
    cpu.pc = 0x1000
    for name, value in regs.items():
        setattr(cpu, name, value)
    for _ in range(steps):
        cpu.step()
    return cpu


def test_the_players_gate_sequence_is_26_cycles() -> None:
    # $9135 STA $D404 .. $9149 STA $D404: LDA abs/STA abs x2, LDA #, STA, STA
    code = bytes.fromhex("8D04D4" "ADD791" "8D00D4" "ADD991" "8D01D4" "A921" "8D12D4" "8D04D4")
    cpu = _run(code, 1)
    start = cpu.cycles
    for _ in range(7):
        cpu.step()
    assert cpu.cycles - start == 26


def test_branch_and_page_cross_penalties() -> None:
    assert _run(bytes.fromhex("F002"), 1).cycles == 2           # BEQ not taken (Z clear)
    cpu = _run(bytes.fromhex("A901" "D000"), 2)                  # LDA #1; BNE +0 taken
    assert cpu.cycles == 2 + 3
    assert _run(bytes.fromhex("BDFF10"), 1, x=1).cycles == 5     # LDA abs,X across a page
    assert _run(bytes.fromhex("9DFF10"), 1, x=1).cycles == 5     # STA abs,X always 5
    assert _run(bytes.fromhex("EE0020"), 1).cycles == 6          # INC abs
    assert _run(bytes.fromhex("200010"), 1).cycles == 6          # JSR
