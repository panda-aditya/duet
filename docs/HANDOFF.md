# Handoff, 24 December 2026

## Start here

```sh
make -C test                # expect TESTS=59 PASS=59; a few minutes, CAN is slow to simulate
make -C test SRAM=ihp       # same suite on IHP's memory model
```

## The competition

- Due 18 Jan 2027, 11:59 pm AoE = 19 Jan, 5:29 pm IST. About four designs get made. One entry per team.
- Needs: public repo with RTL and tests, passing GDS and precheck, architecture and ISA docs, an assembler
  with example programs, and a verification write-up. The submission form is not up yet. The repo can stay private until then.
- Reprogrammability is the main criterion. Novel architecture, verification and a readable write-up also count.
- AI use is allowed and must be described: docs/ai-use.md.

## The idea, and why this one

A program is a choreography: it states the whole exchange, and each thread plays A, B or monitor from the
same words. That gives a controller, target and bus analyser for the price of one program.

Strong public entries already cover the obvious ground, so don't compete on it:

| Entry | Already does |
|---|---|
| MarcosAsh/protocol-emulator | deadline registers; the chip refuses firmware whose timing it can't prove; FPGA-tested on 14 unseen protocols |
| TeslaCoilerOW/ttihp-protocol-emulator | four isolated engines, per-program timing certificates, netlist equivalence |
| kdp1965/ihp-um-janestreet-prism | Verilog state machines compiled to tables, CAN, 10BASE-T, USB low speed, VGA |
| varrahan/protocol-emulator | USB low-speed and 10 Mbit Ethernet packet engines |

**One program for every role is not new, and the write-up must not say it is.** A second search on 24 Dec (keywords in the
READMEs of 213 repos found on GitHub, then the closest ones read) found other entries built on it:

| Entry | The same idea, and what else it has, by its own README |
|---|---|
| lblommesteyn/relwire (commits from 3 Oct) | one binary, the role is a register, for controller, target and observer; names choreographic programming as its root; timing certificates |
| Parthiv191/JS-ASIC | one owner-labelled program for controller, target or monitor; 29 protocols; FPGA runs; passes precheck at 40 MHz; learning bus fuzzer |
| Watcher-ux/protoemu-lab-b | one program for A, B or monitor, with proofs that both ends agree; two messages on one wire. It also cites work from 2002 and 2026 |

What may still set Duet apart, not yet checked against them: all parties proved to hold the same T, samples and F after every
step, with `LATE` exactly when one can't; the proof that no thread can disturb another; an assembler that refuses programs whose parties
could part unnoticed.

## What works

