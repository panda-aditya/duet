## How it works

Duet is a protocol emulator with four threads. A program describes both sides of a conversation,
and each thread plays one party: A, B or a silent monitor. The same UART, SPI or I2C image is
therefore the controller, the target and the bus analyser. See [isa.md](isa.md).

The threads take turns, one instruction per clock, from one 1024 x 16 program memory. A separate
event unit in each thread drives and samples pins on every clock, so pin timing has one-clock
resolution and does not depend on what the other threads do.

**Physical lines.** 0-7 are `uio[7:0]`. 8-10 are outputs on `uo[4:2]`. 11-15 are inputs on `ui[7:3]`.
If threads drive the same line, a 0 wins.

**Host port.** SPI mode 0, MSB first, clock at most clk/8: `ui[0]` SCK, `ui[1]` CS_n, `ui[2]` MOSI,
`uo[0]` MISO, `uo[1]` IRQ. A 16-bit header `{write, space[2:0], thread[1:0], addr[9:0]}` is followed
by 16-bit words. Reads return one dummy word first.

| Space | Use |
|---|---|
| 0 | program memory. Needs at least one stopped thread; never disturbs running ones |
| 1 | thread registers: 0 control `{od[3:0], 0, role[1:0], run}`, 1 pc, 2 line map (4 bits per logical line), 3-5 d1-d3, 6 k, 7 y (write) or T (read) |
| 2 | transmit queue (write): `{restart, last, byte}` |
| 3 | receive queue (read): `{valid, 6'b0, stream, byte}` |
| 4 | status (write clears faults): `{0, tx level[2:0], rx level[3:0], overflow, late, fault, muted, ended, F, busy, run}` |

## How to test

Load a program, set a thread's pc, line map and offsets, then write its control word. Put bytes in
the transmit queue with the last one tagged. `test/test.py` does this for every protocol.

## External hardware

I2C needs pull-ups. The program memory is lost when the design is deselected.
