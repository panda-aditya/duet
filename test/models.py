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


def modbus_crc(data):
    """From the Modbus over serial line specification, 6.2.2: low byte first on the line."""
    r = 0xFFFF
    for byte in data:
        r ^= byte
        for _ in range(8):
            carry = r & 1; r >>= 1
            if carry: r ^= 0xA001
    return [r & 255, r >> 8]


class ModbusDevice:
    """Holding registers: functions 3 (read) and 6 (write one). Answers 3.5 characters after a request, if it is for it and right."""
    def __init__(self, pin, bit, addr, regs):
        self.uart, self.bit, self.addr, self.regs, self.last, self.reply = Uart(pin, bit), bit, addr, dict(regs), 0, None

    @staticmethod
    def answer(addr, regs, req):
        """The reply to a request, and what it does to the registers."""
        if len(req) != 8 or req[0] != addr or modbus_crc(req[:-2]) != req[-2:]: return None
        at, val = req[2] << 8 | req[3], req[4] << 8 | req[5]
        if req[1] == 3 and all(at + i in regs for i in range(val)):
            body = [addr, 3, 2 * val] + [x for i in range(val) for x in divmod(regs[at + i], 256)]
        elif req[1] == 6 and at in regs: regs[at] = val; body = req[:6]
        else: body = [addr, req[1] | 0x80, 2 if req[1] in (3, 6) else 1]
        return body + modbus_crc(body)

    def step(self, n, pads, drive):
        u = self.uart
        if u.rx0 is not None or u.frame is not None: self.last = n
        u.step(n, pads, drive)
        if u.rx and u.frame is None and not u.queue and n - self.last > 35 * self.bit:
            r = self.answer(self.addr, self.regs, u.rx); u.rx = []
            if r: u.queue = r


