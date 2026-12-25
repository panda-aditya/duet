# SPDX-License-Identifier: Apache-2.0
"""How far do the I2C understudies go? A device fails at every STEP-th clock of a message, in many circumstances, and each
outcome is written down, not judged. test/understudy_sweep.sh runs this in parallel and prints the table.
Environment: SCENE, one of TARGET or CONTROLLER below; STEP; PART=i/n for every n-th of the moments."""
import os, random

from cocotb.triggers import Lock

from test import *                                               # noqa: F403  (its tests are filtered out: see understudy_sweep.sh)
from test import I2C_D, I2C_READ, I2C_WRITE, LastEdge, MB_BIT, MB_D

STEP = int(os.environ.get("STEP", "7"))
PART, PARTS = map(int, os.environ.get("PART", "0/1").split("/"))
SCENE = os.environ.get("SCENE", "write")

WRITES = [(0x84, [0x10, 1, 2, 3, 4, 5]), (0x84, [0x20, 9]), (0x66, [7]), (0x84, [0x40, 8])]
READS = [(0x84, [0x20]), (0x85, 3), (0x84, [0x30, 7]), (0x66, [7]), (0x84, [0x40, 8])]

# messages, what the target does, what the controller does, and clocks until the target is back
TARGET = {
    "write":        (WRITES, {}, {}, None),
    "read":         (READS, {}, {}, None),
    "write_slow":   (WRITES, {}, dict(quarter=150, d=(130, 260, 35)), None),        # 100 kHz
    "write_fast":   (WRITES, {}, dict(quarter=38), None),         # 390 kHz
    "read_stretch": (READS, dict(stretch=300), {}, None),
    "ack_stretch":  (WRITES, dict(ack_stretch=200), {}, None),
    "ack_late":     (WRITES, dict(ack_stretch=200, late=True), {}, None),
    "silent_host":  (READS, dict(silent=True), {}, None),         # its host never says what to send
    "refuses":      (WRITES, dict(room=3), {}, None),
    "back_soon":    (WRITES, {}, {}, 700),
    "back_later":   (WRITES, {}, {}, 4000),
    "back_read":    (READS, {}, {}, 1500),
}
REGREAD = [(0x84, [0x20]), (0x85, 3)]
# messages, what the target does, what the controller does: here the controller dies
CONTROLLER = {
    "c_read":         ([I2C_READ], {}, {}),
    "c_write":        ([I2C_WRITE], {}, {}),
    "c_regread":      (REGREAD, {}, {}),
    "c_other":        ([(0x47, 3)], dict(addr=0x23), {}),
    "c_nobody":       ([(0x47, 3)], {}, {}),
    "c_read_stretch": ([I2C_READ], dict(stretch=300), {}),
    "c_read_long":    ([I2C_READ], dict(stretch=5000), {}),
    "c_ack_stretch":  ([I2C_WRITE], dict(ack_stretch=300), {}),
    "c_slow":         ([I2C_READ], {}, dict(quarter=150)),
}
# the controller lives, but does something odd at bit `STEP * i`: the understudy has to stay out of it
ALIVE = {
    "a_rest_low":     lambda k: dict(pause=(k, 0, 5000)),
    "a_rest_high":    lambda k: dict(pause=(k, 1, 1800)),
    "a_rest_too_long": lambda k: dict(pause=(k, 1, 2500)),
    "a_stop":         lambda k: dict(stop_at=k),
    "a_stop_alone":   lambda k: dict(stop_at=k),                  # the same with nobody standing by, to compare
}


# a Modbus device dies during its reply, 90 bits, or in the pause before it. Its bits are this long, for 1
MODBUS = {"m_reply": 1, "m_slow": 1.01, "m_fast": 0.99}


def moments(first, last): return list(range(first, last, STEP))[PART::PARTS]


class Bus:
    """One thread with a bus of its own on two pins, so that four moments are tried in one simulation. They share the host port."""
    def __init__(self, b, t, lock):
        self.b, self.t, self.lock, self.scl, self.sda, self.devices, self.clocks = b, t, lock, 2 * t, 2 * t + 1, [], b.clocks
        b.devices.append(self)

    n = property(lambda self: self.b.n)

    def step(self, n, pads, drive):
        for dev in self.devices: dev.step(n, pads, drive)

    async def run(self, role, d, pins=None, k=0x84, od=3):
        async with self.lock: await self.b.run(self.t, role, pins or [self.scl, self.sda], d, k=k, od=od)

    async def host(self, what, space, arg):
        async with self.lock: return await getattr(self.b, what)(space, arg, self.t)

    def pads(self): return int(self.b.dut.pads.value) >> self.scl & 3
    def drives(self): return int(self.b.dut.uio_oe.value) >> self.scl & 3


def say(dut, *what): dut._log.info("RES " + " ".join(map(str, what)))


