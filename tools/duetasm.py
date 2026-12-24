#!/usr/bin/env python3
"""Duet assembler. SPDX-License-Identifier: Apache-2.0

    python3 tools/duetasm.py fw/spi.duet            # listing
    python3 tools/duetasm.py fw/spi.duet -o spi.hex # one 16-bit word per line
    python3 tools/duetasm.py fw/spi_fast.duet -D MODE="cpol cpha" -D IDLE=1

`.def NAME text` gives $NAME a default that -D (or defs=) replaces.
`.macro name` ... `.end` makes `name` stand for those lines; labels ending in @ are its own each time.
`.apart` ... `.together` marks code that the parties run each in its own time, so that only the next
edge brings them back in step: the shared-branch check does not apply in between.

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


def assemble(text, origin=0, defs=None, shared=True):
    """Return (words, labels, listing). shared=False skips check_shared."""
    lines, labels, prog, given = {}, {}, [], dict(defs or {})
    sub, apart, loose = dict(given), set(), False
    for no, raw in _expand(text):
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
        if tok[0] in (".apart", ".together"):
            loose = tok[0] == ".apart"
            continue
        if loose:
            apart.add(len(prog))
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
    for i, w in enumerate(words):
        if w >> 12 >= 12 and (w & 1023) - origin >= len(words):
            raise AsmError(f"line {prog[i][0]}: {prog[i][2]!r}: branches to the end, where there is no instruction")
    if shared:
        for i, why in check_shared(words, origin, apart):
            raise AsmError(f"line {prog[i][0]}: {prog[i][2]!r}: {why}")
    return words, labels, listing


def _expand(text):
    """Numbered source lines with macros put in place."""
    macros, name, uses = {}, None, 0

    def put(no, raw):
        nonlocal uses
        m = re.match(r"\s*((?:\w+:\s*)*)(\w+)\s*$", raw.split(";")[0])
        if not m or m[2] not in macros:
            yield no, raw
            return
        uses += 1
        mine = uses
        yield no, m[1]
        for line in macros[m[2]]:
            yield from put(no, re.sub(r"(\w+)@", rf"\1__{mine}", line))

    for no, raw in enumerate(text.splitlines(), 1):
        tok = raw.split(";")[0].split()
        if tok[:1] == [".macro"]:
            name, macros[tok[1]] = tok[1], []
        elif tok[:1] == [".end"]:
            name = None
        elif name:
            macros[name].append(raw)
        else:
            yield from put(no, raw)


PARTS = {"sa": {"sa0"}, "sb": {"sbl"}}         # bit 0 of sa and the low byte of sb are followed on their own


def check_shared(words, origin=0, apart=()):
    """Can the parties disagree about where they are in the program? Return [(index, reason)].

    Each value is shared (every party has the same one) or private. Three rules:
    1. A branch on a private value may send parties different ways, so all its paths must meet
       again before the next shared step: a timed instruction or a halt.
    2. A burst needs a shared bit count in c.
    3. T is private at the start, after anc, and after an edge with a timeout, until the next edge without
       one. Nothing may be sampled at an offset from it in between.
    4. After such a branch every party has to arrive at a shared step. A loop on the way must be one that
       ends: it counts down with djnz, or pulls bytes for the party that is in it.
    5. After an offer, F says which edge comes next, so the party that offers must make that very edge.
    None of them applies to the instructions in `apart`, but whatever those change is private after.
    """
    n, R = len(words), {i: r for r, i in REG.items()}

    def dec(i):
        w = words[i]
        return w >> 12, w >> 10 & 3, w >> 6 & 3

    def succ(i):
        w, op = words[i], words[i] >> 12
        if op == 0 and w >> 4 & 15 == CTL["halt"]:
            return []
        to = (w & 1023) - origin
        out = [i + 1] if op < 12 else [to] if w >> 10 & 15 == BR["jmp"] else [i + 1, to]
        return [j for j in out if 0 <= j < n]

    def step(i):                              # does this instruction take part in the shared timeline?
        op, _, dt = dec(i)
        if i in apart:
            return False
        return op in (1, 4, 5, 6, 8, 11) or (op == 0 and words[i] >> 7 & 1) or (op in (2, 3) and dt != 0) or (
            op == 0 and words[i] >> 4 & 15 == CTL["halt"])

    def after(i, priv):                       # the private values once instruction i is done
        w, (op, who, _) = words[i], dec(i)
        q, one = set(priv), who != PARTY["all"]
        if op == 0 and w >> 4 & 15 == CTL["anc"]:
            q.add("t")
        elif op == 0 and w >> 7 & 1:              # frame: all see the same bits, its end, and make the same crc of them
            q -= {"t", "f", "b"}
            (q.add if "sbl" in priv else q.discard)("sb")     # its old low byte moves up
            q.discard("sbl")
            (q.add if "sa" in priv else q.discard)("sa0")     # sa keeps old bits if the frame was short
            (q.add if "y" in priv else q.discard)("x")
            q.add("o")
        elif op == 1:
            # the party that makes the edge knows nothing of a timeout, and carries on in its own time
            q = q | {"t", "f"} if w >> 2 & 3 else q - {"t"}
        elif op == 4:
            q.discard("b")                    # one shared bit does not make the rest of a word shared
            if who == PARTY["B"] and w >> 5 & 1 and "sb" in priv:
                q.add("sbl")
            if who == PARTY["A"]:             # sa0 is bit 0 of sa, all that bsa1 and bsa0 look at
                (q.add if w >> 5 & 1 and "sa" in priv else q.discard)("sa0")
        elif op in (5, 6):
            q.discard("f")
        elif op == 8:
            q.discard("f")                    # it may have been empty, or left half of a register alone
            if w & 1 and "sa" in priv:        # lsb first, bit 0 is an old bit 8
                q.add("sa0")
            if w & 1 and "sb" in priv:
                q.add("sbl")
            q.add("o")                        # the parties shift their own; a monitor doesn't
        elif op == 11:
            q.discard("b")
            q.add("o")
            (q.add if w & 1 and "sa" in priv else q.discard)("sa0")
            if w & 1 and "sb" in priv:
                q.add("sbl")
        elif op == 7 and not w >> 9 & 1:
            q |= {"o", "f"} if w >> 7 & 1 else {"o"}      # nb tells the party that pulled if it got anything
        elif op == 9:
            fn, rd, rs = w >> 7 & 7, R[w >> 4 & 7], R[w >> 1 & 7]
            dep = {rs} | (set() if fn == ALU["mov"] else {rd}) | ({"b"} if fn == ALU["crc"] else set())
            if fn == ALU["cmpb"]:
                dep = {"sbl" if r == "sb" else r for r in dep}
            dst = "f" if fn in (ALU["cmp"], ALU["cmpb"]) else rd
            for d in {dst} | PARTS.get(dst, set()):
                (q.add if one or dep & priv else q.discard)(d)
        elif op == 10:
            rd = R[w >> 9 & 7]
            if not w >> 8 & 1:
                q -= {rd} | PARTS.get(rd, set())
        elif op == 3 and not w >> 3 & 3:
            q.add("o")
        return q

    def writes(i):
        w, op = words[i], words[i] >> 12
        if op == 9 and w >> 7 & 7 in (ALU["cmp"], ALU["cmpb"]):
            return {"f"}
        if op in (9, 10):
            rd = R[(w >> 4 if op == 9 else w >> 9) & 7]
            return {rd} | PARTS.get(rd, set())
        if op == 0 and w >> 7 & 1:
            return {"o", "sa", "sa0", "sb", "sbl", "x", "b", "f"}
        if op == 7:
            return set() if w >> 9 & 1 else {"o", "f"}
        if op == 3:
            return set() if w >> 3 & 3 else {"o"}
        if op in (4, 8, 11):
            return {"sa", "sb", "sa0", "sbl", "b"} | (set() if op == 4 else {"o", "f"})
        return {"c"} if op >= 12 and w >> 10 & 15 == BR["djnz"] else set()

    def reach(starts, stop=None):             # untimed walk: (nodes passed, shared steps met)
        seen, met, todo = set(), set(), [s for s in starts if s != stop]
        while todo:
            i = todo.pop()
            if i in seen or i in met:
                continue
            if step(i):
                met.add(i)
            else:
                seen.add(i)
                todo += [j for j in succ(i) if j != stop]
        return seen, met

    def moves(i, me):                         # where party me goes from i: A, B, monitor (M), or A or B that quit
        w, op = words[i], words[i] >> 12
        name = {v: k for k, v in BR.items()}.get(w >> 10 & 15) if op >= 12 else None
        out = succ(i)
        if name in ("bA", "bnotA"):
            to, on = (w & 1023) - origin, i + 1
            out = [j for j in [to if (me == "A") == (name == "bA") else on] if 0 <= j < n]
        them = [me]
        if op == 0 and w >> 4 & 15 in (CTL["quit"], CTL["clr"]) and me != "M":
            if (w >> 10 & 3) in (2, "AB".index(me[0])):
                them = [me[0]] if w >> 4 & 15 == CTL["clr"] else [me[0], me[0] + "-"]
        return [(j, p) for j in out for p in them]

    here, todo = set(), [(0, p) for p in "ABM"] if n else []      # which parties can be at which instruction
    while todo:
        at = todo.pop()
        if at not in here:
            here.add(at)
            todo += moves(*at)

    def stuck(i):                             # after a private branch, can a party go round for ever? (rule 4)
        succs, todo = {}, [at for at in here if at[0] == i]
        while todo:
            at = todo.pop()
            if at not in succs:
                succs[at] = [] if step(at[0]) else moves(*at)
                todo += succs[at]
        good = {at for at in succs if step(at[0])}            # those that can arrive
        while more := {at for at, js in succs.items() if at not in good and good & set(js)}:
            good |= more
        if len(good) < len(succs):
            return True

        def ends(j, me):                      # an instruction that no loop passes for ever
            w, op = words[j], words[j] >> 12
            return j in apart or (op == 7 and not w >> 9 & 1 and "AB"[w >> 10 & 1] == me) or (
                op >= 12 and w >> 10 & 15 == BR["djnz"])
        left = {at: [k for k in js if not ends(*k)] for at, js in succs.items() if not ends(*at)}
        while free := [at for at, js in left.items() if not any(k in left for k in js)]:
            for at in free:
                del left[at]
        if left:
            return True
        # djnz ends a loop only if nothing in the loop sets c again
        for at in succs:
            if words[at[0]] >> 12 >= 12 and words[at[0]] >> 10 & 15 == BR["djnz"] and at[0] not in apart:
                def beyond(start, forward):
                    seen, todo = set(), [start]
                    while todo:
                        a = todo.pop()
                        for b in succs[a] if forward else [x for x in succs if a in succs[x]]:
                            if b not in seen:
                                seen.add(b)
                                todo.append(b)
                    return seen
                loop = beyond(at, True) & beyond(at, False)
                if any("c" in writes(j) and words[j] >> 12 < 12 for j, _ in loop):
                    return True
        return False

    def unkept(i):                            # offer i: does each value of F lead to the edge it stands for? (rule 5)
        w = words[i]
        who, l1, l2 = w >> 10 & 3, w >> 8 & 3, w >> 6 & 3
        for f in (0, 1):
            for b in (0, 1):
                line, v = (l1, w >> 5 & 1) if not f else (l2, 1 - b if w >> 3 & 1 else w >> 4 & 1)
                seen, todo = set(), [i + 1]
                while todo:
                    j = todo.pop()
                    if j in seen:
                        continue
                    seen.add(j)
                    if j >= n:
                        return True
                    x, op = words[j], words[j] >> 12
                    if step(j):
                        if op != 1 or x >> 10 & 3 != who or x >> 8 & 3 != line or x >> 5 & 1 != v:
                            return True
                        continue
                    if j in apart or "f" in writes(j) or op in (2, 3) and x >> 8 & 3 in (l1, l2):
                        return True
                    known = {BR["bf"]: f, BR["bnf"]: 1 - f, BR["b1"]: b, BR["b0"]: 1 - b}.get(x >> 10 & 15) if op >= 12 else None
                    nexts = succ(j) if known is None else [(x & 1023) - origin if known else j + 1]
                    if not nexts:
                        return True
                    todo += nexts
        return False

    def private(i, priv):
        w = words[i]
        name = {v: k for k, v in BR.items()}.get(w >> 10 & 15)
        need = {"bf": "f", "bnf": "f", "b1": "b", "b0": "b", "djnz": "c", "bsa1": "sa0", "bsa0": "sa0"}
        return name in ("blast", "bnlast", "bA", "bnotA") or need.get(name) in priv

    # Unknown at the start: whatever the last program left there. F is cleared. The host gives every
    # party the same offsets, and the same k if the program uses it for more than one party's business.
    state, extra, bad = {0: set(REG) - {"k"} | {"b", "sa0", "sbl"}}, {}, {}
    todo = [0] if n else []
    while todo:
        i = todo.pop()
        priv = state[i] | extra.get(i, set())
        op = words[i] >> 12
        if i in apart:
            for j in succ(i):
                out = priv | writes(i) | {"t", "f", "b"}
                if j not in state or not out <= state[j]:
                    state[j] = state.get(j, set()) | out
                    todo.append(j)
            continue
        if op == 11 and "c" in priv:
            bad[i] = "the bit count in c is private to one party"
        if (op in (8, 11) or op in (4, 5) and words[i] >> 6 & 3) and "t" in priv:
            bad[i] = "samples at a T that is private (from the start, anc or a timeout): an edge must come first"
        if op == 0 and words[i] >> 7 & 1 and words[i] & 1 and "t" in priv:
            bad[i] = "a timeout from a T that is private: the parties would not give up together"
        if op == 6 and unkept(i):
            bad[i] = "an offer has to be followed by the edge that F stands for: the first for 0, the second for 1"
        if op >= 12 and private(i, priv):
            seen, met = reach(succ(i))
            if any(not reach([j])[1] for j in seen) or stuck(i):
                bad[i] = "tests something only one party knows, and may send it where no shared step follows"
            elif len(met) > 1:
                where = ", ".join(f"{origin + m:#05x}" for m in sorted(met))
                bad[i] = f"tests something only one party knows, but leads to different shared steps ({where})"
            elif met:
                # the first instruction that every path passes: from there on all run the same code
                end, seq, todo2 = min(met), [], list(succ(i))
                while todo2:
                    j = todo2.pop(0)
                    if j not in seq:
                        seq.append(j)
                        todo2 += [] if step(j) else succ(j)
                join = next(j for j in seq if j == end or end not in reach(succ(i), j)[1])
                lost = set().union(*(writes(j) for j in reach(succ(i), join)[0]))
                if not lost <= extra.get(join, set()):
                    extra[join] = extra.get(join, set()) | lost
                    if join in state:
                        todo.append(join)
        out = after(i, priv)
        for j in succ(i):
            if j not in state or not out <= state[j]:
                state[j] = state.get(j, set()) | out
                todo.append(j)
    return sorted(bad.items())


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
    flags = {t for t in a if t in ("lsb", "wired", "nb", "hi", "cpol", "cpha")
             or name == "frame" and t in ("msg", "nrzi", "pair", "flag", "quiet", "to")}
    a = [t for t in a if t not in flags]

    def ln(s):
        return lines[s]

    if name in ("edge", "set", "put", "offer", "pull") and who not in ("A", "B"):
        raise ValueError(f"{name} needs .A or .B: the party that does it")
    if name in CTL:
        return CTL[name] << 4 | p
    if name == "frame":                       # frame.A line +d2|+d3 [msg] [nb] [nrzi] [pair [quiet]] [flag] [to]
        if who not in ("A", "B"):
            raise ValueError("frame needs .A or .B: the party that sends it")
        if dt >> 6 not in (2, 3):
            raise ValueError("frame needs +d2 or +d3: the length of a bit")
        if not flags & {"pair", "flag"}:
            raise ValueError("frame needs pair or flag: something has to mark its end")
        if {"pair", "flag"} <= flags or "quiet" in flags and "pair" not in flags:
            raise ValueError("pair or flag, not both, and quiet only with pair")
        if "flag" in flags and ("msg" not in flags or "nb" in flags):
            raise ValueError("a frame between flags needs msg, and no nb: without a byte it would have no end")
        return (p | ln(a[0]) << 8 | 1 << 7 | (dt >> 6 & 1) << 6 | ("msg" in flags) << 5 | ("nrzi" in flags) << 4
                | ("pair" in flags) << 3 | bool(flags & {"flag", "quiet"}) << 2 | ("nb" in flags) << 1 | ("to" in flags))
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
