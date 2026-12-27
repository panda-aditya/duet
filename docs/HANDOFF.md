# Handoff, 25 December 2026

## Project authorship and AI use

Aditya Panda came up with Duet's choreography idea and wrote the RTL, assembler, and firmware. Claude helped plan and refine the design and wrote the proofs, tests, and documentation. GPT-6.3 Astra independently reviewed the repository.

## Start here

```sh
make -C test                # expect TESTS=107 PASS=107; about 16 minutes
make -C test SRAM=ihp       # same suite on IHP's memory model
```

Run it this way, in one process, before every push. Tests run one by one can hide what one leaves behind for the next: on 25 Dec
`frame_gives_up_among_flags` failed on GitHub only, because an earlier test had left a pull-down on. `Bench.start` clears it now.

## The competition

- Due 18 Jan 2027, 11:59 pm AoE = 19 Jan, 5:29 pm IST. About four designs get made. One entry per team.
- Needs: public repo with RTL and tests, passing GDS and precheck, architecture and ISA docs, an assembler
  with example programs, and a verification write-up. The submission form is not up yet. The repo is public since 25 Dec.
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

**What sets Duet apart: the understudy.** A thread that plays A or B but has quit is silent, and knows T, the samples and the place in the program as well
as the parties do. So it can take over in the middle of a message, from firmware alone (`clr.B` after `quit.B`). It has to be started as an A or
a B for that: `clr` doesn't give a thread with the monitor role a part.

- `fw/i2c_understudy_b.duet`: the understudy says everything the target says, a moment later: every acknowledge and every 0. The lines are open
  drain, so two that pull are as good as one, and a target that dies, in a write or a read, in a bit or an acknowledge, leaves no trace on the bus.
  Its host hears every byte written, so it can keep a copy of the registers and give the reply to the next read beforehand.
- `fw/i2c_understudy_a.duet`: the controller dies and leaves the target holding SDA low, so the bus is stuck. The understudy knows how many bits
  the target still has to send, clocks exactly those, refuses the next byte and sends a STOP. It acts only when the clock has been high for d3
  with SDA low: a bus with both lines high isn't stuck, and then it stays out.
- `fw/modbus.duet`: the same on an unrelated bus. A Modbus RTU device falls silent in the middle of its reply; the understudy, which holds the same
  reply, compares every bit on the line with its own, holds every 0 through the middle of the bit as well, and carries on alone from the first 0
  that is missing. The CRC comes out right.

None of the 150 entries' READMEs searched on 24 Dec describes this. The nearest: RelWire's agents give a role up in mid-message, but don't take one;
dhruvauppaluri's answers for a device after it was unplugged, from the next message on; wirelingo reloads one core while others run.
fonsResearch's monitor already says which side broke the protocol, so don't claim that. These are their own descriptions; their code was not read.

**Also unclaimed in those READMEs: one program as USB host, device and silent analyser.** USB by itself is not new here: by their own account
Nuntius models full speed, dhruvauppaluri's enumerates, escapement ran it on an FPGA, and kdp1965 and varrahan have low speed.

What may also set Duet apart, not yet checked against them: all parties proved to hold the same T, samples and F after every
step, with `LATE` exactly when one can't; the proof that no thread can disturb another; an assembler that refuses programs whose parties
could part unnoticed.

## What works

