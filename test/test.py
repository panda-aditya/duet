# SPDX-License-Identifier: Apache-2.0
"""System tests: firmware is assembled, loaded through the host port and judged at the pads."""
import os, pathlib, random, sys

import cocotb
from cocotb.clock import Clock
from cocotb.triggers import FallingEdge, Timer

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))
from duetasm import assemble                                     # noqa: E402
from duethost import *                                           # noqa: E402,F403
from models import *                                             # noqa: E402,F403

GATES = os.environ.get("GATES") == "yes"
PERIOD = 16.666                                                  # 60 MHz


class Bench:
    def __init__(self, dut):
        self.dut, self.n, self.devices, self.contention = dut, 0, [], 0
        self.ui = 0b010

    async def start(self):
        d = self.dut
        d.ena.value, d.ui_in.value, d.ext_oe.value, d.ext_val.value, d.rst_n.value = 1, self.ui, 0, 0, 0
        d.pull_down.value = 0                                            # the test before may have left it on
        cocotb.start_soon(Clock(d.clk, PERIOD, unit="ns", period_high=8.333).start())
        for _ in range(5): await FallingEdge(d.clk)
        d.rst_n.value = 1
        cocotb.start_soon(self._world())
        await self.clocks(5)
        return self

    async def _world(self):
        d = self.dut
        while True:
            await FallingEdge(d.clk)
            self.n += 1
            if not self.devices: continue
            pads, oe, val = int(d.pads.value), 0, 0
            self.contention += int(d.contention.value) != 0

            def drive(pin, v):
                nonlocal oe, val
                oe |= 1 << pin; val = val & ~(1 << pin) | v << pin
            for dev in self.devices: dev.step(self.n, pads, drive)
            d.ext_oe.value, d.ext_val.value = oe, val

    async def clocks(self, n): await Timer(round(n * PERIOD * 1000), unit="ps")

    async def xfer(self, words):
        """One chip-select on the host port; returns the words read back."""
        out = []
        self.dut.ui_in.value = 0b000; await self.clocks(4)
        for w in words:
            r = 0
            for i in range(15, -1, -1):
                m = (w >> i & 1) << 2
                self.dut.ui_in.value = m; await self.clocks(4)
                r = r << 1 | int(self.dut.uo_out.value[0])
                self.dut.ui_in.value = m | 1; await self.clocks(4)
            out.append(r)
        self.dut.ui_in.value = 0b000; await self.clocks(4)
        self.dut.ui_in.value = 0b010; await self.clocks(6)
        return out

    async def write(self, space, words, t=0, addr=0): await self.xfer([header(1, space, t, addr), *words])
    async def read(self, space, n, t=0, addr=0):
        return (await self.xfer([header(0, space, t, addr)] + [0] * (n + 1)))[2:]

    async def load(self, name, origin=0, **defs):
        words, _, _ = assemble((ROOT / "fw" / f"{name}.duet").read_text(), origin, defs)
        await self.write(PROG, words, addr=origin)
        return words

    async def asm(self, text, origin=0):
        """Load a program written in a test. It may break rules that the assembler checks."""
        await self.write(PROG, assemble(".line ck 0\n.line d 1\n.line q 2\n" + text, origin, shared=False)[0], addr=origin)

    async def run(self, t, role, pins, d=(0, 0, 0), k=0, od=0, pc=0):
        await self.write(CFG, [0], t, CTRL)       # stop it first, or it runs on from the new pc at once
        await self.write(CFG, [pc, pinmap(*pins), *d, k], t, PC)
        await self.write(CFG, [ctrl(role, od)], t, CTRL)

    async def send(self, t, words):
        for w in words:
            while (await self.read(STATUS, 1, t))[0] >> 12 >= 4: await self.clocks(100)
            await self.write(TX, [w], t)

    async def recv(self, t, n, limit=40):
        """n received (stream, byte) pairs."""
        got = []
        for _ in range(limit):
            for w in await self.read(RX, 4, t):
                if w >> 15: got.append((w >> 8 & 1, w & 255))
            if len(got) >= n: return got
            await self.clocks(200)
        raise AssertionError(f"thread {t}: wanted {n} bytes, got {got}")

    async def talk(self, feeds, wants, limit=400, burst=4):
        """Keep the queues of `feeds` {thread: words} filled while collecting `wants` {thread: count}.
        A smaller burst keeps a fast sender from outrunning the reader."""
        feeds, got = {t: list(w) for t, w in feeds.items()}, {t: [] for t in wants}
        for _ in range(limit):
            for t in {**feeds, **wants}:
                s = (await self.read(STATUS, 1, t))[0]
                room, have = min(4 - (s >> 12), burst), s >> 8 & 15
                if feeds.get(t) and room:
                    await self.write(TX, feeds[t][:room], t); del feeds[t][:room]
                if t in got and have:
                    got[t] += [(w >> 8 & 1, w & 255) for w in await self.read(RX, have, t) if w >> 15]
            if not any(feeds.values()) and all(len(got[t]) >= n for t, n in wants.items()): return got
        raise AssertionError(f"wanted {wants}, got {got}")

    async def clean(self, *threads):
        for t in threads:
            s = (await self.read(STATUS, 1, t))[0]
            assert not s & (FAULT | LATE | OVF), f"thread {t} status {s:#06x}"
        assert self.contention == 0, "two strong drivers fought over a pin"

    def pc(self, t): return int(self.dut.user_project.core.pcs.value) >> 10 * t & 1023


async def bench(dut): return await Bench(dut).start()
UART_D, UART_BIT = (260, 261, 0), 521                             # 115200 baud
SPI_D = (30, 0, 0)                                                # 1 MHz
I2C_D = (40, 80, 15)                                              # 375 kHz, Fast-mode timing


@cocotb.test(timeout_time=4, timeout_unit="ms")
async def host_port(dut):
    b = await bench(dut)
    rnd = random.Random(1)
    data = [rnd.getrandbits(16) for _ in range(40)]
    await b.write(PROG, data, addr=300)
    assert await b.read(PROG, 40, addr=300) == data
    for t in range(4):
        await b.write(CFG, [5 * t + i for i in range(6)], t, PC)
    for t in range(4):
        assert await b.read(CFG, 6, t, PC) == [5 * t + i for i in range(6)]


@cocotb.test(timeout_time=4, timeout_unit="ms")
async def host_port_timing(dut):
    """The limits in docs/info.md, at arbitrary phases to the clock: 4 clocks for each half of SCK, for chip select
    high, before the first and after the last SCK; data stable from 1 clock before to 2 after the rising edge."""
    b = await bench(dut); rnd = random.Random(3); ui = dut.ui_in

    async def xfer(words):
        out = []; ui.value = 0; await b.clocks(rnd.uniform(4, 5))
        for w in words:
            for i in range(15, -1, -1):
                m, junk, low, high = (w >> i & 1) << 2, rnd.getrandbits(1) << 2, rnd.uniform(4, 6), rnd.uniform(4, 6)
                ui.value = junk; await b.clocks(low - 1); ui.value = m; await b.clocks(1)
                out.append(int(dut.uo_out.value[0]))
                ui.value = m | 1; await b.clocks(2); ui.value = junk | 1; await b.clocks(high - 2)
        ui.value = 0b010; await b.clocks(rnd.uniform(4, 5))
        return pack16(out)
    for _ in range(12):
        n, at, data = rnd.randint(1, 5), rnd.randrange(900), [rnd.getrandbits(16) for _ in range(5)]
        await xfer([header(1, PROG, 0, at), *data[:n]])
        assert (await xfer([header(0, PROG, 0, at)] + [0] * (n + 1)))[2:] == data[:n]
        await xfer([header(1, CFG, 1, D1), data[4]]); assert (await xfer([header(0, CFG, 1, D1), 0, 0]))[2] == data[4]


def pack16(bits): return [int("".join(map(str, bits[i:i + 16])), 2) for i in range(0, len(bits), 16)]


@cocotb.test(timeout_time=4, timeout_unit="ms")
async def uart_all_roles(dut):
    """One image, three roles, one pin; an independent receiver agrees."""
    b = await bench(dut); await b.load("uart")
    ref = Uart(0, UART_BIT); b.devices.append(ref)
    for t, role in ((1, B), (2, MONITOR), (0, A)): await b.run(t, role, [0], UART_D)
    data = [0x00, 0xFF, 0x55, 0xA7]
    await b.send(0, data)
    assert await b.recv(1, 4) == [(0, x) for x in data]
    assert await b.recv(2, 4) == [(0, x) for x in data]
    assert ref.rx == data and ref.errors == 0
    await b.clean(0, 1, 2)


@cocotb.test(timeout_time=4, timeout_unit="ms")
async def uart_from_outside(dut):
    """Listener against transmitters 3% fast and 3% slow, back to back."""
    b = await bench(dut); await b.load("uart")
    data = [0x31, 0x80, 0xFE]
    await b.run(0, B, [0], UART_D); await b.run(1, B, [1], UART_D)
    await b.clocks(40)                            # both must be listening before the first start bit
    b.devices += [Uart(0, UART_BIT * 0.97, data), Uart(1, UART_BIT * 1.03, data)]
    for t in (0, 1): assert await b.recv(t, 3) == [(0, x) for x in data]
    await b.clean(0, 1)


@cocotb.test(timeout_time=4, timeout_unit="ms")
async def uart_glitch(dut):
    """A low pulse shorter than half a bit is not a byte."""
    b = await bench(dut); await b.load("uart"); await b.run(0, B, [0], UART_D); await b.clocks(40)
    dut.ext_oe.value = 1; await b.clocks(100); dut.ext_oe.value = 0; await b.clocks(8000)
    assert (await b.read(RX, 1, 0))[0] >> 15 == 0
    b.devices.append(Uart(0, UART_BIT, [0x5A])); assert await b.recv(0, 1) == [(0, 0x5A)]
    await b.clean(0)


@cocotb.test(timeout_time=4, timeout_unit="ms")
async def spi_controller(dut):
    b = await bench(dut); await b.load("spi")
    dev = SpiTarget(0, 1, 2, 3, [0xC3, 0x5A, 0x01]); b.devices.append(dev)
    await b.run(0, A, [0, 1, 2, 3], SPI_D)
    await b.send(0, message([0x9F, 0x00, 0xE7]))
    assert await b.recv(0, 3) == [(1, 0xC3), (1, 0x5A), (1, 0x01)]
    await b.clocks(200)
    assert dev.frames == [[0x9F, 0x00, 0xE7]]
    await b.clean(0)


@cocotb.test(timeout_time=4, timeout_unit="ms")
async def spi_target(dut):
    b = await bench(dut); await b.load("spi")
    # This program needs 44 clocks between bytes. Changing the last bit of 0xB4 to the first of 0xAD
    # shows whether it made it. spi_fast.duet is the one for faster controllers.
    await b.run(0, B, [4, 5, 6, 7], (52, 0, 0))
    await b.write(TX, [0xB4, 0xAD], 0)
    dev = SpiController(4, 5, 6, 7, 52, [0x12, 0xEF], b.n + 1000); b.devices.append(dev)
    assert await b.recv(0, 2) == [(0, 0x12), (0, 0xEF)]
    assert pack(dev.sampled) == [0xB4, 0xAD]
    await b.clean(0)


@cocotb.test(timeout_time=4, timeout_unit="ms")
async def spi_all_roles(dut):
    b = await bench(dut); await b.load("spi")
    for t, role in ((1, B), (2, MONITOR), (0, A)): await b.run(t, role, [0, 1, 2, 3], SPI_D)
    down, up = [0xA5, 0x3C, 0x81], [0x0F, 0x77, 0xF1]
    await b.write(TX, up, 1); await b.write(TX, message(down), 0)
    assert await b.recv(0, 3) == [(1, x) for x in up]
    assert await b.recv(1, 3) == [(0, x) for x in down]
    assert await b.recv(2, 6) == [p for d, u in zip(down, up) for p in ((0, d), (1, u))]
    await b.clean(0, 1, 2)


@cocotb.test(timeout_time=4, timeout_unit="ms")
async def i2c_controller(dut):
    """Register write, then pointer write + repeated START + read, against a stretching target."""
    b = await bench(dut); await b.load("i2c")
    dev, tim = I2cTarget(0, 1, 0x50, stretch=300), I2cTiming(0, 1); b.devices += [dev, tim]
    await b.run(0, A, [0, 1], I2C_D, od=3)
    await b.send(0, message([0xA0, 0x10, 0xDE, 0xAD]))
    await b.send(0, message([0xA0, 0x10], RESTART) + message([0xA1, 0, 0, 0]))
    assert await b.recv(0, 3) == [(1, 0xDE), (1, 0xAD), (1, 0x12 * 7 & 255)]
    await b.clocks(600)
    assert dev.log == ["S", 0xDE, 0xAD, "P", "S", "S", "P"]
    # Fast-mode limits at 60 MHz: low 1.3 us, high 0.6 us, data setup 100 ns
    assert min(tim.low[1:]) >= 78 and min(tim.high[1:]) >= 36 and min(tim.setup[1:]) >= 6
    await b.clean(0)


@cocotb.test(timeout_time=4, timeout_unit="ms")
async def i2c_nack(dut):
    """Nobody at the address: fault is raised, STOP is sent, and the next message works."""
    b = await bench(dut); await b.load("i2c")
    dev = I2cTarget(0, 1, 0x50); b.devices.append(dev)
    await b.run(0, A, [0, 1], I2C_D, od=3)
    await b.send(0, message([0x42, 1, 2]) + message([0xA0, 0x20, 0x99]))
    await b.clocks(8000)
    assert dev.log == ["S", "P", "S", 0x99, "P"], dev.log
    assert (await b.read(STATUS, 1, 0))[0] & FAULT


@cocotb.test(timeout_time=4, timeout_unit="ms")
async def i2c_slow_host(dut):
    """The host takes its time over every byte. The clock is held low meanwhile, so nothing is late."""
    b = await bench(dut); await b.load("i2c")
    dev = I2cTarget(0, 1, 0x50); b.devices.append(dev)
    await b.run(0, A, [0, 1], I2C_D, od=3)
    for w in message([0xA0, 0x10, 0xDE, 0xAD]) + message([0xA1, 0, 0]):
        await b.write(TX, [w], 0); await b.clocks(4000)
    assert dev.log == ["S", 0xDE, 0xAD, "P", "S", "P"], dev.log
    assert len(await b.recv(0, 2)) == 2
    await b.clean(0)


@cocotb.test(timeout_time=4, timeout_unit="ms")
async def i2c_target(dut):
    """A reference controller writes, reads after a repeated START, and calls an absent address."""
    b = await bench(dut); await b.load("i2c")
    await b.run(0, B, [0, 1], I2C_D, k=0x50 << 1, od=3)
    await b.write(TX, [0x3C, 0x81, 0xF7], 0)
    dev = I2cController(0, 1, 38, [(0xA0, [0x10, 0xDE]), (0xA1, 3), (0x46, [0x55]), (0xA0, [0x99])], b.n + 200)
    b.devices.append(dev)
    got = await b.recv(0, 6)
    assert got == [(0, x) for x in (0xA0, 0x10, 0xDE, 0xA1, 0xA0, 0x99)], got
    await b.clocks(400)
    assert dev.done and dev.got == [0x3C, 0x81, 0xF7] and dev.acks == [1, 1, 1, 1, 0, 1, 1], (dev.got, dev.acks)
    await b.clean(0)


@cocotb.test(timeout_time=4, timeout_unit="ms")
async def i2c_target_waits_for_its_host(dut):
    """The queue is empty when the target is read. It stretches the clock until there is data, and isn't late."""
    b = await bench(dut); await b.load("i2c")
    await b.run(0, B, [0, 1], I2C_D, k=0x50 << 1, od=3)
    dev = I2cController(0, 1, 38, [(0xA1, 3)], b.n + 200); b.devices.append(dev)
    for i, w in enumerate((0x3C, 0x81, 0xF7)): await b.clocks(5000 + i); await b.write(TX, [w], 0)
    await b.clocks(3000)
    assert dev.done and dev.got == [0x3C, 0x81, 0xF7], dev.got
    await b.clean(0)


