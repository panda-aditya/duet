"""Reference devices, written from the protocol definitions and sharing no code with
Duet's firmware. Each one is advanced once per clock with the pad levels.
SPDX-License-Identifier: Apache-2.0"""


class Uart:
    """8N1 receiver (samples mid-bit) and transmitter with an arbitrary bit time."""
    def __init__(self, pin, bit, send=()):
        self.pin, self.bit = pin, bit
        self.queue, self.tx0, self.frame = list(send), None, None
        self.rx, self.rx0, self.got, self.errors = [], None, 0, 0
        self.prev, self.idx = 1, 0

    def step(self, n, pads, drive):
        v = pads >> self.pin & 1
        if self.rx0 is None:
            if self.prev and not v:
                self.rx0, self.idx, self.got = n, 0, 0
        elif n >= self.rx0 + (self.idx + 0.5) * self.bit:
            if self.idx == 0 and v: self.errors += 1
            elif 1 <= self.idx <= 8: self.got |= v << (self.idx - 1)
            elif self.idx == 9:
                self.errors += not v
                self.rx.append(self.got); self.rx0 = None
            self.idx += 1
        self.prev = v
        if self.frame is None and self.queue:
            byte = self.queue.pop(0)
            self.frame, self.tx0 = [0] + [byte >> i & 1 for i in range(8)] + [1], n
        if self.frame is not None:
            i = int((n - self.tx0) / self.bit)
            if i >= 10: self.frame = None
            else: drive(self.pin, self.frame[i])


class SpiTarget:
    """Mode 0: samples MOSI on SCK rise, changes MISO on SCK fall."""
    def __init__(self, sck, mosi, miso, cs, reply):
        self.p, self.reply = (sck, mosi, miso, cs), list(reply)
        self.sck, self.cs, self.frames = 0, 1, []

    def step(self, n, pads, drive):
        sck, mosi, miso, cs = (pads >> i & 1 for i in self.p)
        if self.cs and not cs: self.bits, self.k = [], 0
        if not cs:
            if sck and not self.sck: self.bits.append(mosi)
            if self.sck and not sck: self.k += 1
            byte = self.reply[self.k // 8] if self.k // 8 < len(self.reply) else 0
            drive(self.p[2], byte >> (7 - self.k % 8) & 1)
        if cs and not self.cs: self.frames.append(pack(self.bits))
        self.sck, self.cs = sck, cs


class SpiController:
    def __init__(self, sck, mosi, miso, cs, half, data, start):
        self.p, self.half, self.start = (sck, mosi, miso, cs), half, start
        self.bits = [b >> (7 - i) & 1 for b in data for i in range(8)]
        self.sampled, self.done, self.last = [], False, -1

    def step(self, n, pads, drive):
        sck, mosi, miso, cs = self.p
        h = (n - self.start) // self.half            # half periods since select
        nb = len(self.bits)
        active = 0 <= h < 2 * nb + 2
        drive(cs, 0 if active else 1)
        i = (h - 1) // 2
        drive(sck, 1 if active and h >= 1 and h % 2 == 1 and i < nb else 0)
        k = min(max(h, 0) // 2, nb - 1)
        drive(mosi, self.bits[k])
        if active and h % 2 == 1 and h != self.last and i < nb:
            self.sampled.append(pads >> miso & 1)     # level as SCK rises
        self.last = h
        self.done = h >= 2 * nb + 4


class I2cTarget:
    """Register-file target: first written byte is the pointer. Event driven."""
    def __init__(self, scl, sda, addr, stretch=0):
        self.scl, self.sda, self.addr, self.stretch = scl, sda, addr, stretch
        self.mem, self.ptr, self.log = [i * 7 & 255 for i in range(256)], 0, []
        self.c = self.d = 1
        self.state, self.pull, self.hold = "idle", False, 0

    def step(self, n, pads, drive):
        c, d = pads >> self.scl & 1, pads >> self.sda & 1
        if c and self.c and self.d and not d:
            self.log.append("S"); self.state, self.n, self.sh, self.pull = "addr", 0, 0, False
        elif c and self.c and not self.d and d:
            self.log.append("P"); self.state, self.pull = "idle", False
        elif c and not self.c and self.state != "idle":
            if self.n < 8: self.sh = self.sh << 1 | d
            elif self.state == "send" and d: self.state = "nacked"
            self.n += 1
        elif self.c and not c and self.state not in ("idle", "nacked"):
            if self.n == 8: self.byte_end()
            elif self.n == 9:
                self.n, self.sh, self.pull = 0, 0, False
                if self.state == "addr": self.state = "send" if self.rw else "ptr"
                elif self.state == "ptr": self.state = "recv"
                if self.state == "send":
                    self.out = self.mem[self.ptr]; self.ptr = self.ptr + 1 & 255
                    self.hold = self.stretch
            if self.state == "send" and self.n < 8: self.pull = not self.out >> (7 - self.n) & 1
        elif self.c and not c: self.pull = False
        self.c, self.d = c, d
        if self.pull: drive(self.sda, 0)
        if self.hold: self.hold -= 1; drive(self.scl, 0)

    def byte_end(self):
        self.pull = False
        if self.state == "addr":
            self.rw = self.sh & 1
            if self.sh >> 1 != self.addr: self.state = "idle"; return
            self.pull = True
        elif self.state == "ptr": self.ptr = self.sh; self.pull = True
        elif self.state == "recv":
            self.mem[self.ptr] = self.sh; self.log.append(self.sh)
            self.ptr = self.ptr + 1 & 255; self.pull = True


class I2cTiming:
    """Bus timing checker: SDA must be stable while SCL is high except for START/STOP."""
    def __init__(self, scl, sda):
        self.scl, self.sda, self.c, self.d = scl, sda, 1, 1
        self.rise = self.fall = self.chg = -10**9
        self.low, self.high, self.setup = [], [], []

    def step(self, n, pads, drive):
        c, d = pads >> self.scl & 1, pads >> self.sda & 1
        if d != self.d: self.chg = n
        if c and not self.c:
            self.low.append(n - self.fall); self.setup.append(n - self.chg); self.rise = n
        if self.c and not c: self.high.append(n - self.rise); self.fall = n
        self.c, self.d = c, d


class Recorder:
    """Every pad change on the chosen pins, with its clock number."""
    def __init__(self, mask):
        self.mask, self.prev, self.ev = mask, None, []

    def step(self, n, pads, drive):
        if pads & self.mask != self.prev:
            self.prev = pads & self.mask; self.ev.append((n, self.prev))


def pack(bits):
    return [int("".join(map(str, bits[i:i + 8])), 2) for i in range(0, len(bits) - 7, 8)]
