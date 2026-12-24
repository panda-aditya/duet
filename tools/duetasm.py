#!/usr/bin/env python3
"""Duet assembler. SPDX-License-Identifier: Apache-2.0

    python3 tools/duetasm.py fw/spi.duet            # listing
    python3 tools/duetasm.py fw/spi.duet -o spi.hex # one 16-bit word per line
    python3 tools/duetasm.py fw/spi_fast.duet -D MODE="cpol cpha" -D IDLE=1

`.def NAME text` gives $NAME a default that -D (or defs=) replaces.

An instruction is  op[.party] operands [+dN] [flags]   with party A, B or all.
See docs/isa.md.
"""
import argparse, re, sys

PARTY = {"A": 0, "B": 1, "all": 2}
REG = {r: i for i, r in enumerate("o sa sb c x y k t".split())}
DT = {"+0": 0, "+d1": 1, "+d2": 2, "+d3": 3}
SRC = {"o": 0, "last": 1, "f": 2, "x": 3}
CTL = {"nop": 0, "halt": 1, "anc": 2, "clr": 3, "fault": 4, "quit": 5}
ALU = {"mov": 0, "add": 1, "sub": 2, "and": 3, "xor": 4, "cmpb": 5, "cmp": 6, "crc": 7}
BR = {"jmp": 0, "bf": 1, "bnf": 2, "b1": 3, "b0": 4, "djnz": 5, "blast": 6, "bnlast": 7,
      "bnotA": 8, "bsa1": 9, "bsa0": 10, "bA": 11}


class AsmError(Exception):
    pass


def assemble(text, origin=0, defs=None):
    """Return (words, labels, listing)."""
    lines, labels, prog, given = {}, {}, [], dict(defs or {})
    sub = dict(given)
    for no, raw in enumerate(text.splitlines(), 1):
        s = raw.split(";")[0].strip()
        if s.startswith(".def "):
            _, name, *rest = s.split(None, 2)
            sub.setdefault(name, rest[0] if rest else "")
            continue
        try:
            s = re.sub(r"\$(\w+)", lambda m: sub[m[1]], s)
        except KeyError as e:
            raise AsmError(f"line {no}: ${e.args[0]} is not defined") from None
        while (m := re.match(r"(\w+):\s*", s)):
            if m[1] in labels:
                raise AsmError(f"line {no}: label {m[1]} defined twice")
            labels[m[1]] = origin + len(prog)
            s = s[m.end():]
        if not s:
            continue
        tok = s.replace(",", " ").split()
        if tok[0] == ".line":
            lines[tok[1]] = int(tok[2])
            continue
        prog.append((no, tok, raw.strip()))

    words, listing = [], []
    for no, tok, raw in prog:
        try:
            w = _encode(tok, lines, labels)
        except (KeyError, IndexError, ValueError) as e:
            raise AsmError(f"line {no}: {raw!r}: bad operand {e}") from None
        listing.append(f"{origin + len(words):03x}  {w:04x}  {raw}")
        words.append(w)
    if origin + len(words) > 1024:
        raise AsmError("program does not fit in 1024 words")
    return words, labels, listing


def _bit(s):
    if s not in ("0", "1"):
        raise ValueError(s)
    return int(s)


def _encode(tok, lines, labels):
    name, _, who = tok[0].partition(".")
    p = PARTY[who or "all"] << 10
    a = tok[1:]
    dt = 0
    for t in [t for t in a if t.startswith("+")]:
        dt = DT[t] << 6
        a.remove(t)
    flags = {t for t in a if t in ("lsb", "wired", "nb", "hi", "cpol", "cpha")}
    a = [t for t in a if t not in flags]

    def ln(s):
        return lines[s]

    if name in CTL:
        return CTL[name] << 4 | p
    if name == "edge":
        to = 0
        if len(a) > 2:
            to = {"to=d1": 1, "to=d2": 2, "to=d3": 3}[a[2]]
        return 1 << 12 | p | ln(a[0]) << 8 | dt | _bit(a[1]) << 5 | ("wired" in flags) << 4 | to << 2
    if name == "set":
        return 2 << 12 | p | ln(a[0]) << 8 | dt | _bit(a[1]) << 5
    if name == "rel":
        return 2 << 12 | p | ln(a[0]) << 8 | dt | 1 << 5 | 1 << 4
    if name == "put":
        src = SRC[a[1]] if len(a) > 1 else 0
        return 3 << 12 | p | ln(a[0]) << 8 | dt | ("lsb" in flags) << 5 | src << 3
    if name == "get":
        if who not in ("A", "B"):
            raise ValueError("get needs .A or .B")
        return 4 << 12 | p | ln(a[0]) << 8 | dt | ("lsb" in flags) << 5
    if name == "chk":
        return 5 << 12 | p | ln(a[0]) << 8 | dt | _bit(a[1]) << 5
    if name == "offer":                       # offer.A l1=v1 l2=v2|l2~
        l1, v1 = a[0].split("=")
        w = 6 << 12 | p | ln(l1) << 8 | _bit(v1) << 5
        if a[1].endswith("~"):
            return w | ln(a[1][:-1]) << 6 | 1 << 3
        l2, v2 = a[1].split("=")
        return w | ln(l2) << 6 | _bit(v2) << 4
    if name in ("stream", "burst"):           # stream.A clock a_data b_data +dN [cpol] [cpha] [lsb]
        if who not in ("A", "B"):
            raise ValueError(f"{name} needs .A or .B: the party that makes the clock")
        ck, da, db = (ln(x) for x in a)
        if name == "stream" and len({ck, da, db}) != 3:
            raise ValueError("stream needs three different lines; the fourth ends it")
        return ((8 if name == "stream" else 11) << 12 | ("cpha" in flags) << 11 | p | ck << 8 | dt
                | ("cpol" not in flags) << 5 | da << 3 | db << 1 | ("lsb" in flags))
    if name == "pull":
        return 7 << 12 | p | ("nb" in flags) << 7
    if name == "push":
        if who not in ("A", "B"):
            raise ValueError("push needs .A or .B")
        return 7 << 12 | p | 1 << 9 | ("hi" in flags) << 8
    if name in ALU:
        return 9 << 12 | p | ALU[name] << 7 | REG[a[0]] << 4 | REG[a[1]] << 1 | ("lsb" in flags)
    if name in ("ldi", "ldih"):
        imm = int(a[1], 0)
        if not 0 <= imm < 256:
            raise ValueError(a[1])
        return 10 << 12 | REG[a[0]] << 9 | (name == "ldih") << 8 | imm
    if name in BR:
        return 12 << 12 | BR[name] << 10 | labels[a[0]]
    raise KeyError(name)


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("source"); ap.add_argument("-o", "--output")
    ap.add_argument("--origin", type=lambda s: int(s, 0), default=0)
    ap.add_argument("-D", action="append", default=[], metavar="NAME=TEXT")
    ns = ap.parse_args()
    try:
        ws, _, lst = assemble(open(ns.source).read(), ns.origin, dict(d.split("=", 1) for d in ns.D))
    except AsmError as e:
        sys.exit(f"{ns.source}: {e}")
    if ns.output:
        open(ns.output, "w").write("".join(f"{w:04x}\n" for w in ws))
    print("\n".join(lst))