@cocotb.test(timeout_time=4, timeout_unit="ms")
async def i2c_start_within_address(dut):
    """A controller breaks off after four address bits, or while another address waits to be acknowledged."""
    b = await bench(dut); await b.load("i2c")
    await b.run(0, B, [0, 1], I2C_D, k=0x50 << 1, od=3)
    for early in (4, 9):
        dev = I2cController(0, 1, 38, [(0xA0, [0x77])], b.n + 200, false_start=early); b.devices[:] = [dev]
        assert await b.recv(0, 2) == [(0, 0xA0), (0, 0x77)]
        await b.clocks(400); assert dev.done and dev.acks == [1, 1]
    await b.clean(0)


@cocotb.test(timeout_time=4, timeout_unit="ms")
async def i2c_all_roles(dut):
    """Controller, two targets with different addresses, and a monitor on one bus."""
    b = await bench(dut); await b.load("i2c")
    for t, role, k in ((1, B, 0x50 << 1), (2, B, 0x23 << 1), (3, MONITOR, 0), (0, A, 0)):
        await b.run(t, role, [0, 1], I2C_D, k=k, od=3)
    await b.send(0, message([0x46, 0x11, 0x22]))
    assert await b.recv(2, 3) == [(0, 0x46), (0, 0x11), (0, 0x22)]
    assert await b.recv(3, 3) == [(0, 0x46), (0, 0x11), (0, 0x22)]
    await b.write(TX, [0x6B, 0x95], 1)
    await b.send(0, message([0xA1, 0, 0]))
    assert await b.recv(0, 2) == [(1, 0x6B), (1, 0x95)]
    assert await b.recv(1, 1) == [(0, 0xA1)]
    assert await b.recv(3, 3) == [(0, 0xA1), (1, 0x6B), (1, 0x95)]
    await b.clean(0, 1, 2, 3)


@cocotb.test(timeout_time=8, timeout_unit="ms")
async def spi_random(dut):
    """Random lengths, data and clock periods with all three roles, plus a reference target's view."""
    b = await bench(dut); await b.load("spi")
    rnd = random.Random(7)
    for _ in range(8):
        half, n = rnd.randint(30, 70), rnd.randint(1, 4)
        for t, role in ((1, B), (2, MONITOR), (0, A)): await b.run(t, role, [0, 1, 2, 3], (half, 0, 0))
        down, up = ([rnd.getrandbits(8) for _ in range(n)] for _ in "ab")
        await b.write(TX, up, 1); await b.write(TX, message(down), 0)
        assert await b.recv(0, n) == [(1, x) for x in up]
        assert await b.recv(1, n) == [(0, x) for x in down]
        assert await b.recv(2, 2 * n) == [p for d, u in zip(down, up) for p in ((0, d), (1, u))]
        await b.clean(0, 1, 2)


MODES = [dict(), dict(MODE="cpha"), dict(MODE="cpol", IDLE="1"), dict(MODE="cpol cpha", IDLE="1")]


@cocotb.test(timeout_time=8, timeout_unit="ms")
async def spi_fast_controller(dut):
    """10 and 7.5 MHz in every mode, with a target whose data comes a clock after the edge."""
    for mode, defs in enumerate(MODES):
        for half in (3, 4):
            b = await bench(dut); await b.load("spi_fast", **defs)
            dev, rec = SpiTarget(0, 1, 2, 3, [0xC3, 0x5A, 0x81, 0x7E], mode, tco=1), Recorder(1)
            await b.run(0, A, [0, 1, 2, 3], (half, 16, 0))
            await b.clocks(40); b.devices += [dev, rec]
            data = [0x9F, 0x01, 0xE7, 0x80]
            await b.write(TX, message(data), 0)
            assert await b.recv(0, 4) == [(1, x) for x in dev.reply]
            await b.clocks(100)
            assert dev.frames == [data], (mode, half, dev.frames)
            t = [n for n, _ in rec.ev[1:]]
            gaps = [y - x for x, y in zip(t, t[1:])]
            assert len(t) == 64 and min(gaps) == half and gaps.count(half) >= 60, (mode, half, gaps)
            await b.clean(0)


@cocotb.test(timeout_time=8, timeout_unit="ms")
async def spi_fast_target(dut):
    """An outside controller in every mode, with no pause between bytes, against a target and a monitor."""
    for mode, defs in enumerate(MODES):
        for half in (4, 5, 11):
            b = await bench(dut); await b.load("spi_fast", **defs)
            up, down = [0xB4, 0x2D, 0xFF, 0x01], [0x12, 0xEF, 0x80, 0x55]
            idle = SpiController(4, 5, 6, 7, half, down, 10**9, mode); b.devices.append(idle)
            await b.run(0, B, [4, 5, 6, 7], (half, 16, 0)); await b.run(1, MONITOR, [4, 5, 6, 7], (half, 16, 0))
            await b.write(TX, up, 0)
            dev = SpiController(4, 5, 6, 7, half, down, b.n + 20, mode, lead=40); b.devices[:] = [dev]
            assert await b.recv(0, 4) == [(0, x) for x in down]
            assert pack(dev.sampled) == up, (mode, half)
            assert await b.recv(1, 8) == [p for d, u in zip(down, up) for p in ((0, d), (1, u))]
            await b.clean(0, 1)


@cocotb.test(timeout_time=8, timeout_unit="ms")
async def spi_fast_all_roles(dut):
    """Random messages at 10 MHz between two threads, with a third listening."""
    rnd = random.Random(11)
    for mode, defs in enumerate(MODES):
        b = await bench(dut); await b.load("spi_fast", **defs)
        for t, role in ((1, B), (2, MONITOR), (0, A)): await b.run(t, role, [0, 1, 2, 3], (3, 16, 0))
        for _ in range(4):
            n = rnd.randint(1, 4)
            down, up = ([rnd.getrandbits(8) for _ in range(n)] for _ in "ab")
            await b.write(TX, up, 1); await b.write(TX, message(down), 0)
            assert await b.recv(0, n) == [(1, x) for x in up]
            assert await b.recv(1, n) == [(0, x) for x in down]
            assert await b.recv(2, 2 * n) == [p for d, u in zip(down, up) for p in ((0, d), (1, u))]
        await b.clean(0, 1, 2)


@cocotb.test(timeout_time=8, timeout_unit="ms")
async def spi_burst_is_the_loop(dut):
    """STREAM means the bit loop of spi.duet: the two programs can hold a conversation in any combination."""
    for progs in ((0, 0x100, 0x100), (0x100, 0, 0), (0x100, 0, 0x100), (0, 0x100, 0)):
        b = await bench(dut); await b.load("spi"); await b.load("spi_fast", 0x100)
        for t, role in ((1, B), (2, MONITOR), (0, A)):
            await b.run(t, role, [0, 1, 2, 3], (52, 16, 0), pc=progs[t])
        down, up = [0xA5, 0x3C, 0x81], [0x0F, 0x77, 0xF1]
        await b.write(TX, up, 1); await b.write(TX, message(down), 0)
        assert await b.recv(0, 3) == [(1, x) for x in up]
        assert await b.recv(1, 3) == [(0, x) for x in down]
        assert await b.recv(2, 6) == [p for d, u in zip(down, up) for p in ((0, d), (1, u))]
        await b.clean(0, 1, 2)


@cocotb.test(timeout_time=4, timeout_unit="ms")
async def spi_broken_frame(dut):
    """Select drops in the middle of a byte: the target flags it and is ready for the next frame."""
    b = await bench(dut); await b.load("spi_fast")
    await b.run(0, B, [4, 5, 6, 7], (5, 16, 0))
    bad = SpiController(4, 5, 6, 7, 5, [0x12, 0xEF], b.n + 200, lead=40, cut=21); b.devices.append(bad)
    await b.clocks(600)
    assert await b.recv(0, 1) == [(0, 0x12)]
    assert (await b.read(STATUS, 1, 0))[0] & FAULT
    await b.write(STATUS, [0], 0); await b.write(TX, [0x99], 0)
    good = SpiController(4, 5, 6, 7, 5, [0x34], b.n + 200, lead=40); b.devices[:] = [good]
    assert await b.recv(0, 1) == [(0, 0x34)]
    assert pack(good.sampled) == [0x99]
    await b.clean(0)


@cocotb.test(timeout_time=4, timeout_unit="ms", skip=GATES)
async def roles_agree_on_time(dut):
    """After every EDGE, all parties hold the same T, to the clock, at the same program address."""
    for fw, pins, d, od, k, tx in (
            ("uart", [0], UART_D, 0, 0, [0x35, 0xC2]),
            ("spi", [0, 1, 2, 3], SPI_D, 0, 0, message([0x6C, 0x93])),
            ("spi_fast", [0, 1, 2, 3], (3, 16, 0), 0, 0, message([0x6C, 0x93])),
            ("i2c", [0, 1], I2C_D, 3, 0x50 << 1, message([0xA0, 0x77, 0x18]))):
        b = await bench(dut); words = await b.load(fw)
        after_edge = {i + 1 for i, w in enumerate(words) if w >> 12 == 1}
        for t, role in ((1, B), (2, MONITOR), (0, A)): await b.run(t, role, pins, d, k, od)
        th = [dut.user_project.core.th[t].u for t in range(3)]
        seen, prev = [[], [], []], [(0, 0)] * 3
        sender = cocotb.start_soon(b.write(TX, tx, 0))          # recording must already be running
        for _ in range(13000):
            await FallingEdge(dut.clk)
            for t in range(3):
                cur = int(th[t].pc.value), int(th[t].t.value)
                # an instruction only runs once the event before it has completed
                if cur[0] != prev[t][0] and prev[t][0] in after_edge: seen[t].append(prev[t])
                prev[t] = cur
        await sender
        dut._log.info(f"{fw}: {len(seen[0])} edges compared")
        assert len(seen[0]) >= 2 and seen[0] == seen[1] == seen[2], (fw, seen)
        await b.clean(0, 1, 2)


@cocotb.test(timeout_time=4, timeout_unit="ms")
async def isolation(dut):
    """A UART's edges land on the same clocks whether or not three other threads are busy."""
    traces = []
    for busy in (False, True):
        b = await bench(dut); await b.load("uart"); await b.load("spi", 0x100); await b.load("i2c", 0x200)
        rec = Recorder(1); b.devices.append(rec)
        if busy:
            b.devices.append(I2cTarget(6, 7, 0x50))
            await b.run(1, A, [1, 2, 3, 4], SPI_D, pc=0x100); await b.run(2, B, [1, 2, 3, 4], SPI_D, pc=0x100)
            await b.run(3, A, [6, 7], I2C_D, od=3, pc=0x200)
            await b.write(TX, message([1, 2, 3, 4]), 1); await b.write(TX, message([0xA0, 5, 6, 7]), 3)
        await b.run(0, A, [0], UART_D)
        await b.write(TX, [0x5A, 0xC6], 0)
        await b.clocks(12000)
        edges = [e for e in rec.ev if e[0] > 0]
        start = next(n for n, v in edges if v == 0)
        traces.append([(n - start, v) for n, v in edges if n >= start])
        b.devices.clear()
    assert traces[0] == traces[1] and len(traces[0]) > 8


# ---- corners of the hardware --------------------------------------------------------------------

@cocotb.test(timeout_time=4, timeout_unit="ms")
async def only_a_and_b_drive(dut):
    """A monitor keeps its hands off the pins even where an instruction says "all"; so does a party that quit."""
    b = await bench(dut); rec = Recorder(2); b.devices.append(rec)
    await b.write(PROG, [0x2900, 0xC001])                         # set d 0 for everyone (the assembler refuses it); loop
    await b.run(0, MONITOR, [0, 1]); await b.clocks(100)
    assert int(dut.pads.value) >> 1 & 1
    await b.write(CFG, [0], 0, CTRL)                              # or it runs on through the program being loaded
    await b.asm("set.B d 0\n ldi x 1\n ldi y 0\n cmp.B x y\n quit.B\n l: jmp l")
    await b.run(0, B, [0, 1]); await b.clocks(400)
    assert [v for _, v in rec.ev][-2:] == [0, 2], rec.ev         # down, and up again


@cocotb.test(timeout_time=4, timeout_unit="ms")
async def quitters_keep_counting(dut):
    """What everyone computes, a party that has quit computes too, so it takes the same branches."""
    b = await bench(dut)
    await b.asm("ldi x 1\n ldi y 0\n cmp.B x y\n quit.B\n ldi c 5\n add c x\n ldi y 5\n cmp c y\n bf ok\n bad: jmp bad\n ok: halt")
    for t, role in ((0, A), (1, B), (2, MONITOR)):
        await b.run(t, role, [0, 1]); await b.clocks(200)
        assert not (await b.read(STATUS, 1, t))[0] & RUN, t


@cocotb.test(timeout_time=8, timeout_unit="ms")
async def longest_offsets(dut):
    """31743 clocks from a T that is already ahead; and an observer that skips three such steps in a row."""
    b = await bench(dut); rec = Recorder(1); b.devices.append(rec)
    await b.asm("set.A ck 1\n set.A d 0\n anc.A\n edge.A ck 0 +d2\n edge.A ck 1 +d1\n set.A d 1 +d1\n set.A d 0 +d1\n"
                " set.A d 1 +d1\n get.A d +d2\n anc.A\n edge.A ck 0 +d1\n push.A\n halt")
    await b.run(1, B, [0, 1], (31743, 40, 0)); await b.run(0, A, [0, 1], (31743, 40, 0))
    assert await b.recv(1, 1, limit=900) == [(0, 1)]
    t = [n for n, _ in rec.ev]
    assert t[2] - t[1] == 31743 and 31743 < t[3] - t[2] - 3 * 31743 - 40 < 31743 + 40, rec.ev
    await b.clean(0, 1)


@cocotb.test(timeout_time=4, timeout_unit="ms")
async def forgotten_deadline_is_late(dut):
    """18000 clocks after a T from 20000 clocks ago: far too late, although T itself follows the clock by then."""
    b = await bench(dut)
    await b.asm("edge.A ck 1\n pull.A\n set.A d 0 +d1\n halt")
    await b.run(0, A, [0, 1], (18000, 0, 0)); await b.clocks(21000)
    await b.write(TX, [1], 0); await b.clocks(25000)
    assert (await b.read(STATUS, 1, 0))[0] & LATE


@cocotb.test(timeout_time=4, timeout_unit="ms")
async def spi_fast_lsb_first(dut):
    """The burst unit with the other bit order, all roles, against reference devices that swap the bits."""
    swap = lambda data: [int(f"{x:08b}"[::-1], 2) for x in data]
    down, up = [0x96, 0x42, 0x0F], [0x2D, 0xB1, 0x70]
    b = await bench(dut); await b.load("spi_fast", MODE="lsb")
    dev = SpiTarget(0, 1, 2, 3, swap(up), tco=1); b.devices.append(dev)
    await b.run(2, MONITOR, [0, 1, 2, 3], (4, 16, 0)); await b.run(0, A, [0, 1, 2, 3], (4, 16, 0))
    await b.write(TX, message(down), 0)
    assert await b.recv(0, 3) == [(1, x) for x in up]
    assert await b.recv(2, 6) == [p for d, u in zip(down, up) for p in ((0, d), (1, u))]
    assert dev.frames == [swap(down)]
    await b.run(1, B, [4, 5, 6, 7], (4, 16, 0)); await b.write(TX, up, 1)
    dev = SpiController(4, 5, 6, 7, 5, swap(down), b.n + 20, lead=40); b.devices[:] = [dev]
    assert await b.recv(1, 3) == [(0, x) for x in down]
    assert pack(dev.sampled) == swap(up)
    await b.clean(0, 1, 2)


@cocotb.test(timeout_time=8, timeout_unit="ms")
async def spi_fast_long_pause(dut):
    """The host leaves a frame waiting for 40000 clocks. The next byte goes out at once all the same."""
    b = await bench(dut); await b.load("spi_fast"); rec = Recorder(1); b.devices.append(rec)
    await b.run(0, A, [0, 1, 2, 3], (4, 16, 0))
    await b.write(TX, [0x11], 0); await b.clocks(40000)
    at = b.n; await b.write(TX, message([0x22]), 0); await b.clocks(400)
    late = [n for n, _ in rec.ev if n > at]
    assert len(late) == 16 and late[-1] - at < 500, rec.ev[-20:]
    await b.clean(0)


