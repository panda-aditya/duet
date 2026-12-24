#!/usr/bin/env python3
"""Tests of the assembler's shared-branch check. SPDX-License-Identifier: Apache-2.0

    python3 tools/test_duetasm.py
"""
import pathlib, unittest
from duetasm import AsmError, assemble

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

    def test_private_branches(self):
        # only the sender knows which byte is its last, so the others would take the wrong path
        for br in ("blast", "bnlast", "bA", "bnotA"):
            self.bad(f"s: edge.A ck 1 +d1\n {br} s\n edge.A ck 0 +d1\n jmp s", "only one party")
        self.bad("s: edge.A ck 1 +d1\n cmp.B x y\n bf s\n edge.A ck 0 +d1\n jmp s", "only one party")
        self.bad("s: mov.B c o\n edge.A ck 1 +d1\n e: djnz s\n edge.A ck 0 +d1\n jmp s", "only one party")

    def test_paths_that_meet_again(self):
        self.ok("s: edge.A ck 1 +d1\n blast e\n pull.A\n e: edge.A ck 0 +d1\n jmp s")
        self.ok("s: edge.A ck 1 +d1\n l: blast e\n pull.A\n jmp l\n e: edge.A ck 0 +d1\n jmp s")

    def test_shared_values(self):
        self.ok("s: edge.A ck 1 +d1\n get.A d\n edge.A ck 0 +d1\n b1 s\n edge.A ck 1 +d1\n jmp s")
        self.ok("s: chk d 0 +d1\n bf s\n edge.A ck 0 +d1\n jmp s")
        self.ok("ldi c 8\n s: edge.A ck 1 +d1\n edge.A ck 0 +d1\n djnz s\n halt")

    def test_private_after_a_detour(self):
        # c is set on one of two private paths: a loop on it no longer runs equally often
        self.bad("ldi c 8\n s: bA l\n ldi c 4\n l: edge.A ck 1 +d1\n edge.A ck 0 +d1\n djnz l\n edge.A d 0 +d1\n edge.A d 1 +d1\n jmp s",
                 "only one party")
        # but not if every path then sets it
        self.ok("s: bA m\n ldi c 4\n m: ldi c 8\n l: edge.A ck 1 +d1\n edge.A ck 0 +d1\n djnz l\n edge.A d 0 +d1\n edge.A d 1 +d1\n jmp s")

    def test_burst_count_and_private_time(self):
        self.bad("mov.A c o\n s: edge.A ck 1 +d1\n burst.A ck d d +d1\n jmp s", "bit count")
        self.bad("s: anc.A\n get.A d +d1\n edge.A ck 1 +d1\n jmp s", "private since anc")
        self.ok("s: anc.A\n edge.A ck 1 +d1\n get.A d +d1\n edge.A ck 0 +d1\n jmp s")


if __name__ == "__main__":
    unittest.main()
