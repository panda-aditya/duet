"""Host-port words for Duet, independent of what moves the bits.
SPDX-License-Identifier: Apache-2.0"""
PROG, CFG, TX, RX, STATUS = range(5)
CTRL, PC, MAP, D1, D2, D3, K, Y = range(8)
A, B, MONITOR = 0, 1, 3
LAST, RESTART = 0x100, 0x300          # tags on the final byte of a message
RUN, BUSY, F, ENDED, MUTED, FAULT, LATE, OVF = (1 << i for i in range(8))


def header(write, space, thread=0, addr=0):
    return write << 15 | space << 12 | thread << 10 | addr


def ctrl(role, od=0, run=True):
    return od << 4 | role << 1 | int(run)


def pinmap(*lines):
    """Physical line for each logical line; unused ones go to 15 (an input)."""
    lines = list(lines) + [15] * (4 - len(lines))
    return sum(p << 4 * i for i, p in enumerate(lines))


def can_message(ident, data=(), remote=None):
    """A frame for fw/can.duet: an 11-bit identifier and up to 8 bytes, or a remote request for n bytes."""
    n = len(data) if remote is None else remote
    return message([ident >> 9 << 6, ident >> 1 & 255, (ident & 1) << 7 | (remote is not None) << 6 | n, *data])


def _crc16(data, poly):
    r = 0xFFFF
    for byte in data:
        r ^= byte
        for _ in range(8): r = r >> 1 ^ (poly if r & 1 else 0)
    r ^= 0xFFFF
    return [r & 255, r >> 8]


def usb_key(address, endpoint):
    """The last two bytes of a token: `k` of a device for fw/usb.duet, also written while it runs."""
    v, r = address | endpoint << 7, 0x1F
    for i in range(11): r = r >> 1 ^ (0x14 if (r ^ v >> i) & 1 else 0)
    return v | (r ^ 0x1F) << 11


def usb_token(pid, address, endpoint, chain=False):
    """SETUP 0x2d, OUT 0xe1, IN 0x69. `chain` one to the data message that follows it: neither goes out without the other."""
    k = usb_key(address, endpoint)
    return message([pid, k & 255, k >> 8], RESTART if chain else LAST)


def usb_data(toggle, data):
    return message([0x4B if toggle else 0xC3, *data, *_crc16(data, 0xA001)])


def hdlc_message(data):
    return message([*data, *_crc16(data, 0x8408)])


def message(data, end=LAST):
    return [b | (end if i == len(data) - 1 else 0) for i, b in enumerate(data)]