@cocotb.test(timeout_time=4, timeout_unit="ms")
async def spi_fast_lets_go(dut):
    """A target is off the data line within 5 clocks of the end of its select."""
    b = await bench(dut); await b.load("spi_fast")
    await b.run(0, B, [4, 5, 6, 7], (5, 16, 0)); await b.write(TX, [0x00], 0)
    dev = SpiController(4, 5, 6, 7, 5, [0x34], b.n + 200, lead=40); b.devices.append(dev)
    for _ in range(3000):
        await FallingEdge(dut.clk)
        if dev.sampled and int(dut.pads.value) >> 7 & 1: break
    assert int(dut.uio_oe.value) >> 6 & 1
    await b.clocks(5)
    assert not int(dut.uio_oe.value) >> 6 & 1


@cocotb.test(timeout_time=4, timeout_unit="ms")
async def spi_fast_short_deselect(dut):
    """The select goes away for a few clocks, right after the last bit or a little later. Each time is noticed."""
    b = await bench(dut); await b.load("spi_fast", MODE="cpha")
    await b.run(0, B, [4, 5, 6, 7], (5, 16, 0))
    for wait in range(8):
        for high in (2, 3, 5):
            await b.write(TX, [0x81], 0); b.devices.clear(); n0 = b.n
            dev = SpiController(4, 5, 6, 7, 5, [0x35 + wait], b.n + 100, mode=1, lead=60); b.devices.append(dev)
            while len(dev.sampled) < 8: await b.clocks(1)
            b.devices.clear(); d = dut; d.ext_oe.value = 0xB0; d.ext_val.value = 0            # clock and select low
            await b.clocks(wait + 1); d.ext_val.value = 0x80; await b.clocks(high); d.ext_val.value = 0
            await b.clocks(8); oe = int(d.uio_oe.value) >> 6 & 1; assert not oe, (wait, high)
            d.ext_val.value = 0x80; await b.clocks(40)
            assert await b.recv(0, 1) == [(0, 0x35 + wait)] and pack(dev.sampled) == [0x81], (wait, high)
            s = (await b.read(STATUS, 1, 0))[0]; assert not s & (FAULT | OVF), (wait, high, hex(s))
            await b.run(0, B, [4, 5, 6, 7], (5, 16, 0))


@cocotb.test(timeout_time=4, timeout_unit="ms")
async def time_that_moved_is_late(dut):
    """T follows the clock after 16384 clocks. Reading it then, or a timeout from it, is not what others get."""
    b = await bench(dut)
    for body in ("add t k\n get.A d +d1", "mov x t", "cmp x t", "edge.B d 0 to=d1"):
        await b.asm(f"edge.A ck 1\n pull.A\n {body}\n halt"); fine = "edge" not in body
        for wait, late in ((9000, 0), (20000, LATE)):
            await b.run(0, A, [0, 1], (18000, 0, 0), k=10000); await b.clocks(wait); await b.write(TX, [1], 0)
            await b.clocks(400 if "t k" not in body else 21000); s = (await b.read(STATUS, 1, 0))[0]
            assert s & LATE == late, (body, wait, hex(s)); await b.write(STATUS, [0], 0)


@cocotb.test(timeout_time=4, timeout_unit="ms", skip=GATES)
async def full_receive_queue_takes_a_swap(dut):
    """The host takes a word from the full queue on the very clock on which the next one comes."""
    b = await bench(dut); core, seen = dut.user_project.core, set()
    await b.asm("ldi c 16\n ldi sa 7\n l: push.A\n djnz l\n edge.A q 0 to=d1\n ldi sa 9\n push.A\n halt")
    for delay in range(0, 28, 2):                                  # the last word comes before, with and after it
        dut.ext_val.value, dut.ext_oe.value = 4, 4
        await b.run(0, B, [0, 1, 2], (4000, 0, 0)); await b.clocks(150); event = None

        async def low():
            nonlocal event
            for n in range(16 * 3 * 8 + 80):
                await FallingEdge(dut.clk)
                if n == 16 * 3 * 8 - 20 + delay: dut.ext_val.value = 0
                pop, push = int(core.rx_pop.value), int(core.th[0].u.deliver.value)
                if pop or push: event = event or ("both" if pop and push else "pop" if pop else "push")
        task = cocotb.start_soon(low()); first = (await b.read(RX, 1, 0))[0]; await task
        s = (await b.read(STATUS, 1, 0))[0]; rest = [w & 255 for w in await b.read(RX, 17, 0) if w >> 15]
        fits = event != "push"; seen.add(event)
        assert first == 0x8007 and bool(s & OVF) != fits and rest == [7] * 15 + [9] * fits, (delay, event, hex(s), rest)
        await b.write(STATUS, [0], 0)
    assert seen == {"push", "both", "pop"}, seen


@cocotb.test(timeout_time=4, timeout_unit="ms")
async def quiet_until_reset(dut):
    """With reset low from the start, no pin is driven, even before the first clock."""
    dut.rst_n.value = 0; dut.ena.value = 1; dut.ui_in.value = 2; dut.ext_oe.value = 0; dut.ext_val.value = 0; dut.clk.value = 0
    await Timer(1, unit="ns")
    for _ in range(6):
        assert str(dut.uio_oe.value) == "0" * 8 and str(dut.uo_out.value)[3:6] == "111", (dut.uio_oe.value, dut.uo_out.value)
        dut.clk.value = 1; await Timer(8, unit="ns"); dut.clk.value = 0; await Timer(8, unit="ns")


@cocotb.test(timeout_time=4, timeout_unit="ms")
async def full_transmit_queue(dut):
    """The queue holds 16 words. One more is refused, and the host can see that."""
    b = await bench(dut); await b.load("uart")
    ref = Uart(0, 40); b.devices.append(ref)
    sent = list(range(1, 17)); await b.write(TX, sent, 0)
    assert not (await b.read(STATUS, 1, 0))[0] & OVF
    await b.write(TX, [99], 0)
    assert (await b.read(STATUS, 1, 0))[0] & OVF
    await b.write(STATUS, [0], 0); await b.run(0, A, [0], (20, 20, 0)); await b.clocks(9000)
    assert ref.rx == sent, ref.rx
    await b.clean(0)


# ---- protocols the instruction set was not designed around ------------------------------------

US = 12                                                          # clocks per "microsecond": 5x real speed
OW_D = (6 * US, 48 * US, 430 * US)
ROM = [0x28, 0xFF, 0x64, 0x1D, 0x92, 0x16, 0x05, 0xA1]


@cocotb.test(timeout_time=8, timeout_unit="ms")
async def words_of_any_length(dut):
    """1 to 8 bit words at 7.5 MHz through a shift register of that length: each comes back a word later."""
    rnd = random.Random(5)
    for n in range(1, 9):
        b = await bench(dut); await b.load("bits")
        dev = ShiftRegister(0, 1, 2, 3, n); b.devices.append(dev)
        words = [rnd.randrange(1 << n) for _ in range(3)]; words = [x for w in words for x in (w, ~w & (1 << n) - 1)]
        for t, role in ((2, MONITOR), (0, A)): await b.run(t, role, [0, 1, 2, 3], (4, 24, 0), k=n)
        got = await b.talk({0: [w << 8 - n for w in words]}, {0: 6, 2: 12}, burst=1)
        assert dev.latched == words, (n, dev.latched)
        assert got[0] == [(1, w) for w in [0] + words[:-1]], (n, got[0])
        assert got[2] == [x for w, r in zip(words, [0] + words) for x in ((0, w), (1, r))], (n, got[2])
        await b.clean(0, 2)
        # and as the shift register, for a controller outside
        await b.run(1, B, [4, 5, 6, 7], (4, 24, 0), k=n); words = [rnd.randrange(1 << n) for _ in range(3)]
        for w in words:
            await b.write(TX, [(~w & (1 << n) - 1) << 8 - n], 1)
            dev = SpiController(4, 5, 6, 7, 6, [w << 8 - n], b.n + 60, lead=60, cut=2 * n, lag=24); b.devices[:] = [dev]
            assert await b.recv(1, 1) == [(0, w)], (n, w)
            assert int("".join(map(str, dev.sampled)), 2) == ~w & (1 << n) - 1, (n, w, dev.sampled); await b.clocks(60)
        await b.clean(1)


CAN_250K, CAN_125K = (16, 120, 120), (16, 360, 120)              # guard, start to sample, sample to end


def can_heard(ident, data=(), remote=None, good=1):
    """What a receiver tells the host about a frame."""
    m = [w & 255 for w in can_message(ident, data, remote)]
    return [(0, m[0] >> 6)] + [(0, x) for x in m[1:]] + [(0, good)]


@cocotb.test(timeout_time=30, timeout_unit="ms")
async def can_sender(dut):
    """Through a transceiver to a reference node, 0.1% fast: long runs, 8 bytes, a request. Then nobody is there."""
    assert can_crc([int(x) for c in b"123456789" for x in f"{c:08b}"]) == [int(x) for x in f"{0x059E:015b}"]
    b = await bench(dut); await b.load("can")
    node = CanNode(None, 239.76); b.devices.append(CanTransceiver(0, 1, node))
    await b.run(2, MONITOR, [1, 0, 1], CAN_250K); await b.run(0, A, [0, 0, 1], CAN_250K)
    frames = [(0x000, bytes(2)), (0x7FF, b"\xff\xff\x00"), (0x2A5, b"\x11\x22\x3c\x44\x55\x66\x77\x88")]
    heard = [x for f in frames for x in can_heard(*f)] + can_heard(0x123, remote=5)
    got = await b.talk({0: [w for f in frames for w in can_message(*f)] + can_message(0x123, remote=5)},
                       {2: len(heard)}, limit=4000)
    assert got[2] == heard, got
    assert node.log == [(i, d, True) for i, d in frames] + [(0x123, 5, True)], node.log
    await b.clean(0, 2)
    node.ack = False
    await b.talk({0: can_message(0x55, b"\x01")}, {2: 5}, limit=2000)
    await b.clocks(3000); assert (await b.read(STATUS, 1, 0))[0] & FAULT


@cocotb.test(timeout_time=30, timeout_unit="ms")
async def can_receiver(dut):
    """From a reference node, 0.1% slow. A frame with a wrong CRC is reported and not acknowledged."""
    b = await bench(dut); await b.load("can")
    frames = [(0x000, bytes(3)), (0x456, b"\xde\xad\xbe\xef\x00\xff\x0f\xf8"), (0x7F0, 8)]
    node = CanNode(None, 240.24); b.devices.append(CanTransceiver(0, 1, node))
    await b.run(0, B, [1, 0, 1], CAN_250K); await b.clocks(12 * 240); node.queue += frames
    heard = [x for i, d in frames[:2] for x in can_heard(i, d)] + can_heard(0x7F0, remote=8)
    got = await b.talk({}, {0: len(heard)}, limit=4000); assert got[0] == heard, got
    await b.clocks(3000); assert node.log == ["sent"] * 3; await b.clean(0)
    node.spoil = True; node.queue.append((0x111, b"\x42"))
    got = await b.talk({}, {0: 5}, limit=2000); assert got[0] == can_heard(0x111, b"\x42", good=0), got
    await b.clocks(3000); assert node.log[3:] == ["no ack"]
    assert (await b.read(STATUS, 1, 0))[0] & (FAULT | LATE | OVF) == FAULT


@cocotb.test(timeout_time=30, timeout_unit="ms")
async def can_broken_trailer(dut):
    """A frame counts only if its delimiters and its end are clean. The next frame, right after, does."""
    b = await bench(dut); await b.load("can")
    node = CanNode(None, 240); b.devices.append(CanTransceiver(0, 1, node))
    await b.run(0, B, [1, 0, 1], CAN_250K); await b.clocks(12 * 240)
    for dirty in (0, 1, 2, 7):                                    # CRC delimiter, ACK delimiter, end of frame
        node.dirty = dirty; node.queue.append((0x155, b"\x0f"))
        got = await b.talk({}, {0: 5}, limit=2000); assert got[0] == can_heard(0x155, b"\x0f", good=0), (dirty, got)
        assert (await b.read(STATUS, 1, 0))[0] & (FAULT | LATE | OVF) == FAULT
        await b.clocks(3000); node.dirty = None; await b.write(STATUS, [0], 0)
        node.queue += [(0x2AA, b"\xf0"), (0x2AB, b"")]
        got = await b.talk({}, {0: 9}, limit=2000)
        assert got[0] == can_heard(0x2AA, b"\xf0") + can_heard(0x2AB), (dirty, got)
        await b.clocks(3000); await b.clean(0)
    node.dirty = 8; node.queue.append((0x155, b"\x0f"))            # the last bit of the end: a receiver takes the frame
    got = await b.talk({}, {0: 5}, limit=2000); assert got[0] == can_heard(0x155, b"\x0f"), got


@cocotb.test(timeout_time=30, timeout_unit="ms")
async def can_sender_needs_a_clean_end(dut):
    """Somebody spoils the end of an acknowledged frame, down to its very last bit: it was not delivered."""
    b = await bench(dut); await b.load("can")
    node = CanNode(None, 240); b.devices.append(CanTransceiver(0, 1, node))
    await b.run(0, A, [0, 0, 1], CAN_250K)
    for dirty in (None, 1, 2, 7, 8, None):
        node.dirty_rx = dirty; await b.write(TX, can_message(0x123, b"\x55"), 0); await b.clocks(90 * 240)
        s = (await b.read(STATUS, 1, 0))[0] & (FAULT | LATE | OVF)
        assert s == (0 if dirty is None else FAULT), (dirty, hex(s)); await b.write(STATUS, [0], 0)


@cocotb.test(timeout_time=30, timeout_unit="ms")
async def can_back_to_back(dut):
    """With the next message ready, the gap is three bits, and at most eight clocks more, at both speeds."""
    b = await bench(dut); await b.load("can")
    for d in (CAN_250K, CAN_125K):
        bit = d[1] + d[2]; node, rec = CanNode(None, bit), Recorder(1); b.devices[:] = [rec, CanTransceiver(0, 1, node)]
        await b.run(0, A, [0, 0, 1], d)
        one, two = can_message(0x123), can_message(0x2A5, b"\x3c"); await b.write(TX, one, 0)
        start = None
        while start is None:
            await b.clocks(100); start = next((n for n, v in rec.ev if not v), None)
        frame = len(node.bits(0x123, b"")) + 10                    # with delimiters, acknowledge and end
        await b.send(0, two); await b.clocks((frame + 75) * bit)
        assert node.log == [(0x123, b"", True), (0x2A5, b"\x3c", True)], node.log
        again = next(n for n, v in rec.ev if not v and n > start + frame * bit) - start - (frame + 3) * bit
        assert 0 <= again <= 8, (start, bit, again)                # A drops the start bit as soon as it can
        await b.clean(0)


@cocotb.test(timeout_time=30, timeout_unit="ms")
async def can_waits_for_somebody_elses_frame(dut):
    """The next message arrives in the middle of another node's frame, wherever: it has to wait for the end."""
    b = await bench(dut); await b.load("can")
    node = CanNode(None, 240)                                      # and one more to acknowledge it: A doesn't
    b.devices.append(CanTransceiver(0, 1, node, CanNode(None, 240)))
    await b.run(0, A, [0, 0, 1], CAN_250K)
    for at in (3, 30, 47, 61, 77, 90):                             # bits into it; 0x7c has runs of five ones
        node.log.clear(); await b.write(TX, can_message(0x123), 0); await b.clocks(75 * 240)
        node.queue.append((0x123, bytes([0x7C] * 8))); await b.clocks(at * 240)
        await b.write(TX, can_message(0x124), 0); await b.clocks(240 * 240)
        assert node.log == [(0x123, b"", True), "sent", (0x124, b"", True)], (at, node.log)
        await b.clean(0)


