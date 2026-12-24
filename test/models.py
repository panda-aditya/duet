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
    """Any mode. Data changes `tco` clocks after the edge that calls for it."""
    def __init__(self, sck, mosi, miso, cs, reply, mode=0, tco=0):
        self.p, self.reply, self.cpol, self.cpha = (sck, mosi, miso, cs), list(reply), mode >> 1, mode & 1
        self.sck, self.cs, self.frames, self.out = 0, 1, [], [0] * (tco + 1)

    def step(self, n, pads, drive):
        sck, mosi, miso, cs = (pads >> i & 1 for i in self.p)
        sck ^= self.cpol                                  # 1 = away from idle
        if self.cs and not cs: self.bits, self.k = [], -self.cpha
        if not cs:
            lead, trail = sck and not self.sck, self.sck and not sck
            if trail if self.cpha else lead: self.bits.append(mosi)
            if lead if self.cpha else trail: self.k += 1
            k = max(self.k, 0)
            byte = self.reply[k // 8] if k // 8 < len(self.reply) else 0
            self.out = self.out[1:] + [byte >> (7 - k % 8) & 1]
            drive(self.p[2], self.out[0])
        if cs and not self.cs: self.frames.append(pack(self.bits))
        self.sck, self.cs = sck, cs


class SpiController:
    """Any mode, no gaps between bytes. `half` clocks per half period, `lead` from select to the first
    clock edge. With `cut`, chip select rises after that many clock edges."""
    def __init__(self, sck, mosi, miso, cs, half, data, start, mode=0, lead=None, cut=None):
        self.p, self.half, self.cpol, self.cpha = (sck, mosi, miso, cs), half, mode >> 1, mode & 1
        self.start, self.t0 = start, start + (half if lead is None else lead)
        self.bits = [b >> (7 - i) & 1 for b in data for i in range(8)]
        self.edges = 2 * len(self.bits) if cut is None else cut
        self.sampled, self.done, self.last = [], False, -1

    def step(self, n, pads, drive):
        sck, mosi, miso, cs = self.p
        h = (n - self.t0) // self.half if n >= self.t0 else -1     # index of the latest clock edge
        drive(cs, 0 if n >= self.start and h <= self.edges else 1)
        i = min(h, self.edges - 1)
        drive(sck, (i >= 0 and i % 2 == 0) ^ self.cpol)
        k = i // 2 if self.cpha else (i + 1) // 2
        drive(mosi, self.bits[min(max(k, 0), len(self.bits) - 1)])
        if h != self.last and 0 <= h < self.edges and h % 2 == self.cpha:
            self.sampled.append(pads >> miso & 1)                   # the level as the edge is made
        self.last, self.done = h, h >= self.edges + 3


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


class I2cController:
    """Runs messages, joined by repeated STARTs and ended by a STOP. Each is (address byte, data to
    write or number of bytes to read). Waits for a stretched clock. Notes ACKs and what it reads."""
    def __init__(self, scl, sda, quarter, messages, start):
        self.pin, self.q, self.messages, self.start = (scl, sda), quarter, messages, start
        self.out, self.acks, self.got, self.done = [1, 1], [], [], False
        self.script = self.run()

    def step(self, n, pads, drive):
        self.scl, self.sda = pads >> self.pin[0] & 1, pads >> self.pin[1] & 1
        if n >= self.start: next(self.script, None)
        for pin, v in zip(self.pin, self.out):
            if not v: drive(pin, 0)                              # open drain

    def wait(self, n):
        for _ in range(n): yield

    def bit(self, v):
        yield from self.wait(self.q)
        self.out[1] = v
        yield from self.wait(self.q)
        yield from self.rise()
        got = self.sda
        yield from self.wait(self.q)
        self.out[0] = 0
        return got

    def rise(self):
        self.out[0] = 1; yield
        while not self.scl: yield
        yield from self.wait(self.q)

    def byte(self, v, ack):
        r = 0
        for i in range(7, -1, -1): r = r << 1 | (yield from self.bit(v >> i & 1))
        return r, (yield from self.bit(ack))

    def run(self):
        for i, (addr, body) in enumerate(self.messages):
            if i:                                                # repeated START
                yield from self.wait(self.q); self.out[1] = 1
                yield from self.wait(self.q); yield from self.rise()
            self.out[1] = 0; yield from self.wait(2 * self.q); self.out[0] = 0
            _, nack = yield from self.byte(addr, 1)
            self.acks.append(1 - nack)
            if nack: continue
            if addr & 1:
                for j in range(body):
                    v, _ = yield from self.byte(0xFF, int(j == body - 1))
                    self.got.append(v)
            else:
                for v in body:
                    _, nack = yield from self.byte(v, 1)
                    self.acks.append(1 - nack)
        yield from self.wait(self.q); self.out[1] = 0
        yield from self.wait(self.q); yield from self.rise()
        self.out[1] = 1; self.done = True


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