class ModbusController:
    """Sends requests one at a time; a reply ends after 1.5 characters of silence, and no character may come later than that."""
    def __init__(self, pin, bit): self.uart, self.bit, self.replies, self.last, self.mute, self.starts = Uart(pin, bit), bit, [], 0, 0, []

    def ask(self, body, spoil=0):
        req = body + modbus_crc(body); req[-1] ^= spoil
        self.uart.queue = list(req); self.mute = len(req); return req

    def step(self, n, pads, drive):
        u = self.uart; was = u.rx0
        u.step(n, pads, drive)
        if u.rx0 is not None: self.last = n
        if u.rx0 is not None and was is None and not self.mute: self.starts.append(n)
        if self.mute and len(u.rx) == self.mute: u.rx, self.mute, self.end = [], 0, n        # its own request
        elif u.rx and not self.mute and n - self.last > 15 * self.bit: self.replies.append(u.rx); u.rx = []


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
    clock edge. With `cut`, chip select rises after that many clock edges, and `lag` clocks later than usual."""
    def __init__(self, sck, mosi, miso, cs, half, data, start, mode=0, lead=None, cut=None, lag=0):
        self.p, self.half, self.cpol, self.cpha = (sck, mosi, miso, cs), half, mode >> 1, mode & 1
        self.start, self.t0 = start, start + (half if lead is None else lead)
        self.bits = [b >> (7 - i) & 1 for b in data for i in range(8)]
        self.edges = 2 * len(self.bits) if cut is None else cut
        self.up = self.t0 + (self.edges + 1) * half + lag
        self.sampled, self.done, self.last = [], False, -1

    def step(self, n, pads, drive):
        sck, mosi, miso, cs = self.p
        h = (n - self.t0) // self.half if n >= self.t0 else -1     # index of the latest clock edge
        drive(cs, 0 if self.start <= n < self.up else 1)
        i = min(h, self.edges - 1)
        drive(sck, (i >= 0 and i % 2 == 0) ^ self.cpol)
        k = i // 2 if self.cpha else (i + 1) // 2
        drive(mosi, self.bits[min(max(k, 0), len(self.bits) - 1)])
        if h != self.last and 0 <= h < self.edges and h % 2 == self.cpha:
            self.sampled.append(pads >> miso & 1)                   # the level as the edge is made
        self.last, self.done = h, h >= self.edges + 3


class I2cTarget:
    """Register-file target: first written byte is the pointer. Event driven. `stretch` holds the clock low before each byte
    it sends, `ack_stretch` before each acknowledge; if that is `late`, it pulls the data line only 10 clocks before
    it lets the clock go. After `room` bytes of data it refuses the next, and listens again from the next START on."""
    def __init__(self, scl, sda, addr, stretch=0, ack_stretch=0, late=False, room=None):
        self.scl, self.sda, self.addr, self.stretch = scl, sda, addr, stretch
        self.ack_stretch, self.late, self.room = ack_stretch, late, room
        self.mem, self.ptr, self.log = [i * 7 & 255 for i in range(256)], 0, []
        self.c = self.d = 1
        self.state, self.pull, self.hold = "idle", False, 0

    def reset(self, pads):
        """The power is back: it waits for a START."""
        self.c, self.d = pads >> self.scl & 1, pads >> self.sda & 1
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
            if self.n == 8:
                self.byte_end()
                if self.pull: self.hold = self.ack_stretch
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
        if self.pull and not (self.late and self.n == 8 and self.hold > 10): drive(self.sda, 0)
        if self.hold: self.hold -= 1; drive(self.scl, 0)

    def byte_end(self):
        self.pull = False
        if self.state == "addr":
            self.rw = self.sh & 1
            if self.sh >> 1 != self.addr: self.state = "idle"; return
            self.pull = True
        elif self.state == "ptr": self.ptr = self.sh; self.pull = True
        elif self.state == "recv":
            if self.room == 0: self.state = "idle"; return
            if self.room: self.room -= 1
            self.mem[self.ptr] = self.sh; self.log.append(self.sh)
            self.ptr = self.ptr + 1 & 255; self.pull = True


class I2cController:
    """Runs messages, joined by repeated STARTs and ended by a STOP. Each is (address byte, data to
    write or number of bytes to read). Waits for a stretched clock. Notes ACKs and what it reads.
    With false_start, breaks off the first address after that many bits with a repeated START; 9: it sends all of
    somebody else's address, and the START comes while the clock is high for the acknowledge.
    `pause` = (bit, level, clocks): it takes a rest during that bit, counted from 0 over all messages, with the clock at that level.
    `stop_at` = bit: it sends a STOP there instead, whatever the bit was for, and goes on with the next message."""
    def __init__(self, scl, sda, quarter, messages, start, false_start=0, pause=None, stop_at=None):
        self.false_start, self.pause, self.stop_at, self.bits = false_start, pause, stop_at, 0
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

    def rest(self, level):
        if self.pause and self.pause[:2] == (self.bits, level): yield from self.wait(self.pause[2])

    def bit(self, v):
        if self.bits == self.stop_at: raise EOFError
        yield from self.wait(self.q)
        self.out[1] = v
        yield from self.rest(0)
        yield from self.wait(self.q)
        yield from self.rise()
        got = self.sda
        yield from self.rest(1)
        self.bits += 1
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
        while True:
            try: yield from self.messages_run(); return
            except EOFError:                                                         # a STOP out of turn, then the messages that are left
                self.bits += 1; yield from self.stop(); yield from self.wait(4 * self.q)
                self.messages = self.messages[self.at + 1:]; self.done = not self.messages
                if self.done: return

    def stop(self):
        yield from self.wait(self.q); self.out[1] = 0
        yield from self.wait(self.q); yield from self.rise()
        self.out[1] = 1

    def messages_run(self):
        if self.false_start:
            self.out[1] = 0; yield from self.wait(2 * self.q); self.out[0] = 0
            for i in range(min(self.false_start, 8)): yield from self.bit((self.messages[0][0] ^ 0x42 * (self.false_start > 8)) >> 7 - i & 1)
        for i, (addr, body) in enumerate(self.messages):
            self.at = i
            if i or self.false_start:                                                # repeated START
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
        yield from self.stop(); self.done = True


class Mortal:
    """Any device, until clock `dies`: then it loses power and lets go of everything. `pulling` tells
    whether it was driving a line at that moment. From clock `back` on it has power again, if that is given."""
    def __init__(self, dev, dies, back=None): self.dev, self.dies, self.back, self.pulling = dev, dies, back, False

    def step(self, n, pads, drive):
        if n >= self.dies:
            if n == self.back: self.dev.reset(pads)
            if self.back is None or n < self.back: return
            self.dev.step(n, pads, drive); return
        self.pulling = False

        def watch(pin, v): self.pulling = True; drive(pin, v)
        self.dev.step(n, pads, watch)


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


class OneWireDevice:
    """A read-only-memory part like a DS18B20: presence, then READ ROM (0x33). Times from its data
    sheet: reset at least 480 us, presence after 15-60 us for 60-240 us, bits read after 15-60 us."""
    def __init__(self, pin, us, rom):
        self.pin, self.us, self.rom = pin, us, rom
        self.prev, self.fell, self.low_until, self.low_from = 1, 0, -1, 0
        self.log, self.bits, self.out, self.look = [], [], [], None

    def step(self, n, pads, drive):
        v = pads >> self.pin & 1
        if self.prev and not v and not self.low_from <= n <= self.low_until:   # not its own pulse
            self.fell = n
            if self.out:
                if not self.out.pop(0): self.low_from, self.low_until = n, n + 30 * self.us
            else: self.look = n + 30 * self.us
        if not self.prev and v and n - self.fell >= 480 * self.us:
            self.low_from, self.low_until = n + 30 * self.us, n + 150 * self.us
            self.log.append("R"); self.bits, self.out, self.look = [], [], None
            self.fell = n                                         # its own pulse is no second reset
        if self.look is not None and n >= self.look and n - self.fell < 100 * self.us:
            self.look = None; self.bits.append(v)
            if len(self.bits) == 8:
                self.log.append(pack(self.bits[::-1])[0]); self.bits = []
                if self.log[-1] == 0x33: self.out = [b >> i & 1 for b in self.rom for i in range(8)]
        self.prev = v
        if self.low_from <= n < self.low_until: drive(self.pin, 0)


class Script:
    """Base of the reference controllers: run() is a generator advanced once per clock."""
    def __init__(self, pins, start):
        self.pins, self.start, self.out, self.done = pins, start, [None] * len(pins), False
        self.script = self.main()

    def main(self):
        yield from self.run(); self.done = True

    def step(self, n, pads, drive):
        self.level = [pads >> p & 1 for p in self.pins]
        if n >= self.start: next(self.script, None)
        for p, v in zip(self.pins, self.out):
            if v is not None: drive(p, v)

    def wait(self, n):
        for _ in range(int(n)): yield


class OneWireMaster(Script):
    """Reset, then writes bytes, then reads n. A 1 is `one` us low (1 to 15), a 0 `zero` us (60 to 120)."""
    def __init__(self, pin, us, send, n, start, one=6, zero=60):
        self.us, self.send, self.n, self.got, self.present = us, send, n, [], None
        self.one, self.zero = one, zero
        super().__init__([pin], start)

    def low(self, us):
        self.out[0] = 0; yield from self.wait(us * self.us); self.out[0] = None

    def reset(self):
        yield from self.low(500); yield from self.wait(70 * self.us)
        self.present = not self.level[0]
        yield from self.wait(430 * self.us)

    def run(self):
        yield from self.reset()
        for byte in self.send:
            for i in range(8):
                low = self.one if byte >> i & 1 else self.zero
                yield from self.low(low); yield from self.wait(max(75 - low, 6) * self.us)
        for _ in range(self.n):
            r = 0
            for i in range(8):
                yield from self.low(6); yield from self.wait(8 * self.us)
                r |= self.level[0] << i
                yield from self.wait(61 * self.us)
            self.got.append(r)
        yield from self.reset()


class Ws2812Strip:
    """LEDs that judge every pulse by the datasheet: 0.4 or 0.8 us high, each within 0.15. 50 us low ends a refresh."""
    def __init__(self, pin, us):
        self.pin, self.us, self.prev, self.since = pin, us, 0, None
        self.bits, self.refreshes, self.errors, self.longest = [], [], [], 0

    def step(self, n, pads, drive):
        v = pads >> self.pin & 1
        if self.since is None:                                    # wait for the line to go quiet first
            if not v: self.since = n
            return
        width = (n - self.since) / self.us
        if v != self.prev:
            if self.prev:
                if 0.25 <= width <= 0.55: self.bits.append(0)
                elif 0.65 <= width <= 0.95: self.bits.append(1)
                else: self.errors.append(width)
            elif self.bits: self.longest = max(self.longest, width)
            self.prev, self.since = v, n
        elif not v and width >= 50 and self.bits:
            self.refreshes.append(pack(self.bits)); self.bits = []


class Ws2812Sender(Script):
    """Any controller: `zero` and `one` us high, `period` us per bit. Each item is a list of bits."""
    def __init__(self, pin, us, refreshes, start, zero=0.4, one=0.8, period=1.25):
        self.us, self.refreshes, self.high, self.period = us, refreshes, (zero, one), period
        super().__init__([pin], start); self.out[0] = 0

    def run(self):
        for bits in self.refreshes:
            for bit in bits:
                h = round(self.high[bit] * self.us)
                self.out[0] = 1; yield from self.wait(h)
                self.out[0] = 0; yield from self.wait(round(self.period * self.us) - h)
            yield from self.wait(60 * self.us)


class DaliNode(Script):
    """Sends (gap, bytes) frames, each `gap` half bits after the last, and hears everything on the bus. `te`: clocks
    in half a bit; what it hears is measured by the start bit, within 12% of `nominal`. A 1 is low then high. Two idle bits end a frame, so nothing may start within 4 half bits."""
    def __init__(self, pin, te, frames, start, nominal=None):
        self.te, self.frames, self.pin, self.nominal, self.hear_te = te, frames, pin, nominal or te, te
        self.t0, self.halves, self.heard, self.errors, self.ended, self.last = None, [], [], [], None, 1
        super().__init__([pin], start)

    def run(self):
        for gap, data in self.frames:
            yield from self.wait(gap * self.te)
            for bit in [1] + [b >> i & 1 for b in data for i in range(7, -1, -1)]:
                for half in (0, 1) if bit else (1, 0):
                    self.out[0] = None if half else 0             # open drain
                    yield from self.wait(self.te)
            self.out[0] = None
            yield from self.wait(4 * self.te)

    def step(self, n, pads, drive):
        v = pads >> self.pin & 1
        if self.t0 is None:
            if self.last and not v:
                if self.ended and n - self.ended < 3.5 * self.nominal: self.errors.append("stop bits cut short")
                self.t0, self.halves, self.hear_te = n, [], None
        elif self.hear_te is None:                                # the first half of the start bit is always low
            if v:
                self.hear_te, self.halves = n - self.t0, [0]
                if abs(self.hear_te / self.nominal - 1) > 0.12: self.errors.append(("speed", self.hear_te))
        elif n - self.t0 >= (len(self.halves) + 0.5) * self.hear_te:
            self.halves.append(v)
            if len(self.halves) % 2 == 0:
                pair = tuple(self.halves[-2:])
                if pair == (0, 0): self.errors.append("no edge")
                if pair == (1, 1):
                    bits = [b for _, b in zip(self.halves[:-2:2], self.halves[1:-2:2])]
                    if bits[:1] != [1] or len(bits) % 8 != 1: self.errors.append(bits)
                    self.heard.append(pack(bits[1:]))
                    self.ended, self.t0 = self.t0 + (len(self.halves) - 2) * self.hear_te, None
        self.last = v
        super().step(n, pads, drive)


class Ps2Host:
    """Reads on the falling clock; checks start, odd parity and stop. Holds the clock low during `inhibit`,
    a list of (from, to) in clocks, and forgets the byte that was on its way."""
    def __init__(self, clk, dat, inhibit=()):
        self.clk, self.dat, self.prev, self.bits, self.got, self.errors = clk, dat, 1, [], [], 0
        self.inhibit = inhibit

    def step(self, n, pads, drive):
        c = pads >> self.clk & 1
        if any(a <= n < b for a, b in self.inhibit): drive(self.clk, 0); self.bits, self.prev = [], 0; return
        if self.prev and not c:
            self.bits.append(pads >> self.dat & 1)
            if len(self.bits) == 11:
                self.errors += self.bits[0] != 0 or self.bits[10] != 1 or sum(self.bits[1:10]) % 2 != 1
                self.got += pack(self.bits[8:0:-1]); self.bits = []
        self.prev = c


class Ps2Device(Script):
    def __init__(self, clk, dat, quarter, data, start, spoil=()):
        self.q, self.data, self.spoil = quarter, data, spoil
        super().__init__([clk, dat], start)

    def run(self):
        for j, byte in enumerate(self.data):
            bits = [byte >> i & 1 for i in range(8)]
            for b in [0, *bits, 1 - sum(bits) % 2 ^ (j in self.spoil), 1]:
                self.out[1] = None if b else 0; yield from self.wait(self.q)
                self.out[0] = 0; yield from self.wait(2 * self.q)
                self.out[0] = None; yield from self.wait(self.q)
            self.out[1] = None; yield from self.wait(4 * self.q)


class JtagTap:
    """IEEE 1149.1 TAP: 4-bit IR, IDCODE (1, chosen by reset), an 8-bit register (2), BYPASS (others)."""
    NEXT = {"TLR": ("RTI", "TLR"), "RTI": ("RTI", "SDR"), "SDR": ("CDR", "SIR"), "CDR": ("ShDR", "E1DR"),
            "ShDR": ("ShDR", "E1DR"), "E1DR": ("PDR", "UDR"), "PDR": ("PDR", "E2DR"), "E2DR": ("ShDR", "UDR"),
            "UDR": ("RTI", "SDR"), "SIR": ("CIR", "TLR"), "CIR": ("ShIR", "E1IR"), "ShIR": ("ShIR", "E1IR"),
            "E1IR": ("PIR", "UIR"), "PIR": ("PIR", "E2IR"), "E2IR": ("ShIR", "UIR"), "UIR": ("RTI", "SDR")}

    def __init__(self, tck, tms, tdi, tdo, idcode, reg=0):
        self.p, self.idcode, self.reg = (tck, tms, tdi, tdo), idcode, reg
        self.state, self.ir, self.sr, self.len, self.tdo, self.prev = "RTI", 15, 0, 1, None, 0

    def step(self, n, pads, drive):
        tck, tms, tdi = (pads >> i & 1 for i in self.p[:3])
        if tck and not self.prev:
            st = self.state
            if st == "CDR": self.sr, self.len = {1: (self.idcode, 32), 2: (self.reg, 8)}.get(self.ir, (0, 1))
            if st == "CIR": self.sr, self.len = 0b0101, 4
            if st in ("ShDR", "ShIR"): self.sr = self.sr >> 1 | tdi << self.len - 1
            self.state = self.NEXT[st][tms]
            if self.state == "TLR": self.ir = 1
        if self.prev and not tck:
            if self.state == "UDR" and self.ir == 2: self.reg = self.sr
            if self.state == "UIR": self.ir = self.sr
            self.tdo = self.sr & 1 if self.state in ("ShDR", "ShIR") else None
        self.prev = tck
        if self.tdo is not None: drive(self.p[3], self.tdo)


class JtagController(Script):
    def __init__(self, tck, tms, tdi, tdo, half, bits, start):
        self.half, self.bits, self.got = half, bits, []
        super().__init__([tck, tms, tdi, tdo], start); self.out[0] = 0

    def run(self):
        for tms, tdi in self.bits:
            self.out[1:3] = [tms, tdi]; yield from self.wait(self.half)
            self.got.append(self.level[3])
            self.out[0] = 1; yield from self.wait(self.half)
            self.out[0] = 0


class SwdTarget:
    """Arm debug interface, line level: 32-bit registers by request address, answers with `ack`."""
    def __init__(self, ck, io, regs, ack=1):
        self.p, self.regs, self.ack, self.log = (ck, io), regs, ack, []
        self.prev, self.out, self.ones = 1, None, 0               # the clock floats high at first
        self.script = self.dead(); next(self.script)              # deaf until the first line reset

    def step(self, n, pads, drive):
        ck, io = (pads >> i & 1 for i in self.p)
        if ck and not self.prev:                                  # reads and then drives on rising edges
            if self.ones >= 50 and not io:                        # line reset: 50 clocks high, then low
                self.log.append("reset"); self.out = None; self.script = self.run(); next(self.script)
            else: self.script.send(io)
            self.ones = self.ones + 1 if io else 0
        self.prev = ck
        if self.out is not None: drive(self.p[1], self.out)

    def dead(self):
        while True: yield

    def run(self):
        while True:
            if not (yield): continue
            r = []
            for _ in range(7): r.append((yield))
            ok = sum(r[:4]) % 2 == r[4] and r[5:] == [0, 1]
            if not ok: self.log.append("bad request"); yield from self.dead()
            read, addr = r[1], r[0] | r[2] << 1 | r[3] << 2
            yield
            for i in range(3): self.out = self.ack >> i & 1; yield
            if self.ack != 1: self.out = None; self.log.append("refused"); yield; continue
            if read:
                v = self.regs[addr]
                for b in [v >> i & 1 for i in range(32)] + [bin(v).count("1") % 2]: self.out = b; yield
                self.out = None; self.log.append(("read", addr)); yield
            else:
                self.out = None; yield
                v = 0
                for i in range(32): v |= (yield) << i
                good = (yield) == bin(v).count("1") % 2
                if good: self.regs[addr] = v
                self.log.append(("write", addr, v) if good else "bad parity")


class SwdHost(Script):
    """ops: (request byte, None) to read or (request byte, value) to write. Notes (ack, data, parity ok).
    Starts with a line reset of `ones` ones and `zeros` zeros."""
    def __init__(self, ck, io, half, ops, start, ones=53, zeros=8):
        self.half, self.ops, self.got, self.ones, self.zeros = half, ops, [], ones, zeros
        super().__init__([ck, io], start); self.out = [0, 0]

    def clock(self, v):
        self.out[1] = v; yield from self.wait(self.half)
        got = self.level[1]
        self.out[0] = 1; yield from self.wait(self.half)
        self.out[0] = 0
        return got

    def take(self, n):
        v = 0
        for i in range(n): v |= (yield from self.clock(None)) << i
        return v

    def run(self):
        for v in [1] * 56 + [0xE79E >> i & 1 for i in range(16)] + [1] * self.ones + [0] * self.zeros:
            yield from self.clock(v)                              # line reset, JTAG-to-SWD, line reset
        for req, value in self.ops:
            for i in range(8): yield from self.clock(req >> i & 1)
            yield from self.clock(None)
            ack, data, good = (yield from self.take(3)), None, None
            if ack == 1 and value is None:
                data = yield from self.take(32)
                good = (yield from self.take(1)) == bin(data).count("1") % 2
            yield from self.clock(None)
            if ack == 1 and value is not None:
                for i in range(32): yield from self.clock(value >> i & 1)
                yield from self.clock(bin(value).count("1") % 2)
            self.got.append((ack, data, good))
            for _ in range(8): yield from self.clock(0)


class ShiftRegister:
    """n bits. Shifts in on rising clock edges, its last bit goes out on falling ones; latches as cs rises."""
    def __init__(self, sck, din, dout, cs, n):
        self.p, self.n, self.reg, self.latched, self.prev = (sck, din, dout, cs), n, 0, [], (0, 1)
        self.out = 0

    def step(self, n, pads, drive):
        sck, din, cs = (pads >> self.p[i] & 1 for i in (0, 1, 3))
        if not cs:
            if sck and not self.prev[0]: self.reg = (self.reg << 1 | din) & ((1 << self.n) - 1)
            if not sck: self.out = self.reg >> self.n - 1
            drive(self.p[2], self.out)
        elif not self.prev[1]: self.latched.append(self.reg)
        self.prev = sck, cs


def can_crc(bits):
    """CRC-15/CAN: x^15 + x^14 + x^10 + x^8 + x^7 + x^4 + x^3 + 1, by long division."""
    r = bits + [0] * 15
    for i in range(len(bits)):
        if r[i]:
            for k in (0, 1, 5, 7, 8, 11, 12, 15): r[i + k] ^= 1
    return r[-15:]


class CanNode:
    """A CAN 2.0A node: sends its queue of (id, data or number of bytes to request), acknowledges and logs
    what it hears. On one open-drain wire, or behind a CanTransceiver. Bit time in clocks, any fraction."""
    def __init__(self, pin, bit, queue=(), ack=True, spoil=False):
        self.pin, self.bit, self.queue, self.ack, self.spoil = pin, bit, list(queue), ack, spoil
        self.dirty = None                                         # make this bit after the CRC dominant,
        self.dirty_rx = None                                      # or this one of somebody else's frame
        self.out, self.next, self.prev, self.phase, self.sampled, self.log = 1, 1, 1, 0, False, []
        self.quiet = 0
        self.script = self.run(); next(self.script)

    def level(self, bus):
        """One clock: the bus level now; returns what this node puts there."""
        self.phase += 1
        fell, self.prev = self.prev and not bus, bus
        if fell and self.out:                                     # synchronise to the others' falling edges
            if self.sampled: self.out, self.sampled = self.next, False
            self.phase = 0
        if not self.sampled and self.phase >= 0.75 * self.bit: self.sampled = True; self.script.send(bus)
        if self.phase >= self.bit: self.phase -= self.bit; self.sampled = False; self.out = self.next
        return self.out

    def step(self, n, pads, drive):
        if not self.level(pads >> self.pin & 1): drive(self.pin, 0)

    def bits(self, ident, data):
        rtr = isinstance(data, int); n = data if rtr else len(data)
        b = [0] + [ident >> i & 1 for i in range(10, -1, -1)] + [int(rtr), 0, 0] + [n >> i & 1 for i in (3, 2, 1, 0)]
        for x in () if rtr else data: b += [x >> i & 1 for i in range(7, -1, -1)]
        b += can_crc(b)
        if self.spoil: b[-1] ^= 1
        wire = []
        for x in b:
            wire.append(x)
            if len(wire) >= 5 and len(set(wire[-5:])) == 1: wire.append(1 - x)
        return wire

    def run(self):
        while True:
            mine = bool(self.queue) and self.quiet >= 11
            self.next = 0 if mine else 1
            b = yield
            self.next = 1
            if b: self.quiet += 1; continue
            ready, self.quiet = self.quiet >= 11, 0
            if ready: yield from self.frame(self.bits(*self.queue[0]) if mine else None)

    def frame(self, tx):
        raw, got, need = [0], [0], None
        while True:
            if len(got) == 19:
                n = got[15] * 8 + got[16] * 4 + got[17] * 2 + got[18]
                need = 34 if got[12] else 34 + 8 * min(n, 8)
            stuff = len(raw) >= 5 and len(set(raw[-5:])) == 1
            if len(got) == need and not stuff: break
            self.next = tx[len(raw)] if tx else 1
            b = yield
            if tx and b != tx[len(raw)]:
                if b or len(got) > 12: self.next = 1; self.log.append("bit error"); return
                tx = None; self.log.append("lost")
            if stuff and b == raw[-1]: self.next = 1; self.log.append("stuff error"); return
            if not stuff: got.append(b)
            raw.append(b)
        good, dirty = can_crc(got[:-15]) == got[-15:], self.dirty if tx else self.dirty_rx
        self.next = int(dirty != 0); yield                         # CRC delimiter
        self.next = int(tx is not None or not good or not self.ack); acked = not (yield)
        for i in range(1, 9):                                      # ACK delimiter, end of frame
            self.next = int(dirty != i)
            if not (yield) and dirty != i: self.next = 1; self.log.append("form error"); return
        self.next, self.quiet = 1, 8
        if tx: self.log.append("sent" if acked else "no ack"); self.queue.pop(0); return
        ident = int("".join(map(str, got[1:12])), 2)
        self.log.append((ident, n if got[12] else bytes(pack(got[19:-15])), good))


class CanTransceiver:
    """Joins a TXD and an RXD pin to a bus with other nodes on it."""
    def __init__(self, txd, rxd, *nodes):
        self.txd, self.rxd, self.nodes, self.bus = txd, rxd, nodes, 1

    def step(self, n, pads, drive):
        own = pads >> self.txd & 1
        self.bus = min([own] + [x.level(self.bus) for x in self.nodes])
        drive(self.rxd, self.bus)


class Recorder:
    """Every pad change on the chosen pins, with its clock number."""
    def __init__(self, mask):
        self.mask, self.prev, self.ev = mask, None, []

    def step(self, n, pads, drive):
        if pads & self.mask != self.prev:
            self.prev = pads & self.mask; self.ev.append((n, self.prev))


def pack(bits):
    return [int("".join(map(str, bits[i:i + 8])), 2) for i in range(0, len(bits) - 7, 8)]


def crc_lsb(data, poly, init=0xFFFF):
    """CRC-16 with bits reversed, inverted at the end, as USB (poly 0xA001) and X.25 (0x8408) send it."""
    r = init
    for byte in data:
        r ^= byte
        for _ in range(8): r = r >> 1 ^ (poly if r & 1 else 0)
    r ^= 0xFFFF
    return [r & 255, r >> 8]


def usb_token(pid, addr, ep):
    """A token: PID, 7 bits of address, 4 of endpoint, CRC5. Written from the definition in USB 2.0, 8.3.5."""
    v = addr | ep << 7; r = 31
    for i in range(11): r = (r << 1 & 31) ^ (5 if (r >> 4) ^ (v >> i & 1) else 0)
    v |= sum((~r >> 4 - i & 1) << i for i in range(5)) << 11
    return [pid, v & 255, v >> 8]


class UsbWire:
    """The far end of a USB cable, bit times in clocks (may be a fraction, to be off speed). Sends packets as the
    specification draws them and decodes whatever is on the pair with its own clock, started by each edge.
    `dp` is the line that idles high. While nobody drives, the resistors hold idle: it does that too, weakly."""
    def __init__(self, dp, dm, bit, skew=0, jitter=None, stretch=0):
        self.pins, self.bit, self.skew = (dp, dm), bit, skew
        self.script, self.queue, self.packets, self.errors = None, [], [], []
        self.prev, self.next, self.nrz, self.active, self.se0 = 1, None, [], False, 0
        self.jitter, self.stretch = jitter, stretch              # moves each edge by jitter() clocks; the last bit lasts longer
        self.ends, self.starts = [], []                          # when each packet seen ended (idle again) and began

    def send(self, *packets): self.queue += packets

    def levels(self, packet):
        """(level, or None for both low; length in bits)"""
        bits, ones, lv = [0] * 7 + [1], 0, 1
        for b in packet: bits += [b >> i & 1 for i in range(8)]
        for b in bits:
            lv = lv if b else 1 - lv; yield lv
            ones = ones + 1 if b else 0
            if ones == 6: lv = 1 - lv; ones = 0; yield lv
        yield None; yield None; yield 1

    def step(self, n, pads, drive):
        d, m = (pads >> p & 1 for p in self.pins)
        # ---- receive ----
        if not d and not m: self.se0 += 1
        else:
            if self.se0 and d and self.active and self.se0 >= 0.9 * self.bit: self.finish(n)
            self.se0 = 0
        if d != self.prev:
            if not self.active and not d and m: self.active, self.nrz = True, []; self.level = 1; self.starts.append(n)
            self.next = n + self.bit / 2
        elif self.next is not None and n >= self.next:
            self.next += self.bit
            if self.active and (d or m): self.nrz.append(int(d == self.level)); self.level = d
        self.prev = d
        # ---- send ----
        if self.script is None and self.queue and not self.active:
            self.script, at = [], n
            for lv in self.levels(self.queue.pop(0)):
                if lv is None and self.script and self.script[-1][1] is not None: at += self.stretch * self.bit
                self.script.append((at + (self.jitter() if self.jitter and self.script else 0), lv)); at += self.bit
            self.until, self.k = at, 0
        if self.script is not None:
            k = self.k
            while k + 1 < len(self.script) and n >= self.script[k + 1][0]: k += 1
            self.k = k
            if n >= self.until: self.script = None
            else:
                at, lv = self.script[k]
                old = self.script[k - 1][1] if k and n - at < self.skew else lv
                drive(self.pins[0], lv or 0); drive(self.pins[1], 0 if old is None else 1 - old)

    def finish(self, n):
        self.active = False; self.ends.append(n)
        bits, ones, out = self.nrz, 0, []
        if 1 not in bits[:9] or bits[: bits.index(1)] != [0] * bits.index(1): self.errors.append("sync"); return
        for b in bits[bits.index(1):]:
            if ones == 6:
                if b: self.errors.append("stuffing"); return
                ones = 0; continue
            out.append(b); ones = ones + 1 if b else 0
        out = out[1:]
        if len(out) % 8 == 1 and len(out) > 8 and out[-1]: out.pop()         # 7.1.9.1: hubs may stretch the last bit
        if len(out) % 8: self.errors.append(f"{len(out)} bits"); return
        self.packets.append([sum(b << i for i, b in enumerate(out[j:j + 8])) for j in range(0, len(out), 8)])


class HdlcNode:
    """Flags, zero insertion and NRZI or plain levels, from ISO 13239. Sends frames given without their CRC."""
    def __init__(self, pin, bit, frames=(), start=0, nrzi=True, listen=False, flags=None, raw=()):
        self.pin, self.bit, self.nrzi, self.frames, self.bad = pin, bit, nrzi, [], 0
        bits = [1] * 12
        FLAG = [0, 1, 1, 1, 1, 1, 1, 0]
        for r in raw: bits += FLAG + r                           # bits as they are, for what should not be sent
        for i, f in enumerate(frames):
            # flags = how many between two frames, without idle ones; one is shared by both
            if flags is None or not i: bits += FLAG
            ones = 0
            for b in (b >> i & 1 for b in [*f, *crc_lsb(f, 0x8408)] for i in range(8)):
                bits.append(b); ones = ones + 1 if b else 0
                if ones == 5: bits.append(0); ones = 0
            bits += FLAG + [1] * 20 if flags is None else FLAG * flags
        if flags is not None: bits += [1] * 20
        lv, self.wave = 1, []
        for b in bits: lv = (lv if b else 1 - lv) if nrzi else b; self.wave.append(lv)
        self.start, self.listen = start, listen
        self.prev = self.last = 1; self.next = None; self.bits = []

    def step(self, n, pads, drive):
        k = int((n - self.start) / self.bit) if n >= self.start else 0
        if not self.listen: drive(self.pin, self.wave[k] if k < len(self.wave) else self.wave[-1])
        d = pads >> self.pin & 1
        if d != self.prev: self.next = n + self.bit / 2
        elif self.next is not None and n >= self.next:
            self.next += self.bit; self.bits.append(int(d == self.last) if self.nrzi else d); self.last = d
        self.prev = d

    def decode(self):
        """All good frames in what was heard, without their CRC."""
        s, out = "".join(map(str, self.bits)), []
        for part in s.split("01111110"):
            if "111111" in part or not part: continue
            b = part.replace("111110", "11111")
            if len(b) % 8 or len(b) < 24: continue
            v = [int(b[i:i + 8][::-1], 2) for i in range(0, len(b), 8)]
            if crc_lsb(v[:-2], 0x8408) == v[-2:]: out.append(v[:-2])
        return out


class UsbDevice(UsbWire):
    """A device that answers on endpoint 0 the way chapter 8 and 9 of the USB 2.0 specification ask: it takes an address,
    gives its device descriptor in 8-byte packets and says NAK `naks` times before each new answer."""
    DESCRIPTOR = [18, 1, 0x10, 1, 0, 0, 0, 8, 0x34, 0x12, 0x78, 0x56, 0, 1, 0, 0, 0, 1]

    def __init__(self, dp, dm, bit, naks=0):
        super().__init__(dp, dm, bit)
        self.addr, self.fresh, self.naks, self.left = 0, None, naks, naks
        self.token, self.data, self.toggle, self.seen, self.acked = None, [], 1, 0, 0
        self.mine, self.at_, self.pending = 0, None, None

    def step(self, n, pads, drive):
        super().step(n, pads, drive)
        if len(self.packets) > self.seen:
            self.seen = len(self.packets)
            if self.mine: self.mine -= 1                          # it hears itself too
            else: self.heard(self.packets[-1], n)
        if self.pending and n >= self.pending[0]:
            self.mine += 1; self.send(self.pending[1]); self.pending = None

    def answer(self, n, packet): self.pending = (n + 3 * self.bit, packet)

    def heard(self, p, n):
        if p[0] in (0x2D, 0x69, 0xE1):
            self.token = p if p == usb_token(p[0], self.addr, 0) else None
            if self.token and p[0] == 0x69:
                if self.left: self.left -= 1; self.answer(n, [0x5A])
                else:
                    body = self.data[:8]
                    self.answer(n, [0x4B if self.toggle else 0xC3, *body, *crc_lsb(body, 0xA001)])
        elif self.token and p[0] in (0xC3, 0x4B) and self.token[0] != 0x69:
            if crc_lsb(p[1:-2], 0xA001) != p[-2:]: self.errors.append("crc"); return
            if self.token[0] == 0x2D: self.setup(p[1:-2])
            self.answer(n, [0xD2]); self.token = None
        elif p[0] == 0xD2 and self.token and self.token[0] == 0x69:
            self.acked += 1; self.data = self.data[8:]; self.toggle ^= 1; self.left = self.naks
            if self.fresh is not None: self.addr, self.fresh = self.fresh, None
            self.token = None

    def setup(self, s):
        self.toggle, self.data, self.left = 1, [], self.naks
        if s[1] == 6 and s[3] == 1: self.data = self.DESCRIPTOR[: s[6] | s[7] << 8]
        elif s[1] == 5: self.fresh = s[2]