@cocotb.test(timeout_time=30, timeout_unit="ms")
async def can_slow_host(dut):
    """The host leaves the sender without data in the middle of a frame. It lets go of the bus at once."""
    b = await bench(dut); await b.load("can")
    node = CanNode(None, 240); b.devices.append(CanTransceiver(0, 1, node))
    await b.run(0, A, [0, 0, 1], CAN_250K)
    m = can_message(0x123, b"\x01\x02"); await b.write(TX, m[:3], 0)
    await b.clocks(50 * 240)
    assert int(dut.pads.value) & 1 and (await b.read(STATUS, 1, 0))[0] & (FAULT | LATE | OVF) == FAULT
    assert node.log and "error" in node.log[0], node.log
    await b.write(TX, m[3:], 0); await b.clocks(1000)
    assert (await b.read(STATUS, 1, 0))[0] & (FAULT | LATE | OVF) == FAULT
    await b.write(STATUS, [0], 0); node.log.clear()
    await b.write(TX, can_message(0x124, b"\x07"), 0); await b.clocks(80 * 240)
    assert node.log == [(0x124, b"\x07", True)], node.log
    await b.clean(0)


@cocotb.test(timeout_time=30, timeout_unit="ms")
async def can_arbitration(dut):
    """125 kbit/s, one open-drain wire. While a frame is on it two senders get theirs ready and then start
    together. The lower identifier wins, unharmed. When that is not Duet its host is told, and sends again."""
    b = await bench(dut); await b.load("can")
    for t, role in ((2, MONITOR), (1, B), (0, A)): await b.run(t, role, [0, 0, 0], CAN_125K, od=7)
    node = CanNode(0, 480); b.devices.append(node); await b.clocks(12 * 480)
    node.queue += [(0x400, b""), (0x300, b"\x07")]
    await b.clocks(10 * 480)
    got = await b.talk({0: can_message(0x2FF, b"\x66") + can_message(0x301, b"\x01\x02\x03\x04\x05")},
                       {1: 14, 2: 14}, limit=4000)
    assert got[1] == got[2] == can_heard(0x400) + can_heard(0x2FF, b"\x66") + can_heard(0x300, b"\x07"), got
    await b.clocks(3000); assert node.log == ["sent", "lost", (0x2FF, b"\x66", True), "sent"], node.log
    assert (await b.read(STATUS, 1, 0))[0] & (FAULT | LATE | OVF) == FAULT
    await b.write(STATUS, [0], 0)
    got = await b.talk({0: can_message(0x301, b"\x01")}, {1: 5, 2: 5}, limit=2000)
    assert got[1] == got[2] == can_heard(0x301, b"\x01"), got
    await b.clocks(3000); await b.clean(0, 1, 2)


@cocotb.test(timeout_time=8, timeout_unit="ms")
async def onewire_controller(dut):
    """READ ROM from a reference device, watched by a monitor; then again with nobody there."""
    b = await bench(dut); await b.load("onewire")
    dev = OneWireDevice(0, US, ROM); b.devices.append(dev)
    await b.run(2, MONITOR, [0], OW_D, od=1); await b.run(0, A, [0], OW_D, od=1)
    got = await b.talk({0: message([0x33] + [0xFF] * 8)}, {0: 9, 2: 18})
    assert got[0] == [(1, x) for x in [0x33] + ROM], got
    assert got[2][1::2] == got[0] and got[2][0] == (0, 0x33), got
    await b.clocks(700 * US)
    assert dev.log == ["R", 0x33, "R"], dev.log
    await b.clean(0, 2)
    b.devices.clear(); await b.write(TX, message([0xCC]), 0); await b.clocks(2000 * US)
    assert (await b.read(STATUS, 1, 0))[0] & FAULT


@cocotb.test(timeout_time=8, timeout_unit="ms")
async def onewire_device(dut):
    b = await bench(dut); await b.load("onewire")
    await b.run(0, B, [0], OW_D, od=1); await b.run(2, MONITOR, [0], OW_D, od=1)
    await b.write(TX, [0xFF] + message([0x5A, 0xC1], RESTART), 0)
    dev = OneWireMaster(0, US, [0xBE], 2, b.n + 100); b.devices.append(dev)
    got = await b.talk({}, {2: 6, 0: 3})
    assert got[0][0] == (0, 0xBE) and got[2][1::2] == [(1, 0xBE), (1, 0x5A), (1, 0xC1)], got
    await b.clocks(1000 * US)
    assert dev.done and dev.present and dev.got == [0x5A, 0xC1]
    await b.clean(0, 2)
    for one, zero in ((1, 60), (14, 75), (6, 118)):               # the corners of what a controller may do
        await b.write(TX, [0xFF, 0xFF | RESTART], 0)
        dev = OneWireMaster(0, US, [0xBE, 0x0F], 0, b.n + 100, one, zero); b.devices[:] = [dev]
        got = await b.talk({}, {0: 2}); assert got[0] == [(0, 0xBE), (0, 0x0F)], (one, zero, got)
        await b.clocks(1200 * US); assert dev.done and dev.present
        s = (await b.read(STATUS, 1, 0))[0]; assert not s & (FAULT | LATE | OVF), (one, zero, hex(s))
    await b.clean(0)


@cocotb.test(timeout_time=8, timeout_unit="ms")
async def ps2_device(dut):
    b = await bench(dut); await b.load("ps2")
    dev, data = Ps2Host(0, 1), [0x1C, 0xF0, 0x00, 0xFF, 0x5A]; b.devices.append(dev)
    for t, role in ((1, B), (2, MONITOR), (0, A)): await b.run(t, role, [0, 1], (60, 120, 24), od=3)
    got = await b.talk({0: data}, {1: 5, 2: 5})
    assert got[1] == got[2] == [(0, x) for x in data], got
    assert dev.got == data and not dev.errors
    await b.clean(0, 1, 2)


