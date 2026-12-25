# Duet: one program, every side of the wire

A reprogrammable protocol emulator for the
[Jane Street / Tiny Tapeout competition](https://blog.janestreet.com/protocol-emulator-asic-competition/).

On most programmable I/O engines you write a transmitter, then a receiver, then a monitor, and hope
they agree. A Duet program is a *choreography*: it describes the conversation once.

```
bit:    put.B   miso            ; the target presents a bit
        put.A   mosi            ; so does the controller
        offer.A sck=1 cs=1      ; the controller chooses: another clock, or the end
        bf      end
        edge.A  sck 1 +d1       ; the controller makes this edge; the others take their time from it
        get.A   mosi            ; everyone samples both directions
        get.B   miso
        edge.A  sck 0 +d1
        djnz    bit
```

Start a thread as A and it is the SPI controller. Start another as B from the same words and it is
the target. Start a third as a monitor and it reports both directions without touching the bus.

**The understudy.** A thread that plays a party in silence knows as much as that party does, so it can take over in the middle of a message.
Unplug an I2C target at any moment of a write or a read, and its understudy has already backed up the very bit it was sending: the controller never notices.
Unplug a controller that left the bus stuck, and its understudy sends exactly the clocks that the target still waits for, then a STOP.
On a Modbus line an understudy completes the reply of a device that falls silent in the middle of a byte, and the CRC comes out right.
Two conditions: an acknowledge that is missing looks the same whether the target is dead or refuses, so it is for targets that never refuse.
And for reads the understudy's host needs a copy of what the device would have sent.

| Program | Words | Tested against |
|---|---|---|
| [uart](fw/uart.duet) | 17 | senders and a listener 3% off speed |
| [spi](fw/spi.duet), [spi_fast](fw/spi_fast.duet) | 26, 13 | a reference target at 10 MHz and controller at 7.5 MHz, in all four modes |
| [i2c](fw/i2c.duet) | 91 | a reference controller and target: repeated START, stretching, NACK |
| [i2c_understudy_b](fw/i2c_understudy_b.duet), [_a](fw/i2c_understudy_a.duet) | 158, 117 | a target and a controller that lose power at many different moments |
| [modbus](fw/modbus.duet) | 137 | a reference controller and device: CRC, exceptions, and a device that goes silent at 21 different moments of its reply |
| [can](fw/can.duet) | 314 | a reference node 0.1% off speed: stuffing, CRC, arbitration, 125 and 250 kbit/s |
| [onewire](fw/onewire.duet) | 51 | a reference master and ROM part |
| [ps2](fw/ps2.duet) | 50 | a reference keyboard and host |
| [jtag](fw/jtag.duet) | 28 | a reference TAP and controller |
| [swd](fw/swd.duet) | 132 | a reference debug port and debugger, up to 500 kHz: line reset, WAIT, parity |
| [ws2812](fw/ws2812.duet) | 34 | a reference LED strip and controllers at both ends of the datasheet's tolerance |
| [dali](fw/dali.duet) | 49 | a reference node at the real 1200 bit/s, and 10% off speed |
| [usb](fw/usb.duet) | 38 | a reference host and device at low speed, 1.5 Mbit/s, and full speed, 12 Mbit/s: transactions, NAK, bad packets, lost ACKs, bus resets |
| [usb_line](fw/usb_line.duet) | 5 | the same packets one by one: a pure analyser |
| [hdlc](fw/hdlc.duet) | 12 | a reference node: flags, also shared ones, stuffing, NRZI, CRC, aborts |
| [bits](fw/bits.duet) | 18 | a shift register: words of 1 to 8 bits at 7.5 MHz |

WS2812 and DALI were written with the hardware frozen, to see whether it can do what nobody planned for. The frame unit, for USB and HDLC, came later.

The reference devices in [test/models.py](test/models.py) are plain Python, written from the protocols' specifications, and share no code with the programs. They have the same author.

The layout meets 60 MHz in every corner and passes Tiny Tapeout's precheck, and 37 of the tests also pass on its gates
([details](docs/HANDOFF.md#layout)). Nothing has run on an FPGA or a real chip yet.

- [Instruction set](docs/isa.md) · [Datasheet](docs/info.md) · [Where the project stands](docs/HANDOFF.md)

```sh
sudo apt install iverilog && pip install -r test/requirements.txt
make -C test                                  # all system tests
python3 tools/test_duetasm.py                 # the assembler
python3 tools/duetasm.py fw/spi.duet          # assemble and list
formal/lockstep_sim.sh                        # do all parties stay in step? (needs verilator)
cd formal && sby -f isolation.sby             # can one thread disturb another? (needs SymbiYosys)
```
