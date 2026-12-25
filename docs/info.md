## How it works

Duet is a protocol emulator with four threads. A program describes both sides of a conversation,
and each thread plays one party: A, B or a silent monitor. The same image is therefore the
controller, the target and the bus analyser. There are images for UART, SPI, I2C, CAN, 1-Wire, PS/2,
JTAG, SWD, WS2812, DALI, HDLC, Modbus RTU (device side), USB at low and full speed, and clocked words of 1 to 8 bits. See [isa.md](isa.md).

The threads take turns, one instruction per clock, from one 1024 x 16 program memory. A separate
event unit in each thread drives and samples pins on every clock, so pin timing has one-clock
resolution and does not depend on what the other threads do. It can also run whole bursts of
clocked bits by itself, at up to 10 MHz, and whole frames that carry their clock in the data, at up to 12 Mbit/s.

**Physical lines.** 0-7 are `uio[7:0]`. 8-10 are outputs on `uo[4:2]`. 11-15 are inputs on `ui[7:3]`.
If threads drive the same line, a 0 wins. A line that nobody drives floats on `uio` and is high on `uo`.
Threads that should not disturb each other need different output lines and different program memory: the host can
write to the program of a running thread, through the slot of a stopped one.

**Host port.** SPI mode 0, MSB first, clock at most clk/8: `ui[0]` SCK, `ui[1]` CS_n, `ui[2]` MOSI,
`uo[0]` MISO, `uo[1]` IRQ. A 16-bit header `{write, space[2:0], thread[1:0], addr[9:0]}` is followed
by 16-bit words. Reads return one dummy word first. All inputs are sampled by `clk`, so in clock periods:
SCK high and low at least 4 each; CS_n high at least 4, and low at least 4 before the first and after the last
SCK edge; MOSI stable from 1 before to 2 after SCK rises. MISO changes 2 to 4 after SCK rises: read it as SCK
rises again.

| Space | Use |
|---|---|
| 0 | program memory. Needs at least one stopped thread; never disturbs running ones |
| 1 | thread registers: 0 control `{od[3:0], 0, role[1:0], run}` (writing run = 0 to a running thread stops it and empties its transmit queue; a stopped thread keeps what is queued for it), 1 pc, 2 line map (4 bits per logical line), 3-5 d1-d3, 6 k, 7 y (write) or T (read) |
| 2 | transmit queue (write): `{restart, last, byte}`. 16 words; writing to a full queue loses the word and sets overflow, unless the thread takes one on that very clock |
| 3 | receive queue (read): `{valid, 5'b0, first byte of a frame, stream, byte}`, 16 words |
| 4 | status (write clears faults): `{tx level[3:0], rx level[3:0] (15 can also mean 16), overflow, late, fault, muted, ended, F, busy, run}` |

**Understudies.** A thread can follow a device that is not Duet's, in silence, and take its place when it dies. Three images do that:

| Image | Stands in for | Its host | When it helps |
|---|---|---|---|
| `i2c_understudy_b` | an I2C target that never refuses | gets every byte written to the target, addresses included; gives the reply to a read before that read begins | at once: the controller sees no difference |
| `i2c_understudy_a` | an I2C controller | nothing to do | the clock has been high for d3 with SDA low: it clocks out what the target still wants to send, then a STOP |
| `modbus` | a Modbus RTU device | gives the same reply as the device, before the device begins | at once: the controller gets the whole reply, with a correct CRC |

`fault` in the status says that the device was missing. The limits are at the head of each program.

## How to test

Load a program, set a thread's pc, line map and offsets, then write its control word. `rst_n` has to be low for at least 4 clocks. It takes the design
off the pins at once, even without a clock. Put bytes in
the transmit queue with the last one tagged. `test/test.py` does this for every protocol, and
`tools/duethost.py` has the words. The head of each program in `fw/` says which lines and offsets it needs.

**Queues at full speed.** A USB packet at 12 Mbit/s brings a byte every 40 clocks or so, and the host port at clk/8 moves a word in 128. The
queues hold 16 words, so a longer packet outruns the port. At full speed use data packets of up to 8 bytes: they
fit, together with their token, and read them before the next. At low speed (320 clocks a byte) there is no such limit.

## External hardware

The pins are 3.3 V and digital. I2C, 1-Wire and PS/2 need pull-ups, and CAN a transceiver with a pull-up on TXD. DALI needs its
16 V bus interface, and WS2812 LEDs run at 5 V may need a level shifter.
USB: D+ and D- on two `uio` lines through about 27 ohms each. A device needs 1.5 kOhm from 3.3 V to D+ (full speed) or D- (low speed), a
host 15 kOhm from each to ground. The pins are plain 3.3 V drivers, not certified USB transceivers.

**Clock.** Threads that talk to each other over a pin rely on a signal going out through the pad and back in
within one clock period. At 60 MHz that is 16.7 ns. If the parties disagree by a clock (`LATE`, or wrong data at
the highest speeds) lower the clock and scale the offsets. Threads that only talk to outside devices don't need this.
Tiny Tapeout estimates 10 ns for the way through pads and multiplexer; nobody has measured it on this process yet.

Deselecting the design switches it off: the program and all registers are lost. After selecting it, reset it and load the program again.