| Result | How to reproduce |
|---|---|
| UART, SPI (all modes), I2C, CAN 2.0A, 1-Wire, PS/2, JTAG, SWD and 1 to 8 bit words, one image each for every role | `make -C test` |
| Each program agrees with independent Python devices, on the side of A and on the side of B | same |
| SPI at 10 MHz as controller and between threads, 7.5 MHz against an outside controller | tests `spi_fast_*` |
| CAN: stuffing, CRC, acknowledge, arbitration won and lost, requests; 125 and 250 kbit/s, nodes 0.1% off | tests `can_*` |
| **USB at low speed (1.5 Mbit/s) and full speed (12 Mbit/s)**, one image as host, device and analyser: the first steps of enumeration (reading the device descriptor and giving an address, not a configuration) by an outside host and of an outside device, NAK, bad CRCs, timeouts, a bus reset, noise and cut packets. As a device it answers 2 bits after a packet at low speed and 5.2 to 6.0 at full speed, of 6.5 allowed | tests `usb_*` |
| Full speed from a far end 0.25% off speed, low speed 1.5% off | tests `usb_listen_*` |
| HDLC frames with NRZI, 2% off speed, aborts at seven places | tests `hdlc_*` |
| I2C understudies: a target or a controller dies at any of many moments, also with stretching, a reboot or a silent host. Without one, the next message is lost after 7 of 22 deaths of a controller in a read and 3 of 3 in an acknowledge | tests `understudy_*`, `a_dead_controller_blocks_the_bus` |
| The same in 29 circumstances, with a death at every 61st clock of the message: see "How far the understudies go" | `test/understudy_sweep.sh 61`, about an hour |
| Modbus RTU: a device (reads, a write, an exception, others' and damaged requests), and an understudy that completes the reply of one that goes silent at 21 different moments | tests `modbus_*` |
| **Isolation, proved:** nothing that threads 1-3 or the host's traffic with them do can change any register, queue or pin drive of thread 0. Given that they leave its program words alone and don't drive the pins it listens to | `cd formal && sby -f isolation.sby prove cover` |
| **Lockstep, proved for one step at a time:** A, B and a monitor that start a step together end it with the same T, samples and F. Exactly the parties that come too late are `LATE`, every party drives what it should on every clock, and T, F and the sample are what the instruction asks for. For edge, set, put, get and chk, within the bounds at the top of formal/lockstep.sv | `formal/cases.sh edge` (or set, put, get, chk): 53 cases each |
| The same for all of those, and for offers and bursts of 1-3 bits (for a burst's data only that the parties agree), by simulation of every start time within the bounds with random data | `formal/lockstep_sim.sh` |
| The checks notice bugs: 32 of 32 planted ones give a counterexample | `formal/mutants.sh` |
| The assembler refuses a program whose parties could take different paths | `python3 tools/test_duetasm.py` |

**How far the understudies go** (25 Dec, `test/understudy_sweep.sh 61`, 9460 simulated deaths, rests and STOPs, 81 of them without an understudy to compare; rests and STOPs at every bit):

| Scenes | Moments | Outcome |
|---|---|---|
| target dies: write, read, 100 kHz, it stretches the clock before a byte or an acknowledge, it reboots during or after the write | 3843 | the controller noticed none |
| target dies at 390 kHz | 345 | noticed none, but `LATE` in 125: the edge of its speed range |
| target acknowledges late, or refuses the last bytes | 863 | the controller sees no error, also where it should have; in 41, `FAULT` though the target lived |
| target dies in a read and its host never gave the reply | 380 | 161 with wrong data or a NACK, as without an understudy. The clock is never held, the next write works |
| target dies in a read and reboots in the middle of it | 380 | 31 with wrong data: it is back without its pointer and talks over the understudy |
| controller dies: reads, writes, another device's messages, stretching, a slow bus | 2014 | the bus was free again every time; `LATE` in 64, where it died just after an edge |
| live controller rests for less than d3, or with the clock low | 162 | stayed out |
| live controller rests for longer than d3 with the clock high | 81 | stepped in at 18, message lost at 3 |
| live controller sends a STOP out of turn | 81 | stepped in at 3, all in an acknowledge; 39 messages are lost, and 40 without an understudy |
| Modbus device dies in its reply, exact or 1% off speed | 1230 | the controller noticed none |

Gate level: the tests run some 30 times slower on the gates than on the RTL. The `gl_test` job therefore runs the representative set in test/Makefile;
`test/gates.sh NETLIST PDK_ROOT [jobs] [pattern]` runs all of them here, side by side.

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
- Having an independent developer write another protocol using only `docs/isa.md` would better test whether the documentation is sufficient.

## Layout

**The design with the frame unit**, commit 4283277, **passes Tiny Tapeout's own build, all ten checks of its precheck and its gate-level job**: GitHub run
51675125234, 25 Dec. Clean at 60 MHz in every corner. LibreLane 3.1.0 run on our own computer gives the same netlist, byte for byte.

| | 4283277, the one to submit | 4b383e4, the build before (run 51649892760) |
|---|---|---|
| `GRT_DESIGN_REPAIR_MAX_SLEW_PCT` | 45 | not set |
| Setup slack at 60 MHz | slow +1.19 ns, typical +6.8, fast +9.8 | slow +0.45 ns, typical +6.4, fast +9.7 |
| Hold slack, after 0.25 ns of clock uncertainty | slow +0.40 ns, typical +0.16, fast +0.02 | slow +0.53 ns, typical +0.23, fast +0.05 |
| Routing, LVS, antennas, load | clean | clean |
| Power | all shapes on VPWR and VGND connected; IR drop below 0.4 mV | same |
| Slowest edge, of 2.5 ns allowed | 1.71 ns | 2.5016 ns, at one pin in the slow corner |
| Pins in the slow corner over our own 1 ns target | 26 | 122 |
| Pin to pin, with 10 ns for pads and multiplexer | typical 13.9 ns, slow 16.3, up to 17.6 with a heavy load, of a 16.6 ns clock | same |
| Area, memory included | 56% of the core | 53% |

The slowest edge of 4b383e4 is on a wire that the detailed router took the long way round (765 um for 165), which the repair before it can't foresee. The
setting tells that repair to leave more room. It is luck as well: 20 and 30 gave edges of 2.84 and 3.14 ns on other wires. The hardware is the same in both.

metrics.csv shows 13579 power grid violations. That count is from the check before Project.ExtendPowerStripes connects the memory, as in the organisers'
SRAM example; the check that counts is the one on the finished layout, in the log of Project.IRDropReport.

Its gates pass the 37 tests run on them with `test/gates.sh`, USB, HDLC and Modbus among them, and the 11 of GitHub's `gl_test`. The understudies' programs and tests changed after that, on 25 Dec, and all 15 of their tests pass on the same gates: `test/gates.sh NETLIST PDK_ROOT 9 'understudy|dead_controller'`, over an hour.

It took synthesis module by module (below), density 50%, and a hold margin of 0.1 ns after global routing: with 0.05, seven paths failed hold by up to 0.036 ns.

**The design before the frame unit**, tag `safe-60mhz`: the fallback. 60 MHz closes in every corner, on GitHub run 51543242748 (commit 78b8c0d: the tag's hardware, other comments and formal-only code).

| | |
|---|---|
| Setup slack at 60 MHz | slow +0.74 ns, typical +6.6, fast +10.0 |
| Hold slack | slow +0.41 ns, typical +0.16, fast +0.03 |
| Routing, LVS, antennas, load | clean; all shapes on VPWR and VGND connected; IR drop below 0.4 mV |
| Slowest edge | 1.80 ns; the library allows 2.5. 96 pins in the slow corner miss our own 1 ns target |
| Pin to pin, with 10 ns for pads and multiplexer | typical 13.4 ns, slow 15.4 ns, up to 18 ns with a heavy load, of a 16.6 ns clock |

It passes Tiny Tapeout's precheck, and so did the same design at 50 MHz (run 51543234810, 1.5 ns to spare). `viewer` failed because the repo was still private.
Its gates pass the 26 tests run on them with `test/gates.sh` (GitHub's own `gl_test` job was too slow to finish and was cancelled). `only_a_and_b_drive` failed at first:
the test loaded a program over one that was still running. It now stops the thread first.

What it took, in order: density 40% and synthesis for area (routing), the measured wire capacitance (13 ns), and repair after
global routing (1 ns). Raising the fan-out limit from 10 to 32 instead failed on setup.

## Decisions made on the way

- **LATE is now honest.** An observer that finds an edge already there used to take a wrong T silently. It raises `LATE`.
  An edge that a party makes late counts from when it was made.
- **Burst unit** (`stream`, `burst`): a small state machine per thread. It keeps the A/B/monitor meaning.
- **Frame unit** (`frame`): frames with the clock in the data. The framing (stuffing, NRZI, flags or a pair with both lines low) is in
  hardware; PIDs, addresses, handshakes, CRC polynomials and turnaround are in the program. The queues grew from 4 and 8 to 16 words for it.
- **IR-drop check.** The SRAM's LEF blocks Metal4 where the GDS has none, and OpenROAD since 26.4 calls every power
  stripe across it a short. librelane_plugin_sram_irdrop.py runs the check on a scratch copy without that blockage, after comparing
  the LEF with the GDS. The LEF, the GDS and everything delivered are untouched. The organisers have not ruled on
  this: TinyTapeout/ttihp-cmos5l-sram-example issues 1, 3 and 4.
- **SWD samples B's bits on the falling edge**, not the rising one that changes them.
- Synthesis for area, and at first density 40%: at 60%, and with synthesis for speed, Metal3 is too full to route.
- **Each module is synthesised by itself** (`SYNTH_HIERARCHY_MODE`). With the frame unit, density no longer helped: the first global routing left 18,900 to 22,300
  overflows at 50, 60 and 72%. Flattened first, logic is shared between the threads, so placement mixes them and their wires cross the middle of the chip.
  Module by module, 113 were left at 50% and 704 at 65%. The fallback had 2,321 and routed clean.

- **Audit, 24 Dec.** GPT-6.3 Astra independently reviewed the whole project and reported 31 findings. Fixed in hardware: monitors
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
- **Third audit, same day**, of the frame unit alone, before any layout with it: about 25 points, nearly all right. The receiver was reworked.
  Bits now wait until it is sure that they are data, so a last bit that hubs have stretched is dropped, and a scrap between flags never becomes a byte.
  It listens on after a closing flag, so frames may share one. It tells a bus reset from noise, checks the PID, and every frame ends or times out. Also fixed:
  a stop in mid-byte left a byte behind; a byte that came just as the queue ran dry was lost; a sender could take earlier noise for its own frame, and
  waited up to 32768 clocks too long for a late message; data that found no room was acknowledged; the assembler missed three ways to part.
  Stopping a running thread now empties its transmit queue. Tests: `frame_*`, `usb_*`, `hdlc_*`; all but a few of the points have one.
- **Fourth audit**, of that rework: 15 more points, most of them right. In hardware: a sender on a stuck line and a timeout among endless flags never ended;
  both lines high ended a packet well; an abort looked like a bus reset; the gap between two queued HDLC messages looked like a bad frame; parties that
  reached a timeout late got another T. In fw/usb.duet: a bus reset between a token and its data went unreported. Each has a test that fails on the
  hardware before. Not changed, but in docs/isa.md: F is private for a party whose queue overflowed.
- **Fifth review, 24 Dec**, by the same model, of both chips side by side with the new one's first finished layout. It recommends the new chip once
  it passes, and the fallback otherwise. Fixed in hardware: a USB device could acknowledge a packet and then have no room for the note that says so (a frame now leaves the
  queue's last place free); a party that looked for a packet more than 8 bits after T could time out alone, or take a packet the others had given up on, without
  `LATE`; both lines high inside a packet went unnoticed. In fw/i2c_understudy_a.duet: a repeated START woke the understudy. Tests, all failing before:
  `usb_ack_means_accepted`, `frame_near_the_deadline`, `frame_with_both_lines_high`, `understudy_after_a_repeated_start`. Left alone: a packet whose last six
  bits are 1s is taken without the stuffed 0 that should follow; its CRC still has to be right. Claims it called too strong are toned down here, in README.md and in docs/info.md.
- **Wire capacitance.** The technology LEF gives half of what extraction finds, so the first netlist that routed was
  far too weak (13 ns short in the slow corner). src/config.json now sets the measured value.

## Known limits

1. SPI at 10 MHz is the ceiling at 60 MHz. No Ethernet: 10BASE-T is Manchester at 20 Mbaud, 3 clocks per half bit.
   USB at full speed: data packets of up to 8 bytes (docs/info.md), and a monitor's queue overflows if the traffic doesn't pause. The
   microcontroller keeps the data toggles and descriptors, queues one IN packet at a time and again if no ACK came, and as a host sends the
   frame starts or keep-alives. The program checks a token's PID and last two bytes, not its length: a token with an extra byte before them passes.
   What follows an OUT token is taken for data if its CRC is right, whatever its PID.
   No PRE, so no low-speed device behind a full-speed hub. Not tested: isochronous packets, real cables.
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
9. Under Icarus 12, IHP's cell models show X on every flop: the `delayed_*` nets of their timing checks stay undriven. It is not the design.
   `test/gates.sh` runs the tests on a copy of the models without those nets. GitHub's own gate-level job uses Icarus 13 and the models as they are.
10. I2C understudies. The target's can't tell a dead target from one that refuses, and acknowledges for both: use it for targets that never refuse.
    A target that acknowledges later than d1 + d3 after the clock falls also raises `FAULT`, though it lives. For reads it is as good as its host's copy
    of the registers: where that has a 0 and the target sends a 1, the controller reads 0. Without a reply from its host it stays out of the read, and a
    dead target shows there. A target that comes back to life in the middle of a read has forgotten its pointer and talks over the understudy.
    d1 + d3 has to be longer than the target and the controller hold their data after the clock falls, and the clock has to stay low for 32 clocks
    after that: so one setting doesn't fit 100 and 400 kHz. A device that shorts a line can't be helped.
    The controller's: a live controller that rests longer than d3 with the clock high and SDA low is taken for dead. A STOP in the middle of an
    acknowledge isn't recognised. Its image serves the understudy and monitors only. It may be `LATE` when the controller dies within a few clocks of an edge.
11. Modbus understudy: it needs the same reply as the device, before the device begins. A live device that sends a 1 for the understudy's 0 is taken for
    dead. At most 288 kbit/s. The controller's side is not in the image, and the assembler's check is off for all of it (`.apart`).
12. No FPGA run. Nothing measured on hardware.

## Next steps

1. The design with the frame unit passes the official build, the precheck and the gate-level tests: it is what to submit. The commit that is submitted needs
   an official run of its own, so freeze the design first. The fallback stays under the tag `safe-60mhz`.
2. Optional: improve the design where it helps the entry. Credit any similar designs that inform changes and follow their licences.
   After any hardware change, rerun the tests, proofs and layout.
3. **Write-up.** Aditya will write the submission after the design is final, by 16 Jan, leaving two days' margin.
4. Before submitting: make the repo public, enable Pages (the `viewer` job needs it), fill in the submission form.

## Decided by Aditya, 24 Dec

- Solo entry.
- The name Duet, the author line "Aditya Panda" and the top module `tt_um_panda_aditya_duet` stay.
- No FPGA board, so no hardware demo. The write-up should say that everything is simulation, proof and layout.
- The write-up comes after the design is finished, and so does making the repo public.