| Result | How to reproduce |
|---|---|
| UART, SPI (all modes), I2C, CAN 2.0A, 1-Wire, PS/2, JTAG, SWD and 1 to 8 bit words, one image each for every role | `make -C test` |
| Each program agrees with independent Python devices, on the side of A and on the side of B | same |
| SPI at 10 MHz as controller and between threads, 7.5 MHz against an outside controller | tests `spi_fast_*` |
| CAN: stuffing, CRC, acknowledge, arbitration won and lost, requests; 125 and 250 kbit/s, nodes 0.1% off | tests `can_*` |
| **Isolation, proved:** nothing that threads 1-3 or the host's traffic with them do can change any register, queue or pin drive of thread 0. Given that they leave its program words alone and don't drive the pins it listens to | `cd formal && sby -f isolation.sby prove cover` |
| **Lockstep, proved for one step at a time:** A, B and a monitor that start a step together end it with the same T, samples and F. Exactly the parties that come too late are `LATE`, every party drives what it should on every clock, and T, F and the sample are what the instruction asks for. For edge, set, put, get and chk, within the bounds at the top of formal/lockstep.sv | `formal/cases.sh edge` (or set, put, get, chk): 53 cases each |
| The same for all of those, and for offers and bursts of 1-3 bits (for a burst's data only that the parties agree), by simulation of every start time within the bounds with random data | `formal/lockstep_sim.sh` |
| The checks notice bugs: 23 of 23 planted ones give a counterexample | `formal/mutants.sh` |
| The assembler refuses a program whose parties could take different paths | `python3 tools/test_duetasm.py` |

CI runs the tests on every push. `gh workflow run formal` runs the proofs, about half an hour.

## Protocols nobody planned for

The brief's real test. On 24 Dec, with `src/` frozen (tree `fde2706`), two protocols were added that share neither clocking
nor coding with the others: WS2812 (the pulse width is the bit) and DALI (Manchester, 1200 bit/s). Both work as sender, listener and
monitor without a change to the hardware or the assembler: tests `ws2812_*` and `dali_*`. What it showed:

- Both end a frame with silence. The assembler can't follow parties past a timeout, so these programs run in `.apart`: `LATE` still
  guards their timing, but the shared-branch check doesn't cover them.
- A WS2812 listener needs 1.2 us per bit. A pulse missed at a byte boundary raises no `LATE`; the check at the end of the frame
  gives `FAULT`.
- docs/isa.md did not say that `pull` fills both halves of `o`. It does now.
- The same author wrote these programs and the chip. Somebody else writing one from docs/isa.md alone would be a better test.

## Layout

@@LAYOUT@@

## Decisions made on the way

- **LATE is now honest.** An observer that finds an edge already there used to take a wrong T silently. It raises `LATE`.
  An edge that a party makes late counts from when it was made.
- **Burst unit** (`stream`, `burst`): a small state machine per thread. It keeps the A/B/monitor meaning.
- **IR-drop check.** The SRAM's LEF blocks Metal4 where the GDS has none, and OpenROAD since 26.4 calls every power
  stripe across it a short. librelane_plugin_sram_irdrop.py runs the check on a scratch copy without that blockage, after comparing
  the LEF with the GDS. The LEF, the GDS and everything delivered are untouched. The organisers have not ruled on
  this: TinyTapeout/ttihp-cmos5l-sram-example issues 1, 3 and 4.
- **SWD samples B's bits on the falling edge**, not the rising one that changes them.
- Density 40% and synthesis for area: at 60%, and with synthesis for speed, Metal3 is too full to route.

- **Audit, 24 Dec.** An independent review of the whole project gave 31 findings. Fixed in hardware: monitors
  and parties that quit could drive pins; offsets on a T far ahead or far behind fired at the wrong time without `LATE`;
  LSB-first streams returned the wrong byte; a full transmit queue lost words silently; reset release was not synchronised;
  a long pause could stall a stream; a status clear could swallow a new error. Tests in the section "corners of the
  hardware" in test/test.py cover all but the last. Fixed in the assembler: four ways for
  parties to part unnoticed. Fixed in the programs: everything but the points marked (audit) below.
- **Second audit, same day**, of those fixes: 24 more points, and 7 slips in the docs. In hardware: T that had been dragged along could still be
  read or timed from without `LATE`; a word that arrived just as the host took one from a full queue was lost; reset needed
  a clock to take the design off the pins. In the proofs: a drive at the wrong moment, or a needless `LATE`, went unnoticed.
  In the programs: CAN could start early, or inside another node's frame; the SWD target was only good for 350 kHz.
  All fixed but the rest of limits 3 and 4. `spi_fast_short_deselect` passes on the old hardware as well: nothing shows the
  bug it was written for, a burst whose end was missed while it handed over a byte.
- **Wire capacitance.** The technology LEF gives half of what extraction finds, so the first netlist that routed was
  far too weak (13 ns short in the slow corner). src/config.json now sets the measured value.

## Known limits

1. SPI at 10 MHz is the ceiling at 60 MHz. No USB or Ethernet: they need line coding and faster sampling.
2. Lockstep is proved per step and within bounds (offsets up to 6 clocks, start times within 8). That a whole program stays
   in step is an argument from there, on paper, resting on the assembler's checks. Timeouts, `stream` and queues are only
   tested. (audit)
3. A burst reached after its clock's second edge goes wrong without `LATE`. Programs must leave time (docs/isa.md).
4. CAN: no 29-bit identifiers, no error frames, and it only synchronises at the start of a frame, so nodes must agree
   within about 0.1%. At 250 kbit/s it samples mid-bit. A sender never acknowledges the frame it lost to: a complete
   node is an A and a B thread on the same pins, and as that B acknowledges its own A too, such a node can't tell whether
   anyone else is there. (audit)
5. JTAG, device side: plays back the bits it is given on every clock. It has no TAP state machine, so it drives TDO outside
   the shift states too, and must be the only device on the line. (audit) Whole bytes only.
6. PS/2: keyboard to host only. SWD: at most 500 kHz with an outside debugger, no multi-drop; the JTAG-to-SWD sequence has to be sent with jtag.duet.
7. Threads that talk to each other over a pin need the signal to go out and back in within one clock. See "Clock" in
   docs/info.md. (audit)
8. `offer` handles the end of a frame, but nothing aborts a thread stuck in a broken one. The host must stop it.
9. If IHP's cell models show X on every flop under Icarus 12, it is the `delayed_*` nets in their timing checks, not the design.
   A copy with those nets renamed and the specify blocks removed works. Newer Icarus may not need it.
10. No FPGA run. Nothing measured on hardware.

## Next steps

1. A layout that passes timing, precheck and the gate-level tests (see Layout).
2. Decide what sets Duet apart, now that its central idea turns out to be shared (see "The idea"). Read the three closest
   entries' code and proofs before claiming anything against them.
3. **Write-up**, in Aditya's own words, once the design is finished, with the design understood well enough to defend.
   By 16 Jan, then two days' margin.
4. Before submitting: make the repo public, enable Pages (the `viewer` job needs it), fill in the submission form.

## Decided by Aditya, 24 Dec

- Solo entry.
- The name Duet, the author line "Aditya Panda" and the top module `tt_um_panda_aditya_duet` stay.
- No FPGA board, so no hardware demo. The write-up should say that everything is simulation, proof and layout.
- The write-up comes after the design is finished, and so does making the repo public.
