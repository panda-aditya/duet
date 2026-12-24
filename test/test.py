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

    async def clocks(self, n): await Timer(round(n * PERIOD, 3), unit="ns")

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

    async def run(self, t, role, pins, d=(0, 0, 0), k=0, od=0, pc=0):
        await self.write(CFG, [0], t, CTRL)       # stop it first, or it runs on from the new pc at once
        await self.write(CFG, [pc, pinmap(*pins), *d, k], t, PC)
        await self.write(CFG, [ctrl(role, od)], t, CTRL)

    async def send(self, t, words):
        for w in words:
            while (await self.read(STATUS, 1, t))[0] >> 12 & 7 >= 4: await self.clocks(100)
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
                room, have = min(4 - (s >> 12 & 7), burst), s >> 8 & 15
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


# ---- protocols the instruction set was not designed around ------------------------------------

US = 12                                                          # clocks per "microsecond": 5x real speed
OW_D = (6 * US, 48 * US, 430 * US)
ROM = [0x28, 0xFF, 0x64, 0x1D, 0x92, 0x16, 0x05, 0xA1]


@cocotb.test(timeout_time=8, timeout_unit="ms")
async def words_of_any_length(dut):
    """1 to 8 bit words at 7.5 MHz through a shift register of that length: each comes back a word later."""
    for n in (1, 3, 5, 8):
        b = await bench(dut); await b.load("bits")
        dev = ShiftRegister(0, 1, 2, 3, n); b.devices.append(dev)
        words = [random.Random(n).randrange(1 << n) for _ in range(6)]
        for t, role in ((2, MONITOR), (0, A)): await b.run(t, role, [0, 1, 2, 3], (4, 24, 0), k=n)
        got = await b.talk({0: [w << 8 - n for w in words]}, {0: 6, 2: 12}, burst=1)
        assert dev.latched == words, (n, dev.latched)
        assert got[0] == [(1, w) for w in [0] + words[:-1]], (n, got[0])
        assert got[2] == [x for w, r in zip(words, [0] + words) for x in ((0, w), (1, r))], (n, got[2])
        await b.clean(0, 2)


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
    await b.clocks(1000); assert (await b.read(STATUS, 1, 0))[0] & FAULT


@cocotb.test(timeout_time=30, timeout_unit="ms")
async def can_receiver(dut):
    """From a reference node, 0.1% slow. A frame with a wrong CRC is reported and not acknowledged."""
    b = await bench(dut); await b.load("can")
    frames = [(0x000, bytes(3)), (0x456, b"\xde\xad\xbe\xef\x00\xff\x0f\xf8"), (0x7F0, 8)]
    node = CanNode(None, 240.24); b.devices.append(CanTransceiver(0, 1, node))
    await b.run(0, B, [1, 0, 1], CAN_250K); await b.clocks(12 * 240); node.queue += frames
    heard = [x for i, d in frames[:2] for x in can_heard(i, d)] + can_heard(0x7F0, remote=8)
    got = await b.talk({}, {0: len(heard)}, limit=4000); assert got[0] == heard, got
    await b.clocks(1000); assert node.log == ["sent"] * 3; await b.clean(0)
    node.spoil = True; node.queue.append((0x111, b"\x42"))
    got = await b.talk({}, {0: 5}, limit=2000); assert got[0] == can_heard(0x111, b"\x42", good=0), got
    await b.clocks(1000); assert node.log[3:] == ["no ack"]
    assert (await b.read(STATUS, 1, 0))[0] & (FAULT | LATE | OVF) == FAULT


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
    await b.clocks(1000); assert node.log == ["sent", "lost", (0x2FF, b"\x66", True), "sent"], node.log
    assert (await b.read(STATUS, 1, 0))[0] & (FAULT | LATE | OVF) == FAULT
    await b.write(STATUS, [0], 0)
    got = await b.talk({0: can_message(0x301, b"\x01")}, {1: 5, 2: 5}, limit=2000)
    assert got[1] == got[2] == can_heard(0x301, b"\x01"), got
    await b.clocks(1000); await b.clean(0, 1, 2)


@cocotb.test(timeout_time=8, timeout_unit="ms")
async def onewire_controller(dut):
    """READ ROM from a reference device, watched by a monitor; then again with nobody there."""
    b = await bench(dut); await b.load("onewire")
    dev = OneWireDevice(0, US, ROM); b.devices.append(dev)
    await b.run(2, MONITOR, [0], OW_D, od=1); await b.run(0, A, [0], OW_D, od=1)
    got = await b.talk({0: message([0x33] + [0xFF] * 8)}, {2: 9})
    assert got[2] == [(0, x) for x in [0x33] + ROM], got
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
    got = await b.talk({}, {2: 3, 0: 3})
    assert got[2] == got[0] == [(0, 0xBE), (0, 0x5A), (0, 0xC1)], got
    await b.clocks(1000 * US)
    assert dev.done and dev.present and dev.got == [0x5A, 0xC1]
    await b.clean(0, 2)


@cocotb.test(timeout_time=8, timeout_unit="ms")
async def ps2_device(dut):
    b = await bench(dut); await b.load("ps2")
    dev, data = Ps2Host(0, 1), [0x1C, 0xF0, 0x00, 0xFF, 0x5A]; b.devices.append(dev)
    for t, role in ((1, B), (2, MONITOR), (0, A)): await b.run(t, role, [0, 1], (60, 120, 0), od=3)
    got = await b.talk({0: data}, {1: 5, 2: 5})
    assert got[1] == got[2] == [(0, x) for x in data], got
    assert dev.got == data and not dev.errors
    await b.clean(0, 1, 2)


@cocotb.test(timeout_time=8, timeout_unit="ms")
async def ps2_host(dut):
    """From a reference device; then a byte with the wrong parity raises the fault flag."""
    b = await bench(dut); await b.load("ps2")
    await b.run(0, B, [0, 1], (60, 120, 0), od=3)
    b.devices.append(Ps2Device(0, 1, 60, [0xE0, 0x75, 0x07], b.n + 100))
    assert (await b.talk({}, {0: 3}))[0] == [(0, 0xE0), (0, 0x75), (0, 0x07)]
    await b.clocks(300); await b.clean(0)
    b.devices[:] = [Ps2Device(0, 1, 60, [0x75], b.n + 10, spoil=[0])]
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
    await b.clean(0)
