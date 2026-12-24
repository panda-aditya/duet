# Handoff, 24 December 2026

## Start here

```sh
make -C test                # expect TESTS=12 PASS=12, about 30 s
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

I searched these four and arshadri/ips-janestreet-competition for the choreography idea and found nothing.
That was a keyword search of five repos, not of the whole field. Search again before the write-up claims novelty.

## What works

| Result | How to reproduce |
|---|---|
| UART, SPI mode 0 and I2C (repeated START, stretching, NACK) as A and B; UART, SPI and I2C also with a monitor | `make -C test` |
| Each program agrees with an independent Python device model (the I2C target only with Duet's own controller) | same |
| All roles hold the same T, to the clock, after every edge | test `roles_agree_on_time` |
| A UART's edges don't move when three other threads run | test `isolation` |
| Program sizes: UART 16 words, SPI 26, I2C 79, of 1024 | `tools/duetasm.py` |
| About 16,200 standard cells, 0.23 mm2, plus a 0.08 mm2 memory macro, of about 1.0 mm2 | yosys 0.33, typical corner, before layout |
| The suite also passes on the synthesised gate netlist: 11 pass, 1 skipped (it reads internal signals) | needs the model patch in "Known limits" 5; TT's `gl_test` job will do this on the laid-out netlist |

Longest logic path is about 4.4 ns at the slow corner from ABC, with **no wires**. The memory takes
about 7.3 ns more to read at that corner, but goes straight into a register, so it is a separate path.
It suggests 60 MHz (16.7 ns) is realistic but it is not a timing result.

## What has not been done

- **No layout.** The GDS flow and precheck have never run. src/config.json, src/pdn_cfg.tcl, odb_stripes.py and
  librelane_plugin_sram_pdn.py are adapted from TinyTapeout/ttihp-cmos5l-sram-example for the 1024x16 macro.
  Its power columns are at the same x positions as the example's, but this setup is untested. That example's open issues 2 and 3
  cover narrow stripes and the IR-drop step failing.
- No formal proofs. No FPGA run. Nothing measured on hardware.
- Duet's I2C target has not been tested against an independent controller model.

## Known limits

1. **SPI tops out near 1 MHz at 60 MHz.** A bit costs 9 instructions at 4 clocks each. Rivals reach 5-10 MHz.
   This is the biggest weakness, and USB or Ethernet are out of reach until it is fixed.
2. An SPI or I2C target's `offer` handles the end of a frame, but nothing aborts a thread stuck in a broken frame. The host must stop it.
3. SPI mode 0 only; the other modes need their own images or a polarity setting.
4. The assembler does not check that shared branches use wire-visible data, or that offsets leave enough time.
5. If IHP's cell models show X on every flop under Icarus 12, it is the `delayed_*` nets in their timing checks, not the design.
   A copy with those nets renamed and the specify blocks removed works. Newer Icarus may not need it.

## Next steps

1. **By 27 Dec: first layout.** `git init`, push to a private GitHub repo, enable Pages, and get `gds`, `precheck` and `gl_test`
   green before adding features. Memory power is the likeliest problem.
2. **By 2 Jan: speed.** Add a burst instruction per thread: N bits, both directions, with clock generation, in the event unit.
   It must keep the A/B/monitor meaning. Target SPI at 10 MHz or more, then line coding (NRZI, Manchester) and bit stuffing.
3. **By 7 Jan: the proof that sells the idea.** With SymbiYosys: (a) a thread's pins don't depend on other threads;
   (b) two threads in opposite roles on the same program stay in step. Put the shared-branch rule in the assembler; (b) relies on it.
4. **By 11 Jan: flexibility.** Protocols it wasn't designed for, each as one image with all roles: JTAG, SWD, PS/2, 1-Wire, CAN.
   An FPGA demo if a board is available.
5. **By 16 Jan: write-up**, in Aditya's own words, with the design understood well enough to defend. Then two days' margin.

## Decisions for Aditya

- Solo or team? The organisers strongly recommend teams.
- Is there an FPGA board to use? Several rivals have hardware results.
- Is the name, the top module `tt_um_panda_aditya_duet` and the author line right? The top module must be unique.