class Moment:
    """What the bus was doing in the clock before `at`: the bit within the byte, 8 for the acknowledge, and the level of the clock."""
    def __init__(self, scl, sda, at): self.scl, self.sda, self.at, self.c, self.d, self.bit, self.what = scl, sda, at, 1, 1, -1, "idle"

    def step(self, n, pads, drive):
        c, d = pads >> self.scl & 1, pads >> self.sda & 1
        if n >= self.at: return
        if c and self.c and d != self.d: self.bit = -1 if not d else -2
        elif self.c and not c: self.bit = 0 if self.bit == -1 else (self.bit + 1) % 9 if self.bit >= 0 else self.bit
        self.c, self.d = c, d
        self.what = {-1: "start", -2: "idle"}.get(self.bit, f"{'ack' if self.bit == 8 else 'bit'}-{'high' if c else 'low'}")


async def target_case(b, at, msgs, tkw, ckw, back):
    """The host of the understudy keeps a copy of the registers from the bytes it is told, and gives the reply to the read
    beforehand. In a scene with `silent`, it never gives any."""
    tkw, ckw = dict(tkw), dict(ckw); silent, d = tkw.pop("silent", False), ckw.pop("d", I2C_D)
    await b.run(B, d)
    start = b.n + 1500; q = ckw.pop("quarter", 45)
    real = I2cTarget(b.scl, b.sda, 0x42, **tkw); mortal = Mortal(real, start + at, None if back is None else start + at + back)
    c = I2cController(b.scl, b.sda, q, msgs, start); mo = Moment(b.scl, b.sda, start + at)
    b.devices[:] = [mortal, c, mo]
    mem, got, limit = list(real.mem), [], b.n + 60000 + 200 * q
    want = [x for a, n in msgs if a & 1 for x in mem[0x20:0x20 + n]]
    if want and not silent: await b.host("write", TX, message(want))
    told = [x for a, m in msgs if a >> 1 == 0x42 for x in [a, *(m if not a & 1 else [])]]
    while not c.done and b.n < limit:
        got += [w & 255 for w in await b.host("read", RX, 4) if w >> 15]
    died = b.n >= start + at
    await b.clocks(300); got += [w & 255 for w in await b.host("read", RX, 4) if w >> 15]
    s = (await b.host("read", STATUS, 1))[0]; await b.host("write", STATUS, [0])
    if not c.done: return mo.what, "stuck", mortal.pulling, s & (LATE | OVF)
    acks = [int(a >> 1 == 0x42) for a, m in msgs for _ in range(1 if a & 1 or a >> 1 != 0x42 else 1 + len(m))]
    out = []
    if c.acks[-2:] != [1] * 2 or got[-1:] != told[-1:]: out.append("later-message-lost")
    elif c.acks != acks: out.append("nack")
    if c.got != want: out.append("wrong-data")
    if got != told: out.append("host-not-told")
    heard = [x for a, m in msgs[:-1] if a == 0x84 for x in m[1:]]; kept = [x for x in real.log if isinstance(x, int)]
    if back is None and at < start and kept != ([*heard, 8])[:len(kept)]: out.append("target-heard-wrong")
    if not died and s & FAULT: out.append("false-alarm")
    if back is None and kept != [*heard, 8] and not s & FAULT: out.append("no-alarm")
    return mo.what, "+".join(out) or "seamless", mortal.pulling, s & (LATE | OVF)


async def controller_case(b, at, msgs, tkw, ckw, rnd):
    tkw, q = dict(tkw), dict(ckw).pop("quarter", 45)
    real = I2cTarget(b.scl, b.sda, tkw.pop("addr", 0x42), **tkw); real.mem = [rnd.choice((0, 0xA5, 0xFF, 0x10)) for _ in range(256)]
    await b.run(A, (40, 80, 2000))
    start = b.n + 200; c = Mortal(I2cController(b.scl, b.sda, q, msgs, start), start + at); mo = Moment(b.scl, b.sda, start + at); edge = LastEdge(b.scl, start + at)
    b.devices[:] = [real, c, mo, edge]; mem = list(real.mem)
    await b.clocks(start - b.n + at + 2000 + 2600 + (tkw.get("stretch", 0) > 1000) * 5000)
    if b.pads() != 3: return mo.what, "stuck", c.pulling, 0
    s = (await b.host("read", STATUS, 1))[0]; await b.host("write", STATUS, [0])
    sent = next((m[1:] for a, m in msgs if not a & 1), []); kept = [x for x in real.log if isinstance(x, int)]
    before = len(real.log); o = I2cController(b.scl, b.sda, 45, [(real.addr << 1, [0x10, 0xAB])], b.n + 100); b.devices[:] = [real, o]
    limit = b.n + 40000
    while not o.done and b.n < limit: await b.clocks(100)
    await b.clocks(200)
    ok = o.acks == [1, 1, 1] and real.log[before:] == ["S", 0xAB, "P"]
    soon = start + at - edge.at < (16 if edge.level else 40)
    return mo.what, ("next-message-lost" if not ok else "false-write" if kept != sent[:len(kept)] else "freed"), c.pulling, (s & LATE and ("late-soon" if soon else "LATE"))