@cocotb.test(timeout_time=60, timeout_unit="ms")
async def ps2_inhibit(dut):
    """At the real 12.5 kHz: a host that stops the clock before a byte and in the middle of one gets it all again."""
    b = await bench(dut); await b.load("ps2")
    q = 1200                                                       # 20 us
    dev = Ps2Host(0, 1, [(0, 30 * q), (52 * q, 60 * q)]); b.devices.append(dev)
    await b.run(0, A, [0, 1], (q, 2 * q, 24), od=3); await b.write(TX, [0x1C, 0xF0, 0x5A], 0)
    await b.clocks(220 * q)
    assert dev.got == [0x1C, 0xF0, 0x5A] and not dev.errors, (dev.got, dev.errors)
    # Stop it for 150 us at any point of a byte, counted in falling edges and quarter periods after them.
    # Until the eleventh edge the host has no byte, so it must come again; after that it must not.
    rec = Recorder(3); b.devices.append(rec)
    for edges in (1, 5, 9, 10, 11):
        for late in (1, 5, 9, 13):                                 # of 16 parts of a clock period
            await b.clocks(20 * q); rec.ev.clear(); dev.got.clear(); dev.bits.clear(); dev.inhibit = ()
            await b.write(TX, [0xA5], 0); falls = 0
            while falls < edges:
                await b.clocks(20); falls = sum(not e & 1 and p & 1 for (_, p), (_, e) in zip([(0, 3)] + rec.ev, rec.ev))
            dev.inhibit = [(b.n + late * q // 4, b.n + late * q // 4 + 9000)]
            await b.clocks(75 * q); assert dev.got == [0xA5] and not dev.errors, (edges, late, dev.got, dev.errors)
    # data changes 5 us or more after the clock rises, and as long before it falls
    clock = [n for (_, p), (n, e) in zip(rec.ev, rec.ev[1:]) if (p ^ e) & 1]
    for (_, p), (n, e) in zip(rec.ev, rec.ev[1:]):
        if (p ^ e) & 2 and p & 1: assert all(abs(n - c) >= 300 for c in clock), n
    await b.clean(0)


@cocotb.test(timeout_time=8, timeout_unit="ms")
async def ps2_host(dut):
    """From a reference device; then a byte with the wrong parity raises the fault flag."""
    b = await bench(dut); await b.load("ps2")
    await b.run(0, B, [0, 1], (60, 120, 24), od=3)
    b.devices.append(Ps2Device(0, 1, 60, [0xE0, 0x75, 0x07], b.n + 400))
    assert (await b.talk({}, {0: 3}))[0] == [(0, 0xE0), (0, 0x75), (0, 0x07)]
    await b.clocks(300); await b.clean(0)
    b.devices[:] = [Ps2Device(0, 1, 60, [0x75], b.n + 300, spoil=[0])]
    await b.clocks(4000)
    assert (await b.read(STATUS, 1, 0))[0] & FAULT


def jtag_scan(ir, dr, n):
    """TMS/TDI pairs from Run-Test/Idle and back: a 4-bit IR scan if ir is given, then n bits of DR."""
    bits = []
    for head, v, k in ([([1, 1, 0, 0], ir, 4)] if ir is not None else []) + [([1, 0, 0], dr, n)]:
        bits += [(m, 0) for m in head] + [(int(i == k - 1), v >> i & 1) for i in range(k)] + [(1, 0), (0, 0)]
    return bits


def lsb_bytes(bits): return [sum(b << i for i, b in enumerate(bits[j:j + 8])) for j in range(0, len(bits), 8)]


JTAG = [(1, 0)] * 5 + [(0, 0)] + jtag_scan(None, 0, 32) + jtag_scan(2, 0xA7, 8) + jtag_scan(None, 0x3C, 8)
JTAG += [(0, 0)] * (-len(JTAG) % 8)


@cocotb.test(timeout_time=8, timeout_unit="ms")
async def jtag_controller(dut):
    """Reset, IDCODE, then write and read back a register of a reference TAP."""
    b = await bench(dut); await b.load("jtag")
    dev = JtagTap(0, 1, 2, 3, 0x149511C3, reg=0x55); b.devices.append(dev)
    await b.run(2, MONITOR, [0, 1, 2, 3], (45, 0, 0)); await b.run(0, A, [0, 1, 2, 3], (45, 0, 0))
    tms, tdi = (lsb_bytes([x[i] for x in JTAG]) for i in (0, 1))
    got = await b.talk({0: [w for p in zip(tms, tdi) for w in p]}, {0: len(tms), 2: 3 * len(tms)}, burst=2)
    tdo = [w >> i & 1 for _, w in got[0] for i in range(8)]
    assert sum(v << i for i, v in enumerate(tdo[9:41])) == 0x149511C3
    assert lsb_bytes(tdo[56:64]) == [0x55] and lsb_bytes(tdo[69:77]) == [0xA7] and dev.reg == 0x3C
    seen = [w >> i & 1 for s, w in got[2] if not s for i in range(8)]
    assert list(zip(seen[::2], seen[1::2])) == JTAG
    assert [w for w in got[2] if w[0]] == got[0]
    await b.clean(0, 2)


@cocotb.test(timeout_time=8, timeout_unit="ms")
async def jtag_device(dut):
    b = await bench(dut); await b.load("jtag")
    await b.write(TX, [0xC5, 0x3A, 0x0F], 0)
    await b.run(0, B, [0, 1, 2, 3], (45, 0, 0))
    dev = JtagController(0, 1, 2, 3, 80, JTAG[:24], b.n + 200); b.devices.append(dev)
    got = (await b.talk({}, {0: 6}))[0]
    seen = [w >> i & 1 for _, w in got for i in range(8)]
    assert list(zip(seen[::2], seen[1::2])) == JTAG[:24]
    assert lsb_bytes(dev.got) == [0xC5, 0x3A, 0x0F]
    await b.clean(0)


def swd_request(addr, read):
    """addr: APnDP in bit 0, A[2] and A[3] above it."""
    r = [addr & 1, read, addr >> 1 & 1, addr >> 2 & 1]
    return lsb_bytes([1, *r, sum(r) % 2, 0, 1])[0]


def swd_data(v): return [*v.to_bytes(4, "little"), bin(v).count("1") % 2]


@cocotb.test(timeout_time=8, timeout_unit="ms")
async def swd_controller(dut):
    """Read an ID, write a register, read it back, then have a write refused with WAIT."""
    b = await bench(dut); await b.load("swd")
    dev, v = SwdTarget(0, 1, {0: 0x2BA01477, 2: 0}), 0xDEADBEEF; b.devices.append(dev)
    await b.run(2, MONITOR, [0, 1], (40, 0, 0)); await b.run(0, A, [0, 1], (40, 0, 0))
    r0, w2, r2 = swd_request(0, 1), swd_request(2, 0), swd_request(2, 1)
    words = message([0xFF] * 7 + [0x3F]) + message([r0]) + message([w2] + swd_data(v)) + message([r2])
    got = await b.talk({0: words}, {0: 13, 2: 21})
    ok, reply = (1, 0x20), lambda x: [(1, d) for d in x.to_bytes(4, "little")] + [(1, bin(x).count("1") % 2 << 7)]
    assert got[0] == [ok, *reply(0x2BA01477), ok, ok, *reply(v)], got[0]
    sent = [(0, d) for d in v.to_bytes(4, "little")] + [(0, bin(v).count("1") % 2 << 7)]
    assert got[2] == [(0, r0), ok, *reply(0x2BA01477), (0, w2), ok, *sent, (0, r2), ok, *reply(v)], got[2]
    dev.ack = 2
    got = await b.talk({0: message([w2] + swd_data(1))}, {0: 1}); assert got[0] == [(1, 0x40)]
    dev.ack = 1
    got = await b.talk({0: message([r2])}, {0: 6}); assert got[0] == [ok, *reply(v)]
    assert dev.log == ["reset", ("read", 0), ("write", 2, v), ("read", 2), "refused", ("read", 2)], dev.log
    await b.clean(0)


@cocotb.test(timeout_time=8, timeout_unit="ms")
async def swd_target(dut):
    b = await bench(dut); await b.load("swd")
    await b.run(0, B, [0, 1], (40, 0, 0))
    v = 0x0BC12477; await b.write(TX, [1, *swd_data(v)[:3]], 0)
    dev = SwdHost(0, 1, 100, [(swd_request(0, 1), None), (swd_request(2, 0), 0x12345678)], b.n + 1000)
    b.devices.append(dev)
    got = (await b.talk({0: [*swd_data(v)[3:], 1]}, {0: 7}))[0]
    par = bin(0x12345678).count("1") % 2 << 7
    assert got == [(0, x) for x in (swd_request(0, 1), swd_request(2, 0), 0x78, 0x56, 0x34, 0x12, par)], got
    await b.clocks(1000)
    assert dev.done and dev.got == [(1, v, True), (1, None, None)], dev.got
    # any number of ones and zeros in the reset, and silence after a request with the wrong parity
    for ones, zeros in ((50, 2), (51, 3), (55, 2), (56, 7), (57, 5)):
        dev = SwdHost(0, 1, 100, [(swd_request(0, 1), None)], b.n + 500, ones, zeros); b.devices[:] = [dev]
        got = (await b.talk({0: [1, *swd_data(v)]}, {0: 1}))[0]; assert got == [(0, swd_request(0, 1))], (ones, zeros, got)
        while not dev.done: await b.clocks(200)
        assert dev.got == [(1, v, True)], (ones, zeros, dev.got)
    # the fastest clock that fw/swd.duet promises, at every phase to the thread's slot
    for phase in range(4):
        dev = SwdHost(0, 1, 60, [(swd_request(0, 1), None), (swd_request(2, 0), 0x12345678)], b.n + 500 + phase)
        b.devices[:] = [dev]; got = (await b.talk({0: [1, *swd_data(v), 1]}, {0: 7}))[0]
        while not dev.done: await b.clocks(200)
        assert got[2:] == [(0, x) for x in (0x78, 0x56, 0x34, 0x12, par)], (phase, got)
        assert dev.got == [(1, v, True), (1, None, None)], (phase, dev.got)
        await b.clean(0)
    dev = SwdHost(0, 1, 100, [(swd_request(0, 1) ^ 0x20, None)], b.n + 500); b.devices[:] = [dev]
    while not dev.done: await b.clocks(200)
    assert dev.got == [(7, None, None)] and (await b.read(RX, 1, 0))[0] >> 15 == 0, dev.got
    await b.clean(0)


# ---- protocols that the hardware was not designed for: written after it was frozen ---------------------------

WS_D = (24, 12, 3000)                                             # 0.4, 0.2 and 50 us


def msb_bits(data): return [b >> i & 1 for b in data for i in range(7, -1, -1)]


@cocotb.test(timeout_time=4, timeout_unit="ms")
async def ws2812_controller(dut):
    """Two refreshes of a strip that checks each pulse against the datasheet. A monitor reads them too."""
    b = await bench(dut); await b.load("ws2812")
    dev = Ws2812Strip(0, 60); b.devices.append(dev)
    await b.run(2, MONITOR, [0], WS_D); await b.run(0, A, [0], WS_D); await b.clocks(100)
    one, two = [0xFF, 0x00, 0xA5, 0x3C, 0x81, 0x7E], [0x00, 0x01, 0x80]
    await b.write(TX, message(one)[:4], 0); await b.send(0, message(one)[4:] + message(two))
    got = {2: await b.recv(2, 9)}
    await b.clocks(7000)
    assert dev.refreshes == [one, two] and not dev.errors, (dev.refreshes, dev.errors)
    dut._log.info(f"longest low inside a refresh: {dev.longest:.2f} us")
    assert dev.longest < 5
    assert [w for _, w in got[2]] == one + two
    await b.clean(0, 2)


@cocotb.test(timeout_time=8, timeout_unit="ms")
async def ws2812_listeners(dut):
    """B and a monitor read outside controllers at both ends of the datasheet's tolerance."""
    b = await bench(dut); await b.load("ws2812"); rnd = random.Random(5)
    for zero, one, period in ((0.25, 0.65, 1.2), (0.4, 0.8, 1.25), (0.55, 0.95, 1.4)):
        frames = [[rnd.getrandbits(8) for _ in range(n)] for n in (3, 3)]
        dev = Ws2812Sender(0, 60, [msb_bits(f) for f in frames], b.n + 4000, zero, one, period); b.devices[:] = [dev]
        await b.clocks(10)
        await b.run(0, B, [0], WS_D); await b.run(1, MONITOR, [0], WS_D)
        got = await b.talk({}, {0: 6, 1: 6})
        while not dev.done: await b.clocks(200)
        assert got == {t: [(0, x) for f in frames for x in f] for t in (0, 1)}, (zero, got, frames)
        await b.clean(0, 1)


@cocotb.test(timeout_time=8, timeout_unit="ms")
async def ws2812_broken_refresh(dut):
    """A refresh that stops inside a byte is a fault, and the next one is read from its first bit."""
    b = await bench(dut); await b.load("ws2812")
    dev = Ws2812Sender(0, 60, [msb_bits([0x5A])[:5], msb_bits([0xC3])], b.n + 4000); b.devices.append(dev)
    await b.clocks(10); await b.run(0, B, [0], WS_D)
    assert (await b.talk({}, {0: 1}))[0] == [(0, 0xC3)]
    s = (await b.read(STATUS, 1, 0))[0]
    assert s & FAULT and not s & (LATE | OVF)


@cocotb.test(timeout_time=60, timeout_unit="ms")
async def dali_controller(dut):
    """At the real 1200 bit/s: a command, the answer of a device, and what a monitor and a listener make of both."""
    b = await bench(dut); await b.load("dali"); te = 25000; d = (te // 2, te, 0)
    dev = DaliNode(0, te, [(0, [0x6B])], b.n + 55 * te); b.devices.append(dev)      # answers 13 half bits later
    for t, role in ((1, B), (2, MONITOR), (0, A)): await b.run(t, role, [0], d, od=1)
    await b.write(TX, message([0xA3, 0x90]), 0)
    while not dev.done: await b.clocks(5000)
    await b.clocks(3 * te)
    assert dev.heard == [[0xA3, 0x90], [0x6B]] and not dev.errors, (dev.heard, dev.errors)
    for t in (1, 2): assert await b.recv(t, 3) == [(0, 0xA3), (0, 0x90), (0, 0x6B)]
    await b.clean(0, 1, 2)


@cocotb.test(timeout_time=60, timeout_unit="ms")
async def dali_device(dut):
    """A device of two threads, one that listens and one that answers. The controller's clock is up to 10% off.
    Ten times the real speed, to keep the simulation short."""
    b = await bench(dut); await b.load("dali"); te = 2500; d = (te // 2, te, 0)
    for off in (0.9, 1.0, 1.1):
        dev = DaliNode(0, round(te * off), [(4, [0xFE, 0x01]), (30, [0x55, 0xAA])], b.n + 2000, te); b.devices[:] = [dev]
        await b.run(0, B, [0], d, od=1); await b.run(1, A, [0], d, od=1)
        assert await b.recv(0, 2, 400) == [(0, 0xFE), (0, 0x01)], off
        await b.clocks(8 * te)
        await b.write(TX, message([0x96]), 1)
        assert await b.recv(0, 1, 400) == [(0, 0x96)], off
        assert await b.recv(0, 2, 400) == [(0, 0x55), (0, 0xAA)], off
        while not dev.done: await b.clocks(200)
        assert dev.heard == [[0xFE, 0x01], [0x96], [0x55, 0xAA]] and not dev.errors, (off, dev.heard, dev.errors)
        await b.clean(0, 1)


@cocotb.test(timeout_time=60, timeout_unit="ms")
async def dali_broken_frame(dut):
    """A frame that stops inside a byte is a fault. The next one is read from its start."""
    b = await bench(dut); await b.load("dali"); te = 2500
    dev = DaliNode(0, te, [(10, [0x42, 0x17])], b.n + 25000); b.devices.append(dev)
    await b.run(0, B, [0], (te // 2, te, 0), od=1)

    class Stub(Script):                                           # a start bit and three bits: 1 0 1
        def run(self):
            for half in (0, 1, 0, 1, 1, 0, 0, 1):
                self.out[0] = None if half else 0; yield from self.wait(te)
            self.out[0] = None
    b.devices.append(Stub([0], b.n + 500))
    assert await b.recv(0, 2, 400) == [(0, 0x42), (0, 0x17)]
    s = (await b.read(STATUS, 1, 0))[0]
    assert s & FAULT and not s & (LATE | OVF)


# ---- understudies: a thread that has only listened takes over in the middle of a message ----------------------

async def target_dies(b, dies, messages, back=None, **target):
    """Power is lost `dies` clocks after the first START. The host of the understudy hears every byte written, keeps a copy of the
    registers from them, and gives the reply to a read as soon as it knows the pointer. The controller must not notice anything."""
    await b.run(0, B, [0, 1], I2C_D, k=0x84, od=3)
    start = b.n + 200; real = I2cTarget(0, 1, 0x42, **target); regs = list(real.mem)
    c = I2cController(0, 1, 45, messages, start)
    b.devices[:] = [Mortal(real, start + dies, None if back is None else start + dies + back), c]
    got, told = [], [x for a, m in messages if a >> 1 == 0x42 for x in [a, *(m if not a & 1 else [])]]
    reads = [(m, regs[messages[i - 1][1][0]:][:m]) for i, (a, m) in enumerate(messages) if a & 1]
    want = [x for _, r in reads for x in r]
    while not c.done:
        got += [w & 255 for w in await b.read(RX, 4, 0) if w >> 15]
        if reads and len(got) >= 2: await b.write(TX, message(reads.pop(0)[1]), 0)
    late = b.n < start + dies
    await b.clocks(300); got += [w & 255 for w in await b.read(RX, 4, 0) if w >> 15]
    assert c.acks == [int(a >> 1 == 0x42) for a, m in messages for _ in range(1 if a & 1 or a >> 1 != 0x42 else 1 + len(m))], (dies, c.acks)
    assert c.got == want, (dies, c.got, want)
    assert got == told, (dies, got)
    wrote = [x for a, m in messages if a == 0x84 for x in m[1:]]; kept = [x for x in real.log if isinstance(x, int)]
    if back is None: assert kept == wrote[:len(kept)], (dies, kept)
    s = (await b.read(STATUS, 1, 0))[0]; await b.write(STATUS, [0], 0)
    assert not s & (LATE | OVF) and b.contention == 0, (dies, hex(s))
    return "lives" if late else "dies", bool(s & FAULT), kept == wrote


I2C_WRITES = [(0x84, [0x10, 1, 2, 3, 4, 5]), (0x84, [0x20, 9]), (0x66, [7]), (0x84, [0x40, 8])]
I2C_REGISTER = [(0x84, [0x20]), (0x85, 3), (0x84, [0x30, 7])]


@cocotb.test(timeout_time=8, timeout_unit="ms")
async def understudy_for_a_target_early(dut):
    b = await bench(dut); await b.load("i2c_understudy_b")
    for d in range(200, 7500, 531): assert (await target_dies(b, d, I2C_WRITES))[1:] == (True, False), d        # FAULT: the host knows


@cocotb.test(timeout_time=8, timeout_unit="ms")
async def understudy_for_a_target_late(dut):
    b = await bench(dut); await b.load("i2c_understudy_b")
    for d in range(7500, 14500, 531): assert (await target_dies(b, d, I2C_WRITES))[1:] == (True, False), d
    assert await target_dies(b, 10**6, I2C_WRITES) == ("lives", False, True)


@cocotb.test(timeout_time=8, timeout_unit="ms")
async def understudy_for_a_target_in_an_acknowledge(dut):
    """It dies while it pulls the line low, before, during and after the clock pulse: alone, that is a NACK or a STOP."""
    b = await bench(dut); await b.load("i2c_understudy_b")
    for d in range(1540, 1740, 13): await target_dies(b, d, I2C_WRITES[1:])


@cocotb.test(timeout_time=12, timeout_unit="ms")
async def understudy_for_a_target_in_a_read(dut):
    """Register read. From the pointer to the last byte, the understudy says each bit after the target, and all of it without."""
    b = await bench(dut); await b.load("i2c_understudy_b")
    for d in [*range(3000, 11200, 401), *range(5630, 5820, 37)]: await target_dies(b, d, I2C_REGISTER)
    assert await target_dies(b, 10**6, I2C_REGISTER) == ("lives", False, True)


@cocotb.test(timeout_time=8, timeout_unit="ms")
async def understudy_and_an_odd_target(dut):
    """One that holds the clock, before a byte or an acknowledge, and dies meanwhile; one that acknowledges late, or refuses: it lives, but the
    understudy can't tell, and says FAULT; one that comes back."""
    b = await bench(dut); await b.load("i2c_understudy_b")
    for d in (5300, 5500, 5700, 6500): await target_dies(b, d, I2C_REGISTER, stretch=300)
    for d in (1600, 1750, 1850, 3450): await target_dies(b, d, I2C_WRITES, ack_stretch=200)
    assert await target_dies(b, 10**6, I2C_WRITES, ack_stretch=200) == ("lives", False, True)
    assert await target_dies(b, 10**6, I2C_WRITES, ack_stretch=200, late=True) == ("lives", True, True)
    assert await target_dies(b, 10**6, I2C_WRITES, room=3) == ("lives", True, False)
    for d, back in ((1650, 700), (3300, 2500), (6000, 4000)): await target_dies(b, d, I2C_WRITES, back)


@cocotb.test(timeout_time=8, timeout_unit="ms")
async def understudy_with_a_silent_host(dut):
    """It never gets a reply to say. It stays out of reads, never holds the clock, and is there for the next write."""
    b = await bench(dut); await b.load("i2c_understudy_b"); held = [0]

    class Watch:
        def step(self, n, pads, drive): held[0] += int(dut.uio_oe.value) & 1
    for d, acks in ((10**6, [1] * 6), (3500, [1, 1, 0, 1, 1, 1]), (7000, [1] * 6)):
        await b.run(0, B, [0, 1], I2C_D, k=0x84, od=3)
        real = I2cTarget(0, 1, 0x42); c = I2cController(0, 1, 45, I2C_REGISTER, b.n + 200)
        b.devices[:] = [Mortal(real, b.n + 200 + d), c, Watch()]
        while not c.done: await b.clocks(100)
        await b.clocks(300); assert c.acks == acks, (d, c.acks)
        if d == 10**6: assert c.got == real.mem[0x20:0x23]
        s = (await b.read(STATUS, 1, 0))[0]; assert not s & (LATE | OVF) and bool(s & FAULT) == (d < 10**6), hex(s)
        assert [w & 255 for w in await b.read(RX, 8, 0) if w >> 15][-3:] == [0x84, 0x30, 7]
    assert held == [0]


class LastEdge:
    """The last edge on this line up to clock `until`: when, and to which level."""
    def __init__(self, pin, until): self.pin, self.until, self.level, self.at = pin, until, 1, 0

    def step(self, n, pads, drive):
        v = pads >> self.pin & 1
        if v != self.level and n <= self.until: self.level, self.at = v, n


async def controller_dies(b, dies, understudy, rnd, message):
    """A controller dies during a message. Can another one use the bus afterwards? The understudy may be LATE only if
    the controller died so soon after an edge of the clock, 40 clocks after it fell or 16 after it rose, that what
    follows comes faster than I2C allows."""
    real = I2cTarget(0, 1, 0x42); real.mem = [rnd.choice((0, 0xA5, 0xFF, 0x10)) for _ in range(256)]
    start = b.n + 1500
    edge = LastEdge(0, start + dies)
    b.devices[:] = [real, Mortal(I2cController(0, 1, 45, message if isinstance(message, list) else [message], start), start + dies), edge]
    await b.run(0, A if understudy else MONITOR, [0, 1], (40, 80, 2000), k=0x84, od=3)
    await b.clocks(1500 + dies + 2000 + 2600)
    stuck = int(b.dut.pads.value) & 3 != 3
    if understudy:
        late = (await b.read(STATUS, 1, 0))[0] & LATE
        assert not late or start + dies - edge.at < (16 if edge.level else 40), (dies, start + dies - edge.at)
        await b.write(STATUS, [0], 0)
    before = len(real.log); other = I2cController(0, 1, 45, [(0x84, [0x10, 0xAB])], b.n + 100); b.devices[:] = [real, other]
    while not other.done: await b.clocks(100)
    await b.clocks(200)
    return stuck, other.acks == [1, 1, 1] and real.log[before:] == ["S", 0xAB, "P"]


@cocotb.test(timeout_time=20, timeout_unit="ms")
async def understudy_leaves_a_live_controller_alone(dut):
    """It takes a rest shorter than d3, or sends a STOP in the middle of a read. The understudy never touches the bus: that isn't stuck."""
    b = await bench(dut); await b.load("i2c_understudy_a"); drove = [0]

    class Watch:
        def step(self, n, pads, drive): drove[0] += int(dut.uio_oe.value) & 3 != 0
    for how in (dict(pause=(8, 1, 1800)), dict(pause=(24, 1, 1800)), dict(pause=(40, 1, 1800)), dict(pause=(30, 0, 5000)),
                *(dict(stop_at=k) for k in (28, 32, 33, 34, 42, 43, 51, 52))):
        await b.run(0, A, [0, 1], (40, 80, 2000), k=0x84, od=3)
        real = I2cTarget(0, 1, 0x42); real.mem = [0xFF] * 256
        c = I2cController(0, 1, 45, [(0x84, [0x20]), (0x85, 3), (0x84, [0x10, 0xAB])], b.n + 200, **how); b.devices[:] = [real, c, Watch()]
        while not c.done: await b.clocks(100)
        await b.clocks(4000)
        assert c.acks[-3:] == [1, 1, 1] and real.log[-2:] == [0xAB, "P"] and drove == [0], (how, c.acks, drove)


I2C_READ, I2C_WRITE = (0x85, 4), (0x84, [0x20, 0, 0x5A, 0])


@cocotb.test(timeout_time=20, timeout_unit="ms")
async def understudy_for_a_reading_controller(dut):
    b = await bench(dut); await b.load("i2c_understudy_a"); rnd = random.Random(3)
    for d in [*range(150, 8600, 397), *range(5308, 5316)]:
        assert await controller_dies(b, d, True, rnd, I2C_READ) == (False, True), d


@cocotb.test(timeout_time=20, timeout_unit="ms")
async def understudy_for_a_writing_controller(dut):
    b = await bench(dut); await b.load("i2c_understudy_a"); rnd = random.Random(4)
    for d in [*range(150, 8600, 797), 1650, 1690, 3270, 3310, 4890, 4930]:       # the last six: in an acknowledge
        assert await controller_dies(b, d, True, rnd, I2C_WRITE) == (False, True), d


@cocotb.test(timeout_time=20, timeout_unit="ms")
async def understudy_after_a_repeated_start(dut):
    """The usual register read: a write, a repeated START, a read. The understudy stays silent across it, and steps in after it."""
    b = await bench(dut); await b.load("i2c_understudy_a"); rnd = random.Random(5)
    for d in [*range(1700, 11000, 797), 40000]:                  # the last: a controller that lives
        assert await controller_dies(b, d, True, rnd, [(0x84, [0x20]), (0x85, 3)]) == (False, True), d


@cocotb.test(timeout_time=20, timeout_unit="ms")
async def a_dead_controller_blocks_the_bus(dut):
    """Without the understudy, so that the two tests above mean something."""
    b = await bench(dut); await b.load("i2c_understudy_a"); rnd = random.Random(3)
    ends = [await controller_dies(b, d, False, rnd, I2C_READ) for d in range(150, 8600, 397)]
    acks = [await controller_dies(b, d, False, rnd, I2C_WRITE) for d in (1690, 3310, 4930)]
    dut._log.info(f"next message lost: {sum(not ok for _, ok in ends)} of {len(ends)} reads, {sum(not ok for _, ok in acks)} of 3 acknowledges")
    assert sum(not ok for _, ok in ends) >= 6 and not any(ok for _, ok in acks)


MB_BIT = 208                                                     # 288 kbit/s, 52 clocks to a quarter of a bit
MB_D = (52, 6 * MB_BIT, 15 * MB_BIT)
MB_REGS = {0: 0x1234, 1: 0x00FF, 2: 0xA500}


async def modbus_ask(b, ctl, host, regs, body, dies=None, dev=None, spoil=0, wait=170):
    """One request. `host` is the thread whose host answers it from `regs`. `dev` dies `dies` clocks after its reply begins.
    Returns the controller's view."""
    ctl.replies = []; req = ctl.ask(body, spoil)
    heard = [x for _, x in await b.recv(host, len(req), limit=400)]; assert heard == req
    reply = ModbusDevice.answer(0x11, regs, heard)
    if reply: await b.write(TX, message(reply), host)
    if dies is not None:
        while not (dev.uart.frame or dev.uart.queue): await b.clocks(10)
        await b.clocks(dies + 1); b.devices.remove(dev)
    for _ in range(wait):
        await b.clocks(2 * MB_BIT)
        if ctl.replies: break
    await b.clocks(20 * MB_BIT)
    return ctl.replies, [reply] if reply else []


@cocotb.test(timeout_time=20, timeout_unit="ms")
async def modbus_device(dut):
    """Duet as the device: reads, a write, an exception. Requests for others and damaged ones get no answer."""
    b = await bench(dut); await b.load("modbus"); regs = dict(MB_REGS); ctl = ModbusController(0, MB_BIT)
    await b.run(0, B, [0], MB_D, k=0x1101, od=1); await b.clocks(20 * MB_BIT); b.devices.append(ctl)
    for body, spoil, n in (([0x11, 3, 0, 0, 0, 3], 0, 11), ([0x12, 3, 0, 0, 0, 1], 0, 0), ([0x11, 3, 0, 0, 0, 1], 4, 0),
                           ([0x11, 6, 0, 1, 0xBE, 0xEF], 0, 8), ([0x11, 3, 0, 1, 0, 1], 0, 7), ([0x11, 3, 0, 9, 0, 1], 0, 5)):
        got, want = await modbus_ask(b, ctl, 0, regs, body, spoil=spoil, wait=30 + 6 * n)
        assert got == want and sum(map(len, got)) == n, (body, got, want)
    assert regs[1] == 0xBEEF and ctl.uart.errors == 0
    await b.clean(0)


async def modbus_dies(dut, moments):
    """The device goes silent at each of these moments of its reply. The controller gets the whole reply, and no gap that ends a message."""
    b = await bench(dut); await b.load("modbus")
    for at in moments:
        ctl, dev = ModbusController(0, MB_BIT), ModbusDevice(0, MB_BIT, 0x11, MB_REGS); b.devices[:] = [ctl, dev]
        await b.run(0, B, [0], MB_D, k=0x1100, od=1); await b.clocks(20 * MB_BIT)
        got, want = await modbus_ask(b, ctl, 0, dict(MB_REGS), [0x11, 3, 0, 0, 0, 2], at, dev)
        assert got == want and len(got[0]) == 9 and ctl.uart.errors == 0, (at, got, want)
        # FAULT says that the understudy had to send something: a 0 was still to come (the pull-up makes the 1s)
        zeros = [i * MB_BIT for i, v in enumerate(v for x in want[0] for v in (0, *(x >> k & 1 for k in range(8)), 1)) if not v]
        s = (await b.read(STATUS, 1, 0))[0]; assert not s & OVF
        if zeros[-1] > at + 20: assert s & FAULT, (at, hex(s))
        if zeros[-1] + MB_BIT < at: assert not s & FAULT, (at, hex(s))
        await b.write(STATUS, [0], 0)
    assert b.contention == 0


# The reply is 90 bits of 208 clocks. The moments cover every part of a bit, and the gaps between bytes.
@cocotb.test(timeout_time=30, timeout_unit="ms")
async def modbus_understudy_early(dut): await modbus_dies(dut, [0, 60, 96, 103, 130, 700, 1475, 1763, 2050, 2110])       # 96 and 103: just before the controller samples a 0


@cocotb.test(timeout_time=30, timeout_unit="ms")
async def modbus_understudy_middle(dut): await modbus_dies(dut, range(4000, 11000, 1009))


@cocotb.test(timeout_time=30, timeout_unit="ms")
async def modbus_understudy_late(dut): await modbus_dies(dut, range(11400, 18600, 1187))


@cocotb.test(timeout_time=20, timeout_unit="ms")
async def modbus_understudy_stands_by(dut):
    """A device that lives: the understudy never pulls the line low alone. One that was dead before the request: it answers alone.
    One that says something else: the understudy drops its own reply, or takes over, but is ready for the next request."""
    b = await bench(dut); await b.load("modbus"); ctl, dev = ModbusController(0, MB_BIT), ModbusDevice(0, MB_BIT, 0x11, MB_REGS)
    b.devices[:] = [ctl, dev]; await b.run(0, B, [0], MB_D, k=0x1100, od=1); await b.clocks(20 * MB_BIT); ask = [0x11, 3, 0, 0, 0, 2]
    drove = [0]

    class Watch:
        def step(self, n, pads, drive): drove[0] += int(dut.uio_oe.value) & 1 and not (int(dut.ext_oe.value) & 1 and not int(dut.ext_val.value) & 1)
    b.devices.append(Watch())
    for _ in range(2):
        got, want = await modbus_ask(b, ctl, 0, dict(MB_REGS), ask); assert got == want and len(got[0]) == 9
    assert drove == [0]; await b.clean(0)
    dev.regs[0] = 0x1034                                         # a 0 where the understudy has a 1
    got, want = await modbus_ask(b, ctl, 0, dict(MB_REGS), ask)
    assert got != want and got[0][3:5] == [0x10, 0x34] and drove == [0]
    assert (await b.read(STATUS, 1, 0))[0] & FAULT; await b.write(STATUS, [0], 0)
    dev.regs[0] = 0x1234
    got, want = await modbus_ask(b, ctl, 0, dict(MB_REGS), ask); assert got == want and drove == [0]; await b.clean(0)
    b.devices.remove(dev)
    got, want = await modbus_ask(b, ctl, 0, dict(MB_REGS), ask, wait=250); assert got == want and drove[0] > 0
    assert (await b.read(STATUS, 1, 0))[0] & FAULT and ctl.uart.errors == 0


# ---- self-clocked frames ------------------------------------------------------------------------------------

FIRST = 0x200                                                    # in the receive queue: a frame starts with this byte


async def drain(b, t, out):
    out += [w & 0x3FF for w in await b.read(RX, 6, t) if w >> 15]


def frames(words):
    out = []
    for w in words:
        if w & FIRST: out.append([])
        out[-1].append(w & 255)
    return out


def heard(words): return [f[:1] if f[0] == 0xD2 else f for f in frames(words)]   # without the note after an ACK


async def usb_agree(dut, bit, sizes, seed):
    """A sends random packets; a model at the far end, B and a monitor must all see exactly those."""
    b = await bench(dut); await b.load("usb_line"); rnd = random.Random(seed); dut.pull_down.value = 2
    far = UsbWire(0, 1, bit); b.devices.append(far)
    for t, role in ((0, A), (1, B), (2, MONITOR)): await b.run(t, role, [0, 1], (1, bit, 1))
    sent, got = [], {1: [], 2: []}
    for n in sizes:
        body = [rnd.choice((0, 255, 0x7E, rnd.randrange(256))) for _ in range(n)]
        p = [rnd.choice((0xC3, 0x4B, 0xD2, 0x69))] + body; sent.append(p)
        words = message(p)
        await b.write(TX, words, 0)
        while (await b.read(STATUS, 1, 0))[0] >> 12: await drain(b, 1, got[1]); await drain(b, 2, got[2])
        for _ in range(3): await drain(b, 1, got[1]); await drain(b, 2, got[2])
        await b.clocks(20 * bit)
    assert far.errors == [] and far.packets == sent, f"{far.errors} {far.packets} {sent}"
    assert frames(got[1]) == sent and frames(got[2]) == sent, (sent, got)
    for t in range(3): await b.clean(t)


@cocotb.test(timeout_time=8, timeout_unit="ms")
async def usb_line_low_speed(dut): await usb_agree(dut, 40, (0, 2, 5, 10, 3), 1)


@cocotb.test(timeout_time=8, timeout_unit="ms")
async def usb_line_full_speed(dut): await usb_agree(dut, 5, (0, 2, 3, 0, 3, 2), 2)


async def usb_listen(dut, bit, true_bit, skew, seed):
    """Packets from a far end that is off speed, with its two lines switching apart."""
    b = await bench(dut); await b.load("usb_line"); rnd = random.Random(seed); dut.pull_down.value = 2
    far = UsbWire(0, 1, true_bit, skew); b.devices.append(far)
    for t, role in ((1, B), (2, MONITOR)): await b.run(t, role, [0, 1], (1, bit, 1))
    await b.clocks(100)
    sent, got = [], {1: [], 2: []}
    for i in range(24):
        sent.append([0xC3] + [rnd.choice((0, 255, 0x7E, 0xFC, rnd.randrange(256))) for _ in range(rnd.randrange(8))])
        far.send(sent[-1]); await b.clocks(110 * bit)
        for t in (1, 2):
            for _ in range(2): await drain(b, t, got[t])
    assert far.packets == sent and frames(got[1]) == sent and frames(got[2]) == sent, (sent, got)
    for t in (1, 2): await b.clean(t)


@cocotb.test(timeout_time=8, timeout_unit="ms")
async def usb_listen_low_speed(dut):
    await usb_listen(dut, 40, 40 * 1.015, 6, 3)


@cocotb.test(timeout_time=8, timeout_unit="ms")
async def usb_listen_full_speed(dut):
    for i, off in enumerate((0.9975, 1.0025)): await usb_listen(dut, 5, 5 * off, 0, 4 + i)


@cocotb.test(timeout_time=8, timeout_unit="ms")
async def usb_jitter_and_stretched_ends(dut):
    """Full speed with every edge up to a clock early or late, and a last bit that hubs have stretched by up to one more."""
    rnd = random.Random(8)
    b = await bench(dut); await b.load("usb_line"); dut.pull_down.value = 2
    for t, role in ((1, B), (2, MONITOR)): await b.run(t, role, [0, 1], (1, 5, 1))
    for stretch in (0, 0.4, 0.8, 1):
        far = UsbWire(0, 1, 5 * rnd.choice((0.9975, 1.0025)), jitter=lambda: rnd.choice((-1, 0, 0, 1)), stretch=stretch)
        b.devices[:] = [far]
        for _ in range(12):
            await b.clocks(rnd.randrange(60, 80))
            p = [0xC3] + [rnd.choice((0, 255, 0x7E, 0xFC, 0x3F, rnd.randrange(256))) for _ in range(rnd.randrange(8))]
            far.send(p); await b.clocks(550)
            for t in (1, 2):
                got = []; await drain(b, t, got); await drain(b, t, got)
                assert frames(got) == [p], (stretch, t, p, got)
    for t in (1, 2): await b.clean(t)


@cocotb.test(timeout_time=8, timeout_unit="ms")
async def usb_noise_and_cut_packets(dut):
    """A spike, a packet that stops without an end, and a line stuck low: the next good packet still gets through."""
    b = await bench(dut); await b.load("usb_line"); dut.pull_down.value = 2; got = {1: [], 2: []}
    for t, role in ((1, B), (2, MONITOR)): await b.run(t, role, [0, 1], (1, 5, 1))
    await b.clocks(100); good = [0xC3, 1, 2, 3]

    class Wave:
        def __init__(self, at, levels): self.at, self.levels = at, levels
        def step(self, n, pads, drive):
            k = (n - self.at) // 5
            if 0 <= k < len(self.levels): drive(0, self.levels[k]); drive(1, 1 - self.levels[k])
    whole = [lv for lv in UsbWire(0, 1, 5).levels([0x4B, 9, 8, 7]) if lv is not None]
    for cut in ([0], [0, 1, 0], whole[:9], whole[:21], whole[:27], [0] * 40):
        b.devices[:] = [Wave(b.n + 10, cut)]; await b.clocks(5 * len(cut) + 60)
        for t in got: await drain(b, t, []); await drain(b, t, [])
        far = UsbWire(0, 1, 5); b.devices[:] = [far]; far.send(good); await b.clocks(400)
        for t in got:
            got[t] = []; await drain(b, t, got[t]); await drain(b, t, got[t])
            assert frames(got[t]) == [good], (cut, t, got[t])
            assert not (await b.read(STATUS, 1, t))[0] & (FAULT | OVF)


async def hdlc(dut, bit, off, seed):
    """A node outside, off speed, and A in turn. B and a monitor hear both."""
    b = await bench(dut); await b.load("hdlc"); rnd = random.Random(seed)
    make = lambda n: [rnd.choice((255, 0x7E, 0x1F, rnd.randrange(256))) for _ in range(n)]
    sent = [make(n) for n in (1, 6, 3)]
    for t, role in ((1, B), (2, MONITOR)): await b.run(t, role, [0], (1, bit, 1))
    node = HdlcNode(0, bit * off, sent, b.n + 700); b.devices.append(node)
    got = {1: [], 2: []}
    while b.n < node.start + len(node.wave) * bit * off:
        for t in got: await drain(b, t, got[t])
    for t in got: await drain(b, t, got[t]); await drain(b, t, got[t])
    want = [f + crc_lsb(f, 0x8408) for f in sent]
    assert frames(got[1]) == want and frames(got[2]) == want, (want, got)
    ear = HdlcNode(0, bit, listen=True); b.devices[:] = [ear]; got = {1: [], 2: []}; sent = [make(n) for n in (2, 7)]
    await b.run(0, A, [0], (1, bit, 1))
    for f in sent:
        w = message(f + crc_lsb(f, 0x8408))
        await b.write(TX, w, 0)
        while (await b.read(STATUS, 1, 0))[0] >> 12:
            for t in got: await drain(b, t, got[t])
        await b.clocks(60 * bit)
        for t in got: await drain(b, t, got[t]); await drain(b, t, got[t])
    want = [f + crc_lsb(f, 0x8408) for f in sent]
    assert ear.decode() == sent, (sent, ear.decode())
    assert frames(got[1]) == want and frames(got[2]) == want, (want, got)
    for t in range(3): await b.clean(t)


@cocotb.test(timeout_time=8, timeout_unit="ms")
async def hdlc_slow(dut): await hdlc(dut, 100, 1.02, 6)


@cocotb.test(timeout_time=8, timeout_unit="ms")
async def hdlc_fast(dut): await hdlc(dut, 24, 0.98, 7)


@cocotb.test(timeout_time=8, timeout_unit="ms")
async def hdlc_shared_flags(dut):
    """Frames back to back, with one flag between them, or two, or five."""
    b = await bench(dut); await b.load("hdlc"); rnd = random.Random(9)
    for bit, flags in ((40, 1), (6, 1), (24, 2), (12, 5)):
        for t, role in ((1, B), (2, MONITOR)): await b.run(t, role, [0], (1, bit, 1))
        sent = [[rnd.randrange(256) for _ in range(2)] for _ in range(3)]
        node = HdlcNode(0, bit, sent, b.n + 100, flags=flags); b.devices[:] = [node]; await b.clocks(100 + bit * (len(node.wave) + 5))
        for t in (1, 2):
            got = []; await drain(b, t, got); await drain(b, t, got)
            assert frames(got) == [f + crc_lsb(f, 0x8408) for f in sent], (bit, flags, t, got); await b.clean(t)


@cocotb.test(timeout_time=8, timeout_unit="ms")
async def hdlc_scraps(dut):
    """Between flags, less than a byte is nothing; a byte and a bit is a bad frame. The next frame arrives all the same."""
    b = await bench(dut); await b.load("hdlc"); bit = 12; good = [1, 2, 3]
    for t, role in ((1, B), (2, MONITOR)): await b.run(t, role, [0], (1, bit, 1))
    for scrap, bytes_ in (([0], []), ([0, 0], []), ([1, 0, 1, 0, 1, 0, 1], []), ([1, 0, 0, 0, 0, 0, 0, 0, 1], [1])):
        node = HdlcNode(0, bit, [good], b.n + 100, raw=[scrap]); b.devices[:] = [node]; await b.clocks(100 + bit * (len(node.wave) + 5))
        for t in (1, 2):
            got = []; await drain(b, t, got); await drain(b, t, got)
            assert frames(got) == ([bytes_] if bytes_ else []) + [good + crc_lsb(good, 0x8408)], (scrap, t, got)
            assert (await b.read(STATUS, 1, t))[0] & (FAULT | LATE | OVF) == (FAULT if bytes_ else 0), scrap; await b.write(STATUS, [0], t)


@cocotb.test(timeout_time=8, timeout_unit="ms")
async def hdlc_listener_misses_a_frame(dut):
    """A program that is busy while a frame follows a shared flag has missed it, and is told so."""
    b = await bench(dut); bit = 12
    for pause, late in ((8, False), (60, True)):
        await b.asm(f"frame.A d +d2 nrzi flag msg\n ldi c {pause}\n w: djnz w\n frame.A d +d2 nrzi flag msg\n halt")
        b.devices[:] = []; await b.run(1, B, [2, 0], (1, bit, 1)); await b.write(STATUS, [0], 1)
        node = HdlcNode(0, bit, [[1, 2], [3, 4], [5, 6]], b.n + 100, flags=1); b.devices[:] = [node]
        await b.clocks(100 + bit * (len(node.wave) + 5)); got = []; await drain(b, 1, got); await drain(b, 1, got)
        s = (await b.read(STATUS, 1, 1))[0]
        assert bool(s & LATE) == late and [f[0] for f in frames(got)] == ([1, 5] if late else [1, 3]), (pause, hex(s), got)


@cocotb.test(timeout_time=8, timeout_unit="ms")
async def frame_gives_up(dut):
    """A timeout on an idle line, with noise, and with both kinds of framing; never one while a frame is under way."""
    b = await bench(dut); dut.pull_down.value = 0

    class Spike:
        def __init__(self, at): self.at = at
        def step(self, n, pads, drive):
            if self.at <= n < self.at + 3: drive(1, 0)
    for kind in ("pair", "flag msg"):
        for spike in (None, 20, 130):
            await b.asm(f"frame.A d +d2 nrzi {kind} to\n bnf x\n fault\nx: halt")
            b.devices[:] = [Spike(b.n + 700 + spike)] if spike else []       # `run` takes about 700 clocks
            await b.run(1, B, [2, 1, 3, 4], (300, 20, 1)); await b.clocks(900); s = (await b.read(STATUS, 1, 1))[0]
            assert s & (RUN | FAULT) == FAULT, (kind, spike, hex(s)); await b.write(STATUS, [0], 1)


class Wave:
    """Drives lines through a list of (clocks, levels), then lets go. None: let go."""
    def __init__(self, pins, at, steps):
        self.pins, self.plan = pins, []
        for n, lv in steps: self.plan.append((at, at + n, lv)); at += n
        self.end = at

    def step(self, n, pads, drive):
        for a, z, lv in self.plan:
            if a <= n < z and lv is not None:
                for p, v in zip(self.pins, lv): drive(p, v)


def pair_bits(bits, bit, tail):
    """A pair's sync and these bits, NRZI but without stuffing, then the tail as it is."""
    lv, out = 1, []
    for x in [0] * 7 + [1] + bits: lv = lv if x else 1 - lv; out.append((bit, (lv, 1 - lv)))
    return out + tail


@cocotb.test(timeout_time=8, timeout_unit="ms")
async def frame_ends_only_as_it_should(dut):
    """After an ACK: a good end, and what is none. F, and the sampled bit, which only a bus reset may set."""
    b = await bench(dut); dut.pull_down.value = 2; bit = 20; ack = [0, 1, 0, 0, 1, 0, 1, 1]
    J, K, SE0, SE1 = (1, 0), (0, 1), (0, 0), (1, 1)
    await b.asm("frame.B d +d2 nrzi pair\n bnf x\n fault\nx: b1 y\n ldi sa 1\n push.A sa\n halt\ny: ldi sa 2\n push.A sa\n halt")
    for name, bits, tail, bad, reset in (
            ("good", ack, [(40, SE0), (20, J)], 0, 0), ("stretched", ack + [1], [(40, SE0), (20, J)], 0, 0),
            ("one more bit", ack + [0], [(40, SE0), (20, J)], 1, 0), ("two more", ack + [1, 1], [(40, SE0), (20, J)], 1, 0),
            ("both high", ack, [(20, SE0), (60, SE1)], 1, 0), ("no idle", ack, [(20, SE0), (400, K)], 1, 0),
            ("abort", ack, [(200, J)], 1, 0), ("held", ack, [(200, K)], 1, 0), ("reset", ack, [(400, SE0), (20, J)], 1, 1),
            ("no sync", [], [(20, lv) for lv in (J, K) * 8], 1, 0)):
        await b.run(2, MONITOR, [1, 0], (1, bit, 1)); await b.clocks(60)
        b.devices[:] = [Wave((0, 1), b.n + 20, pair_bits(bits, bit, tail) if bits else [(20, lv) for lv in (K, J) * 8])]; await b.clocks(1000)
        s = (await b.read(STATUS, 1, 2))[0]; got = []; await drain(b, 2, got)
        assert not s & RUN and bool(s & FAULT) == bool(bad) and got[-1] & 255 == 1 + reset, (name, hex(s), got)
        await b.write(STATUS, [0], 2)


@cocotb.test(timeout_time=8, timeout_unit="ms")
async def frame_with_both_lines_high(dut):
    """Both lines of a pair high for a bit, anywhere in the packet, makes it a bad one, also if the bits come out right."""
    b = await bench(dut); dut.pull_down.value = 2; bit = 5; ack = [0, 1, 0, 0, 1, 0, 1, 1]
    await b.asm("frame.B d +d2 nrzi pair\n bnf x\n fault\nx: halt")
    for wrong in (None, *range(8, 16)):
        await b.run(2, MONITOR, [1, 0], (1, bit, 1)); steps = pair_bits(ack, bit, [(2 * bit, (0, 0)), (bit, (1, 0))])
        if wrong is not None: steps[wrong] = (bit, (1, 1))
        b.devices[:] = [Wave((0, 1), b.n + 80, steps)]; await b.clocks(400); s = (await b.read(STATUS, 1, 2))[0]
        assert s & (RUN | FAULT) == (0 if wrong is None else FAULT), (wrong, hex(s)); await b.write(STATUS, [0], 2)


@cocotb.test(timeout_time=20, timeout_unit="ms")
async def frame_near_the_deadline(dut):
    """A packet that begins at any time from 2 bits after T, as USB has it, until after the deadline. Whoever first looks within 8 bits after T gets the same F
    and T as the others; whoever looks later is LATE."""
    b = await bench(dut); bit = 20; dut.pull_down.value = 2; limit = 9 * bit; good = set()
    wave = pair_bits([0, 1, 0, 0, 1, 0, 1, 1], bit, [(2 * bit, (0, 0)), (bit, (1, 0))])
    await b.asm("edge.A q 0\n mov c k\nw: djnz w\n frame.A d +d2 nrzi pair to\n bnf x\n fault\nx: mov sa t\n push.A sa\n halt")
    for at in range(2 * bit, limit + 60, 7):
        for t, role, k in ((1, B, 1), (2, B, 17), (3, MONITOR, 34), (0, MONITOR, 45)): await b.run(t, role, [1, 0, 2], (limit, bit, 1), k=k)
        await b.clocks(20); b.devices[:] = [Wave((2,), b.n + 50, [(600, (0,))]), Wave((0, 1), b.n + 50 + at, wave)]; await b.clocks(900); r = []
        for t in (1, 2, 3, 0):
            s = (await b.read(STATUS, 1, t))[0]; got = []; await drain(b, t, got)
            assert not s & RUN; r.append((s & LATE, s & FAULT, got[-1] & 255)); await b.write(STATUS, [0], t)
        assert r[0] == r[1] == r[2] and not r[0][0] and r[3][0], (at, r); good.add(not r[0][1])
    assert good == {True, False}                                 # some came in time, some too late


@cocotb.test(timeout_time=8, timeout_unit="ms")
async def frame_sender_on_a_dead_line(dut):
    """Something holds the line, or both lines of a pair, low while we send: the frame is bad, and the program goes on."""
    b = await bench(dut); bit = 12
    for kind, words in (("pair", [0xD2]), ("flag", [1, 2, 3])):
        for nrzi in ("", "nrzi "):
            for held in ((5,), (4, 5)):
                await b.asm(f"frame.A d +d2 {nrzi}{kind} msg\n bnf x\n fault\nx: halt")
                b.devices[:] = [Wave(held, 0, [(1 << 30, (0,) * len(held))])]
                await b.write(TX, message(words), 0); await b.run(0, A, [4, 5, 2, 3], (1, bit, 1), od=15); await b.clocks(1500)
                s = (await b.read(STATUS, 1, 0))[0]
                assert s & (RUN | FAULT) == FAULT, (kind, nrzi, held, hex(s)); await b.write(STATUS, [0], 0)


@cocotb.test(timeout_time=8, timeout_unit="ms")
async def frame_gives_up_among_flags(dut):
    """A timeout while flags fill the line, or something that is no flag; all parties get the same T, however late they come."""
    b = await bench(dut); bit = 12
    await b.asm("edge.A ck 0\n mov c k\nw: djnz w\n frame.A d +d2 nrzi flag msg to\n bnf x\n fault\nx: mov sa t\n push.A sa\n halt")
    for name, bits in (("flags", [0, 1, 1, 1, 1, 1, 1, 0] * 30), ("zeros", [0] * 240), ("idle", [1] * 240)):
        lv, wave = 1, []
        for x in bits: lv = lv if x else 1 - lv; wave.append((bit, (lv,)))
        for t, role, k in ((1, B, 1), (2, B, 9), (3, MONITOR, 40)): await b.run(t, role, [1, 0], (300, bit, 1), k=k)
        await b.clocks(100); b.devices[:] = [Low(1, 1, b.n + 50), Wave((0,), b.n, wave)]; await b.clocks(2500); ts = []
        for t in (1, 2, 3):
            s = (await b.read(STATUS, 1, t))[0]; got = []; await drain(b, t, got); ts += [w & 255 for w in got]
            assert s & (RUN | FAULT | LATE) == FAULT, (name, t, hex(s)); await b.write(STATUS, [0], t)
        assert len(ts) == 3 and len(set(ts)) == 1, (name, ts)


@cocotb.test(timeout_time=8, timeout_unit="ms")
async def hdlc_queued_messages(dut):
    """Two messages in the sender's queue go out close together: nobody takes the gap for a frame."""
    for bit in (6, 9, 12, 25, 40):
        b = await bench(dut); await b.load("hdlc")
        for t, role in ((1, B), (2, MONITOR), (0, A)): await b.run(t, role, [0], (1, bit, 1))
        sent = [[1, 2], [0xFF, 0x7E, 3], [9, 8]]; await b.write(TX, [w for m in sent for w in message(m + crc_lsb(m, 0x8408))], 0)
        await b.clocks(260 * bit)
        for t in (1, 2):
            got = []
            for _ in range(4): await drain(b, t, got)
            assert frames(got) == [m + crc_lsb(m, 0x8408) for m in sent], (bit, t, got); await b.clean(t)
        await b.clean(0)


@cocotb.test(timeout_time=8, timeout_unit="ms")
async def hdlc_missed_frame_is_forgotten_elsewhere(dut):
    """A frame was missed on one line. Then the program listens to another line, and is in time there: not LATE."""
    b = await bench(dut); bit = 12
    await b.asm("frame.A d +d2 nrzi flag msg\n ldi c 60\nw: djnz w\n edge.A q 0\n frame.A ck +d2 nrzi flag msg\n halt")
    await b.run(1, B, [1, 0, 2], (1, bit, 1)); await b.write(STATUS, [0], 1)
    first = HdlcNode(0, bit, [[1, 2], [3, 4]], b.n + 100, flags=1); end = b.n + 100 + bit * len(first.wave)
    b.devices[:] = [first, Wave((2,), end + 50, [(60, (0,))]), HdlcNode(1, bit, [[5, 6]], end + 200)]; await b.clocks(end + 200 + 100 * bit - b.n)
    s = (await b.read(STATUS, 1, 1))[0]; got = []; await drain(b, 1, got)
    assert not s & (RUN | LATE) and [f[0] for f in frames(got)] == [1, 5], (hex(s), got)


@cocotb.test(timeout_time=8, timeout_unit="ms")
async def usb_reset_instead_of_data(dut):
    """The bus is reset between a token and its data. The microcontroller still hears of it."""
    b = await bench(dut); await b.load("usb"); dut.pull_down.value = 2
    for bit in (40, 5):
        host = UsbWire(0, 1, bit); b.devices[:] = [host]; await b.run(1, B, [0, 1], (100 * bit, bit, 1), k=usb_key(5, 2))
        await b.clocks(100); assert not (await b.read(STATUS, 1, 1))[0] & FAULT
        host.send(usb_token(OUT, 5, 2)); await b.clocks(60 * bit); b.devices.append(Low(0, 1, b.n + 30 * bit)); await b.clocks(45 * bit)
        s = (await b.read(STATUS, 1, 1))[0]; assert s & (RUN | FAULT) == RUN | FAULT, hex(s); await b.write(STATUS, [0], 1)


@cocotb.test(timeout_time=8, timeout_unit="ms")
async def frame_waits_long_for_its_message(dut):
    """The sender may wait for the host past the point where the clock wraps, and past a bus reset, and then sends at once."""
    b = await bench(dut); await b.load("usb_line"); dut.pull_down.value = 2
    far = UsbWire(0, 1, 5); b.devices.append(far); await b.run(0, A, [0, 1], (1, 5, 1))
    for wait in (100, 33000, 40000):
        await b.clocks(200); b.devices.append(Low(0, 1, b.n + 60)); await b.clocks(wait)
        n = len(far.starts); at = b.n + 128 * 3; await b.write(TX, message([0x4B, 7]), 0); await b.clocks(300)
        assert far.packets[-1] == [0x4B, 7] and far.starts[-1] < at + 60, (wait, far.starts, at)
    await b.clean(0)


@cocotb.test(timeout_time=8, timeout_unit="ms")
async def frame_stopped_by_the_host(dut):
    """Stopped at any clock of a byte, a thread starts afresh: nothing of the old frame reaches the queue."""
    b = await bench(dut); await b.load("usb_line"); await b.asm("edge.A d 0\n halt", 512); dut.pull_down.value = 2
    far = UsbWire(0, 1, 5); b.devices.append(far)
    for off in range(44):
        await b.run(1, B, [0, 1], (1, 5, 1)); far.send([0x4B] + [0x55] * 20); await b.clocks(150 + off)
        await b.write(CFG, [0], 1, CTRL); await b.clocks(1200)
        for _ in range(3): await drain(b, 1, [])
        await b.run(1, B, [2, 3], (1, 5, 1), pc=512); await b.clocks(60)
        assert not (await b.read(STATUS, 1, 1))[0] >> 8 & 15, off


@cocotb.test(timeout_time=8, timeout_unit="ms")
async def frame_with_long_bits(dut):
    """A listener that is there in time is not LATE, however long a bit is."""
    b = await bench(dut); await b.asm("frame.A d +d2 nrzi pair\n halt"); dut.pull_down.value = 0
    for bit in (4100, 6250):
        await b.run(1, B, [2, 1, 3, 4], (1, bit, 1)); await b.write(STATUS, [0], 1); await b.clocks(2 * bit)
        b.devices[:] = [Low(1, 1, b.n + bit // 2)]; await b.clocks(100)
        assert not (await b.read(STATUS, 1, 1))[0] & LATE, bit; b.devices[:] = []
        await b.write(CFG, [0], 1, CTRL)


@cocotb.test(timeout_time=8, timeout_unit="ms")
async def hdlc_abort(dut):
    """A sender gives up in mid-frame, at many different bits: that frame is reported bad, the next one arrives."""
    b = await bench(dut); await b.load("hdlc"); bit = 24; good = [0x55, 0xAA, 0x0F]
    for t, role in ((1, B), (2, MONITOR)): await b.run(t, role, [0], (1, bit, 1))
    for cut in range(29, 48, 3):                                 # 12 idle bits, the flag, then at least a byte
        node = HdlcNode(0, bit, [[0x12, 0x34, 0x56]], b.n + 100); lv = node.wave[cut - 1]
        node.wave = node.wave[:cut] + [lv] * 25; b.devices[:] = [node]; await b.clocks(100 + bit * (cut + 25))
        for t in (1, 2):
            s = (await b.read(STATUS, 1, t))[0]; assert s & FAULT and not s & (LATE | OVF), (cut, t, hex(s))
            await b.write(STATUS, [0], t); await drain(b, t, []); await drain(b, t, [])
        nxt = HdlcNode(0, bit, [good], b.n); nxt.wave = [lv if w else 1 - lv for w in nxt.wave]      # NRZI: either level
        b.devices[:] = [nxt]; await b.clocks(bit * len(nxt.wave) + 100)
        for t in (1, 2):
            got = []; await drain(b, t, got)
            assert frames(got) == [good + crc_lsb(good, 0x8408)], (cut, t, got); await b.clean(t)


@cocotb.test(timeout_time=8, timeout_unit="ms")
async def frame_sender_runs_dry(dut):
    """The queue was full, so the frame began, but the rest never came: LATE, the pins let go, and the next frame is whole."""
    b = await bench(dut); await b.load("usb_line"); dut.pull_down.value = 2
    far = UsbWire(0, 1, 20); b.devices.append(far)
    await b.run(0, A, [0, 1], (1, 20, 1))
    await b.write(TX, [0xC3] + [1] * 14, 0); await b.clocks(3000)
    assert far.starts == []                                      # neither whole nor full: nothing goes out
    await b.write(TX, [1], 0); await b.clocks(20 * 9 * 20)
    assert (await b.read(STATUS, 1, 0))[0] & LATE and len(far.starts) == 1 and not far.active
    assert int(dut.uio_oe.value) & 3 == 0
    await b.write(STATUS, [0], 0); await b.write(TX, message([0x4B, 7, 8]), 0); await b.clocks(20 * 60)
    assert far.packets[-1] == [0x4B, 7, 8]; await b.clean(0)


@cocotb.test(timeout_time=8, timeout_unit="ms")
async def frame_joined_too_late(dut):
    """A listener started in the middle of a packet never takes it for a good one, and hears the next."""
    b = await bench(dut); await b.load("usb_line"); dut.pull_down.value = 2
    far = UsbWire(0, 1, 20); b.devices.append(far); good = [0x4B, 1, 2, 3]; body = [0xC3, 0x80, 0x01, 0x80, 0x55]
    for bits in range(9, 50, 4):
        await b.write(CFG, [0], 1, CTRL); await b.write(STATUS, [0], 1); await drain(b, 1, []); await drain(b, 1, [])
        far.send(body); await b.clocks(20 * bits); await b.run(1, B, [0, 1], (1, 20, 1))
        await b.clocks(20 * (75 - bits)); got = []; await drain(b, 1, got)
        assert body not in frames(got), (bits, got)
        far.send(good); await b.clocks(20 * 60); got = []; await drain(b, 1, got)
        assert frames(got) == [good], (bits, got)


# ---- USB: tokens, data and handshakes -----------------------------------------------------------------------

DATA0, DATA1, ACK, NAK, SETUP, IN, OUT = 0xC3, 0x4B, 0xD2, 0x5A, 0x2D, 0x69, 0xE1


def usb_data(pid, body): return [pid, *body, *crc_lsb(body, 0xA001)]


def usb_key(addr, ep=0):
    t = usb_token(IN, addr, ep); return t[1] | t[2] << 8


async def usb_enumerate(dut, bit):
    """An outside host resets Duet, reads its descriptor, gives it an address and reads again."""
    b = await bench(dut); await b.load("usb"); dut.pull_down.value = 2
    host = UsbWire(0, 1, bit); b.devices.append(host)
    for t, role in ((1, B), (2, MONITOR)): await b.run(t, role, [0, 1], (16 * bit, bit, 1), k=usb_key(0))
    desc = UsbDevice.DESCRIPTOR; seen = {1: [], 2: []}; mcu = {"addr": 0, "resets": 0, "again": 0}; quick = []

    async def device():                                           # the microcontroller behind the chip
        done, answers, fresh, out, gone = 0, [], None, None, 0

        async def say(body, pid_):                                # one packet at a time, kept until it is acknowledged
            nonlocal out, gone
            out, gone = message(usb_data(pid_, body)), 0; await b.write(TX, out, 1)
        while not mcu.get("off"):
            s = (await b.read(STATUS, 1, 1))[0]
            if s & FAULT:                                         # a bus reset
                await b.run(1, B, [0, 1], (16 * bit, bit, 1), k=usb_key(0)); await b.write(STATUS, [0], 1); await b.write(STATUS, [0], 2)
                mcu["addr"] = 0; mcu["resets"] += 1; answers, fresh, out = [], None, None
            await drain(b, 1, seen[1]); await drain(b, 2, seen[2])
            if out and not s >> 12:                               # it went out; no ACK within a packet's time: once more
                gone = gone or b.n
                if b.n > gone + 200 * bit and [ACK] not in frames(seen[1])[done:]: mcu["again"] += 1; gone = 0; await b.write(TX, out, 1)
            for at, p in enumerate(frames(seen[1])[done:], done):
                if p[-1] not in (ACK, SETUP): continue                          # not (yet) accepted
                done = at + 1
                if p[-1] == SETUP and p[0] == DATA0 and len(p) == 12:
                    s = p[1:9]
                    if s[1] == 6: d = desc[: s[6]]; answers = [d[i:i + 8] for i in range(0, len(d), 8)]
                    else: answers, fresh = [[]], s[2]
                    pid = DATA1; await say(answers.pop(0), pid)
                elif p == [ACK]:
                    out = None
                    if answers: pid ^= DATA0 ^ DATA1; await say(answers.pop(0), pid)
                    elif fresh is not None: await b.write(CFG, [usb_key(fresh)], 1, K); mcu["addr"], fresh = fresh, None

    async def reply():
        end, n = host.ends[-1], len(host.packets)
        while len(host.packets) == n:
            await b.clocks(2)
            if b.n > end + 18 * bit and not host.active and len(host.packets) == n: return None
        quick.append((host.starts[-1] - end) / bit); return host.packets[-1]

    async def put(*packets):
        for p in packets:
            n = len(host.packets); host.send(p)
            while len(host.packets) == n: await b.clocks(2)
            if p is not packets[-1]: await b.clocks(3 * bit)

    async def transfer(addr, setup, n, lose=0):
        await put(usb_token(SETUP, addr, 0), usb_data(DATA0, setup)); assert await reply() == [ACK]
        got, pid = [], DATA1
        while True:
            for _ in range(60):
                await b.clocks(100 + 4 * bit); await put(usb_token(IN, addr, 0)); r = await reply()
                if r != [NAK]: break
            assert r[0] == pid and r[-2:] == crc_lsb(r[1:-2], 0xA001), r
            if lose: lose -= 1; await b.clocks(3 * bit); await put([0xD0]); continue       # a garbled ACK: the same packet has to come again
            await b.clocks(3 * bit); await put([ACK]); got += r[1:-2]; pid ^= DATA0 ^ DATA1
            if len(r) < 11 or len(got) >= n: return got

    task = cocotb.start_soon(device())
    async def reset():
        n = mcu["resets"]; b.devices.append(Low(0, 1, b.n + 30 * bit)); await b.clocks(45 * bit)
        while mcu["resets"] == n: await b.clocks(100)
        await b.clocks(3000)
    await b.clocks(100); await reset()
    assert await transfer(0, [0x80, 6, 0, 1, 0, 0, 8, 0], 8) == desc[:8]
    assert await transfer(0, [0, 5, 23, 0, 0, 0, 0, 0], 0) == []
    while mcu["addr"] != 23: await b.clocks(100)
    await b.clocks(600)
    await put(usb_token(IN, 0, 0)); assert await reply() is None                 # not its address any more
    bad = usb_token(IN, 23, 0); bad[2] ^= 0x80
    await put(bad); assert await reply() is None                                 # a token with a bad CRC5
    s = usb_data(DATA0, [0x80, 6, 0, 1, 0, 0, 18, 0]); s[3] ^= 1
    await put(usb_token(SETUP, 23, 0), s); assert await reply() is None          # data with a bad CRC16
    await b.clocks(5000)                                         # the microcontroller has to read that too
    odd = usb_data(DATA0, []); odd[0] = 0                         # a data packet whose PID doesn't check
    await put(usb_token(OUT, 23, 0), odd); assert await reply() is None
    assert await transfer(23, [0x80, 6, 0, 1, 0, 0, 18, 0], 18, lose=2) == desc and mcu["again"] == 2
    await put(usb_token(SETUP, 23, 0), usb_data(DATA0, [0x80, 6, 0, 1, 0, 0, 18, 0])); assert await reply() == [ACK]
    await b.clocks(8000); await reset()                           # with an answer waiting that nobody will want
    assert await transfer(0, [0x80, 6, 0, 1, 0, 0, 8, 0], 8) == desc[:8] and mcu["resets"] == 2
    await b.clocks(4000); mcu["off"] = True; await task
    dut._log.info(f"answers after {min(quick):.2f} to {max(quick):.2f} bits")
    assert 2 <= min(quick) + 1 / bit and max(quick) <= 6.5        # 7.1.18.1; the model sees its own edges a clock late
    assert host.errors in ([], ["sync"]), host.errors
    return b, host, seen


class Low:
    """Pulls lines low until a given clock: a USB reset."""
    def __init__(self, a, b, until): self.pins, self.until = (a, b), until

    def step(self, n, pads, drive):
        if n < self.until: drive(self.pins[0], 0); drive(self.pins[1], 0)


@cocotb.test(timeout_time=20, timeout_unit="ms")
async def usb_device_low_speed(dut):
    b, host, seen = await usb_enumerate(dut, 40)
    for _ in range(4): await drain(b, 2, seen[2])
    assert heard(seen[2]) == host.packets                      # the monitor got every packet of both sides
    await b.clean(1); await b.clean(2)


@cocotb.test(timeout_time=8, timeout_unit="ms")
async def usb_device_full_speed(dut):
    b, host, seen = await usb_enumerate(dut, 5)
    await b.clean(1)                                              # the monitor may have lost words: they come too fast


@cocotb.test(timeout_time=8, timeout_unit="ms")
async def usb_data_without_room(dut):
    """Data that does not fit in the receive queue is not acknowledged. Sent again after the host has read, it is."""
    b = await bench(dut); await b.load("usb"); dut.pull_down.value = 2; bit = 5
    host = UsbWire(0, 1, bit); b.devices.append(host); await b.run(1, B, [0, 1], (16 * bit, bit, 1), k=usb_key(5, 2))
    first, second = usb_data(DATA0, list(range(8))), usb_data(DATA1, list(range(8, 16))); await b.clocks(100)
    for data, ok in ((first, True), (second, False), (second, True)):
        for p in (usb_token(OUT, 5, 2), data):
            n = len(host.packets); host.send(p)
            while len(host.packets) == n: await b.clocks(2)
            await b.clocks(3 * bit if p is not data else 40 * bit)
        assert (host.packets[-1] == [ACK]) == ok, (data, host.packets)
        if data is second:
            got = []
            for _ in range(3): await drain(b, 1, got)
            assert frames(got)[-1 if ok else 0] == (second if ok else first) + [OUT], got
            assert bool((await b.read(STATUS, 1, 1))[0] & OVF) != ok; await b.write(STATUS, [0], 1)


@cocotb.test(timeout_time=8, timeout_unit="ms")
async def usb_ack_means_accepted(dut):
    """Whatever is left in the receive queue: Duet acknowledges a packet if, and only if, its host also gets the note that it did."""
    b = await bench(dut); await b.load("usb"); dut.pull_down.value = 2; bit = 5; seen = []
    host = UsbWire(0, 1, bit); b.devices.append(host); data = usb_data(DATA0, list(range(8)))

    async def out():
        for p in (usb_token(OUT, 5, 2), data):
            n = len(host.packets); host.send(p)
            while len(host.packets) == n: await b.clocks(2)
            await b.clocks(3 * bit if p is not data else 40 * bit)
        return host.packets[-1] == [ACK]
    for left in range(1, 9):
        await b.run(1, B, [0, 1], (16 * bit, bit, 1), k=usb_key(5, 2)); await b.clocks(60)
        assert await out(); assert len(await b.read(RX, 12 - left, 1)) == 12 - left      # the first packet and its note: 12 words
        acked = await out(); got = []
        for _ in range(3): await drain(b, 1, got)
        noted = len(got) == left + 12 and got[-1] == OUT; seen.append(acked)
        s = (await b.read(STATUS, 1, 1))[0]; await b.write(STATUS, [0], 1)
        assert acked == noted == (not s & OVF), (left, acked, hex(s), got)
    assert seen == [True] * 4 + [False] * 4, seen


async def usb_host(dut, bit, naks):
    """Duet is the host of an outside device, and a monitor listens."""
    b = await bench(dut); await b.load("usb"); dut.pull_down.value = 2
    dev = UsbDevice(0, 1, bit, naks); b.devices.append(dev); got = {0: [], 2: []}
    for t, role in ((0, A), (2, MONITOR)): await b.run(t, role, [0, 1], (18 * bit, bit, 1))

    async def go(*packets):
        have = len(frames(got[0]))
        words = [message(p) for p in packets]
        for w in words[:-1]: w[-1] |= 0x200                      # the next message is to follow at once
        for w in words: await b.write(TX, w, 0)
        for _ in range(4 if bit == 5 else 7): await b.clocks(20 * bit); await drain(b, 0, got[0]); await drain(b, 2, got[2])
        return heard(got[0])[have:]

    async def transfer(addr, setup, n):
        assert await go(usb_token(SETUP, addr, 0), usb_data(DATA0, setup)) == [[ACK]]
        out, pid, nak = [], DATA1, 0
        while True:
            r = await go(usb_token(IN, addr, 0))
            if r == [[NAK]]: nak += 1; continue
            assert len(r) == 1 and r[0][0] == pid, r
            out += r[0][1:-2]; pid ^= DATA0 ^ DATA1
            if len(r[0]) < 11 or len(out) >= n: return out, nak
    d = UsbDevice.DESCRIPTOR
    assert await transfer(0, [0x80, 6, 0, 1, 0, 0, 8, 0], 8) == (d[:8], naks)
    assert await transfer(0, [0, 5, 9, 0, 0, 0, 0, 0], 0) == ([], naks)
    assert await go(usb_token(IN, 0, 0)) == []                   # nobody is at address 0 now: a timeout
    assert await transfer(9, [0x80, 6, 0, 1, 0, 0, 18, 0], 18) == (d, 3 * naks)
    assert dev.errors == [] and dev.acked == 5 and dev.addr == 9
    assert heard(got[2]) == dev.packets
    await b.clean(0); await b.clean(2)


@cocotb.test(timeout_time=20, timeout_unit="ms")
async def usb_host_low_speed(dut): await usb_host(dut, 40, 2)


@cocotb.test(timeout_time=8, timeout_unit="ms")
async def usb_host_full_speed(dut): await usb_host(dut, 5, 1)
