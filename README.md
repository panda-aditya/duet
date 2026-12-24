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

- [Instruction set](docs/isa.md) · [Datasheet](docs/info.md) · [Where the project stands](docs/HANDOFF.md)

```sh
sudo apt install iverilog && pip install -r test/requirements.txt
make -C test                                  # all system tests
python3 tools/duetasm.py fw/spi.duet          # assemble and list
```
