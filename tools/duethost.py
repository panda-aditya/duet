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


def message(data, end=LAST):
    return [b | (end if i == len(data) - 1 else 0) for i, b in enumerate(data)]
