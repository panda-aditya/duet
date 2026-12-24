#!/usr/bin/env python3
"""Tests of the assembler's shared-branch check. SPDX-License-Identifier: Apache-2.0

    python3 tools/test_duetasm.py
"""
import pathlib, unittest
from duetasm import AsmError, assemble
from duethost import hdlc_message, usb_data, usb_token

FW = pathlib.Path(__file__).parent.parent / "fw"
LINES = ".line ck 0\n.line d 1\n"


class Shared(unittest.TestCase):
    def ok(self, text):
        assemble(LINES + text)

    def bad(self, text, why):
        with self.assertRaisesRegex(AsmError, why):
            assemble(LINES + text)

    def test_firmware(self):
        for f in sorted(FW.glob("*.duet")):
            with self.subTest(f.name):
                assemble(f.read_text())

    def test_macro(self):
        text = ".macro tick\nw@: chk d 1 +d1 ; wait\n bf w@\n.end\n edge.A ck 1\ntwo: tick\n tick\n jmp two\n"
        self.assertEqual(assemble(LINES + text)[0], assemble(LINES + """ edge.A ck 1
            two: a: chk d 1 +d1\n bf a\n b: chk d 1 +d1\n bf b\n jmp two""")[0])

    def test_apart(self):
        # each party looks for an idle line in its own time, then the edge brings them together
        idle = "s: pull.A\n anc.A\n{}w: chk d 1 +d1\n bf w\n{} edge.A ck 1\n get.A d\n b1 s\n edge.A ck 0\n jmp s"
        self.bad(idle.format("", ""), "T that is private")
        self.ok(idle.format(".apart\n", ".together\n"))
        self.bad("s: edge.A ck 1\n.apart\n ldi c 3\n chk d 1\n.together\n edge.A ck 0\nl: get.A d +d1\n djnz l\n jmp s",
                 "only one party")

    def test_private_branches(self):
        # only the sender knows which byte is its last, so the others would take the wrong path
        for br in ("blast", "bnlast", "bA", "bnotA"):
            self.bad(f"s: edge.A ck 1 +d1\n {br} s\n edge.A ck 0 +d1\n jmp s", "only one party")
        self.bad("s: edge.A ck 1 +d1\n cmp.B x y\n bf s\n edge.A ck 0 +d1\n jmp s", "only one party")
        self.bad("s: mov.B c o\n edge.A ck 1 +d1\n e: djnz s\n edge.A ck 0 +d1\n jmp s", "only one party")

    def test_paths_that_meet_again(self):
        self.ok("s: edge.A ck 1 +d1\n blast e\n pull.A\n e: edge.A ck 0 +d1\n jmp s")
        self.ok("s: edge.A ck 1 +d1\n bnotA e\n l: blast e\n pull.A\n jmp l\n e: edge.A ck 0 +d1\n jmp s")

    def test_shared_values(self):
        self.ok("s: edge.A ck 1 +d1\n get.A d\n edge.A ck 0 +d1\n b1 s\n edge.A ck 1 +d1\n jmp s")
        self.ok("edge.A ck 1\n s: chk d 0 +d1\n bf s\n edge.A ck 0 +d1\n jmp s")
        self.ok("ldi c 8\n s: edge.A ck 1 +d1\n edge.A ck 0 +d1\n djnz s\n halt")

    def test_private_after_a_detour(self):
        # c is set on one of two private paths: a loop on it no longer runs equally often
        self.bad("ldi c 8\n s: bA l\n ldi c 4\n l: edge.A ck 1 +d1\n edge.A ck 0 +d1\n djnz l\n edge.A d 0 +d1\n edge.A d 1 +d1\n jmp s",
                 "only one party")
        # but not if every path then sets it
        self.ok("s: bA m\n ldi c 4\n m: ldi c 8\n l: edge.A ck 1 +d1\n edge.A ck 0 +d1\n djnz l\n edge.A d 0 +d1\n edge.A d 1 +d1\n jmp s")

    def test_burst_count_and_private_time(self):
        self.bad("mov.A c o\n s: edge.A ck 1 +d1\n burst.A ck d d +d1\n jmp s", "bit count")
        self.bad("s: anc.A\n get.A d +d1\n edge.A ck 1 +d1\n jmp s", "T that is private")
        self.ok("s: anc.A\n edge.A ck 1 +d1\n get.A d +d1\n edge.A ck 0 +d1\n jmp s")

    def test_who_drives(self):
        for op in ("edge d 1", "set d 1", "put d", "offer ck=1 d=1", "pull"):
            self.bad(op, "needs .A or .B")

    def test_burst_leaves_private_values(self):
        after = " ldi c 1\n edge.A ck 0\n {} ck d d +d1\n {}\n bf e\n edge.A d 1\n e: edge.A ck 0\n halt"
        for op, use in (("burst.A", "cmp o c"), ("stream.A", "cmp o c"), ("stream.A", "cmp sa c")):
            text = after.format(op, use) if op == "burst.A" else after.format(op, use).replace("ck d d", "ck d q")
            self.bad(".line q 2\n" + text, "only one party")

    def test_timeout_and_start_leave_time_private(self):
        self.bad("s: edge.A ck 1 +d1 to=d2\n get.A d +d3\n edge.A ck 0\n jmp s", "T that is private")
        self.ok("s: edge.A ck 1 +d1 to=d2\n edge.A ck 0\n get.A d +d3\n edge.A ck 0\n jmp s")
        self.bad("ldi k 5\n cmp t k\n bf e\n edge.A ck 1\n e: edge.A d 0\n halt", "only one party")

    def test_nobody_gets_lost(self):
        self.bad("bA spin\n halt\n spin: jmp spin", "no shared step")
        self.ok("s: edge.A ck 1\n bnotA e\n l: blast e\n pull.A\n jmp l\n e: edge.A ck 0\n jmp s")
        # B never pulls, so it never sees the last byte
        self.bad("s: edge.A ck 1\n l: blast e\n pull.A\n jmp l\n e: edge.A ck 0\n jmp s", "no shared step")
        self.bad("spin: bA spin\n halt", "no shared step")
        self.bad("s: edge.A ck 1\n l: pull.A\n bA l\n edge.A ck 0\n jmp s", "no shared step")
        self.bad("s: edge.A ck 1\n l: cmp.A x y\n bf l\n edge.A ck 0\n jmp s", "no shared step")
        self.ok("s: edge.A ck 1\n bnotA e\n ldi c 9\n l: djnz l\n e: edge.A ck 0\n ldi c 1\n jmp s")
        self.bad("s: edge.A ck 1\n bnotA e\n l: ldi c 9\n djnz l\n e: edge.A ck 0\n ldi c 1\n jmp s", "no shared step")
        self.bad("edge.A ck 1\n blast e\n halt\n e:", "no instruction")

    def test_offers_are_kept(self):
        self.ok("s: edge.A ck 0\n offer.A ck=1 d=0\n bf e\n edge.A ck 1 +d1\n jmp s\n e: edge.A d 0\n edge.A d 1\n jmp s")
        for f0, f1 in (("d 0", "ck 1"), ("ck 0", "d 0"), ("ck 1", "ck 1")):
            self.bad(f"offer.A ck=1 d=0\n bf e\n edge.A {f0} +d1\n halt\n e: edge.A {f1}\n halt", "edge that F stands for")
        self.bad("offer.A ck=1 d=0\n bf e\n edge.B ck 1 +d1\n halt\n e: edge.A d 0\n halt", "edge that F stands for")
        self.bad("offer.A ck=1 d=0\n halt", "edge that F stands for")
        changes = "s: edge.A ck 1\n get.A d\n offer.A ck=0 d~\n bf e\n edge.A ck 0\n jmp s\n e: b1 g\n edge.A d {}\n halt\n g: edge.A d {}\n halt"
        self.ok(changes.format(1, 0))
        self.bad(changes.format(0, 1), "edge that F stands for")

    def test_least_significant_bit_first(self):
        text = """.line q 2\n .line cs 3\n set.A ck 0\n ldi sa 0\n ldi x 128\n mov.A sa x\n pull.A\n edge.A cs 0\n get.A d +d2
            stream.A ck d q +d1 {}\n edge.A cs 1\n bsa1 e\n halt\n e: edge.A ck 1\n halt"""
        self.bad(text.format("lsb"), "only one party")

    def test_private_queue_data_leaves_apart(self):
        self.bad("ldi o 0\n ldi x 0\n.apart\n pull.A\n.together\n edge.A ck 1\n cmp o x\n bf e\n halt\n e: edge.A ck 0\n halt",
                 "only one party")

    def test_frames(self):
        self.ok("frame.A d +d2 pair nrzi msg\nw: chk d 1 +d1\nbf w\nset.A d 1\njmp w")       # everyone knows how the frame ended
        self.ok("s: frame.A d +d2 pair msg\nldi o 1\nmov x sb\nset.A d 1\njmp s")
        for bad in ("frame d +d2 pair", "frame.A d pair", "frame.A d +d1 pair", "frame.A d +d2", "frame.A d +d2 pair flag",
                    "frame.A d +d2 flag msg quiet", "frame.A d +d2 flag", "frame.A d +d2 flag msg nb"):
            with self.assertRaises(AsmError, msg=bad): assemble(LINES + bad + "\nw: jmp w")
        self.assertEqual(assemble(LINES + "edge.A ck 1\nframe.B d +d3 pair quiet nrzi msg nb to\nw: jmp w")[0][1], 0x05FF)

    def test_what_a_frame_leaves(self):
        pair = "frame.A d +d2 nrzi pair msg\n"
        for before, after in (("mov.A sb c", "cmp sb c"), ("mov.A sa c\nget.A d", "")):       # old bits move up, or down
            test = f"{after}\nbf w" if after else "bsa1 w"
            self.bad(f"{pair}ldi c 1\n{before}\n{pair}{test}\nset.A ck 1 +d1\nw: jmp w", "only one party")
        self.ok(f"{pair}ldi c 1\nmov.A sb c\n{pair}cmpb sb c\nbf w\nset.A ck 1 +d1\nw: jmp w")
        self.ok(f"{pair}ldi c 1\nmov.A sb c\n{pair}{pair}cmp sb c\nbf w\nset.A ck 1 +d1\nw: jmp w")
        self.bad(f"{pair}anc.A\nframe.A d +d2 nrzi pair to\nw: jmp w", "timeout from a T that is private")

    def test_nonblocking_pull_tells_only_its_party(self):
        self.bad("s: edge.A ck 1\n pull.A nb\n bf s\n edge.A ck 0\n jmp s", "only one party")


class HostWords(unittest.TestCase):
    def test_usb_and_hdlc(self):
        """Against packets and check values from the literature."""
        low = lambda words: bytes(w & 255 for w in words).hex()
        self.assertEqual(low(usb_token(0x2D, 0, 0)), "2d0010")
        self.assertEqual(low(usb_data(0, bytes.fromhex("8006000100004000"))), "c38006000100004000dd94")
        self.assertEqual(low(hdlc_message(b"123456789"))[-4:], "6e90")


if __name__ == "__main__":
    unittest.main()
