#!/bin/bash
# All system tests on the gates of a finished layout, side by side. In one process they would take a day.
# Usage: test/gates.sh NETLIST PDK_ROOT [jobs] [only names matching this]        SPDX-License-Identifier: Apache-2.0
# NETLIST is tt_submission/*.v of the GDS build. PDK_ROOT holds ihp-sg13cmos5l/libs.ref from IHP-Open-PDK.
# Icarus 12 leaves the delayed_* nets of IHP's timing checks undriven, and every flop X. So the tests see a copy of the
# cell models without specify blocks, where those nets are the pins themselves. The netlist is untouched.
here=$(cd "$(dirname "$0")/.." && pwd); net=$(realpath "$1"); lib=$(realpath "$2")/ihp-sg13cmos5l/libs.ref
export OUT=${OUT:-$(mktemp -d)}; mkdir -p "$OUT/base" "$OUT/pdk/ihp-sg13cmos5l"; cp -r "$here"/{src,fw,tools,test} "$OUT/base/"
rm -rf "$OUT/base/test/sim_build"; cp "$net" "$OUT/base/test/gate_level_netlist.v"
for c in stdcell io; do mkdir -p "$OUT/pdk/ihp-sg13cmos5l/libs.ref/sg13cmos5l_$c/verilog"
  cp "$lib/sg13cmos5l_$c"/verilog/*.v "$OUT/pdk/ihp-sg13cmos5l/libs.ref/sg13cmos5l_$c/verilog/"; done
python3 - "$OUT/pdk/ihp-sg13cmos5l/libs.ref/sg13cmos5l_stdcell/verilog/sg13cmos5l_stdcell.v" << 'PY' || exit 1
import re, sys
s = open(sys.argv[1]).read()
s = re.sub(r"\bspecify\b.*?\bendspecify\b", "", s, flags=re.S)
s = re.sub(r"^\s*wire\s+delayed_[^;]*;\s*$", "", s, flags=re.M)
open(sys.argv[1], "w").write(re.sub(r"\bdelayed_(\w+)", r"\1", s))
PY
one() {
  d=$OUT/$1; cp -r "$OUT/base" "$d"; s=$SECONDS
  make -C "$d/test" GATES=yes PDK_ROOT="$OUT/pdk" COCOTB_TEST_FILTER="\\.$1\$" > "$d.log" 2>&1
  if grep -q "TESTS=1 PASS=1 " "$d.log"; then r=PASS; elif grep -q "TESTS=1 PASS=0 FAIL=0 SKIP=1" "$d.log"; then r=SKIP; else r=FAIL; fi
  echo "$r $1 $((SECONDS - s)) s"
}
export -f one
grep -A1 '^@cocotb.test' "$here/test/test.py" | sed -n 's/^async def \([a-z0-9_]*\).*/\1/p' | grep -E "${4:-.}" > "$OUT/list"
xargs -P"${3:-4}" -I{} bash -c 'one {}' < "$OUT/list" | tee "$OUT/results"
echo "$(grep -c ^PASS "$OUT/results") passed, $(grep -c ^SKIP "$OUT/results") need the RTL, $(grep -vcE '^(PASS|SKIP)' "$OUT/results") failed, of $(wc -l < "$OUT/list"); logs: $OUT"
! grep -qvE '^(PASS|SKIP)' "$OUT/results" && [ "$(wc -l < "$OUT/results")" = "$(wc -l < "$OUT/list")" ]