async def alive_case(b, k, how, rnd, role=A):
    real = I2cTarget(b.scl, b.sda, 0x42); real.mem = [rnd.choice((0, 0xA5, 0xFF, 0x10)) for _ in range(256)]
    await b.run(role, (40, 80, 2000))
    start = b.n + 200; c = I2cController(b.scl, b.sda, 45, [*REGREAD, (0x84, [0x10, 0xAB])], start, **how(k)); drove = [0]

    class Watch:
        def step(self, n, pads, drive): drove[0] += b.drives() != 0
    b.devices[:] = [real, c, Watch()]
    limit = b.n + 60000
    while not c.done and b.n < limit: await b.clocks(100)
    await b.clocks(5000)
    s = (await b.host("read", STATUS, 1))[0]; await b.host("write", STATUS, [0])
    ok = c.done and c.acks[-3:] == [1, 1, 1] and real.log[-2:] == [0xAB, "P"]
    return f"{k:02d}", ("stayed-out" if not drove[0] else "stepped-in") + ("" if ok else ",message-lost"), False, s & (LATE | OVF)


async def modbus_case(b, at, off, rnd):
    regs = {i: rnd.choice((0, 0xFFFF, 0x1234, rnd.getrandbits(16))) for i in range(2)}
    await b.run(B, MB_D, [b.scl], 0x1100, 1); await b.host("write", STATUS, [0])
    ctl, dev = ModbusController(b.scl, MB_BIT), ModbusDevice(b.scl, MB_BIT * off, 0x11, regs); b.devices[:] = [ctl, dev]
    await b.clocks(20 * MB_BIT)
    ctl.ask([0x11, 3, 0, 0, 0, 2]); reply = ModbusDevice.answer(0x11, dict(regs), [0x11, 3, 0, 0, 0, 2, *modbus_crc([0x11, 3, 0, 0, 0, 2])])
    await b.host("write", TX, message(reply))                    # the host has known what is asked for
    while not (dev.uart.frame or dev.uart.queue) and at >= 0: await b.clocks(5)
    limit = b.n + max(at, 0)
    if at < 0:                                                    # in the pause before the reply
        while not ctl.uart.rx and ctl.mute: await b.clocks(50)
        while ctl.mute: await b.clocks(50)
        limit = b.n + 35 * MB_BIT + at
    while b.n < limit: await b.clocks(1)
    b.devices.remove(dev); limit = b.n + 400 * MB_BIT
    while not ctl.replies and b.n < limit: await b.clocks(MB_BIT)
    await b.clocks(40 * MB_BIT)
    s = (await b.host("read", STATUS, 1))[0]
    out = "seamless" if ctl.replies == [reply] and not ctl.uart.errors else "no-reply" if not ctl.replies else "wrong-data"
    where = "pause" if at < 0 else f"bit{int(at / MB_BIT / off) % 10}"
    return where, out, False, s & LATE                           # nobody empties its receive queue here


@cocotb.test()
async def sweep(dut):
    b = await bench(dut); lock = Lock()
    if SCENE in TARGET:
        msgs, tkw, ckw, back = TARGET[SCENE]
        def case(bus, at, rnd): return target_case(bus, at, msgs, tkw, ckw, back)
    elif SCENE in CONTROLLER:
        msgs, tkw, ckw = CONTROLLER[SCENE]
        def case(bus, at, rnd): return controller_case(bus, at, msgs, tkw, ckw, rnd)
    elif SCENE in MODBUS:
        def case(bus, at, rnd): return modbus_case(bus, at, MODBUS[SCENE], rnd)
    else:
        def case(bus, at, rnd): return alive_case(bus, at, ALIVE[SCENE], rnd, MONITOR if SCENE == "a_stop_alone" else A)
    if SCENE in MODBUS: every = moments(-30 * MB_BIT, 90 * MB_BIT)
    elif SCENE in ALIVE: every = list(range(9 * 6 + 27))[PART::PARTS]
    else:                                                         # until the last message has ended, stretched clocks included
        holds = max(0, tkw.get("stretch", 0), tkw.get("ack_stretch", 0)); units = sum(1 + (m if a & 1 else len(m)) for a, m in msgs)
        every = moments(100, (4 * ckw.get("quarter", 45) * 9 + holds) * units + 600)
    await b.load("modbus" if SCENE in MODBUS else "i2c_understudy_b" if SCENE in TARGET else "i2c_understudy_a")

    async def work(t):
        bus = Bus(b, t, lock)
        for at in every[t::4]: say(dut, SCENE, at, *await case(bus, at, random.Random(at)))
    for task in [cocotb.start_soon(work(t)) for t in range(4)]: await task
    assert b.contention == 0
