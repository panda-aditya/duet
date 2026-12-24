#!/bin/bash
# lockstep.sv by exhaustive simulation over all start times. Needs verilator and g++.
# Usage: formal/lockstep_sim.sh [jobs] [repetitions with new random data]    SPDX-License-Identifier: Apache-2.0
# Set SRC to check another copy of the RTL.
here=$(cd "$(dirname "$0")" && pwd); export J=${1:-4} R=${2:-4} SRC=${SRC:-$here/../src} OUT=${OUT:-$(mktemp -d)}; mkdir -p "$OUT"
one() {
  read -r name step op done_by reps <<< "$1"
  D="-DSTEP=$step -DOP=$op -DDONE_BY=$done_by -DHALF=3"
  verilator --cc --exe --build -O3 -Wno-fatal -Wno-lint -DSIM -DFORMAL -DDUET_F_THREAD=365 $D -CFLAGS "-O2 $D" \
    --Mdir "$OUT/$name" --top-module lockstep -o sim "$2/lockstep.sv" "$SRC/duet_thread.v" "$2/lockstep_sim.cpp" \
    > "$OUT/$name.log" 2>&1 || { echo "$name: does not build, see $OUT/$name.log"; return 1; }
  for k in $(seq 0 $((J - 1))); do "$OUT/$name/sim" $((reps * R)) 1 $k $J > "$OUT/$name.$k" & done; wait
  cat "$OUT/$name".[0-9]* | grep BAD | head -3
  cat "$OUT/$name".[0-9]* | awk -v n="$name" -v j="$J" '/^runs/ {r+=$2; i+=$4; b+=$6; k++}
    END {printf "%-6s %s: %d runs, %d of them without LATE, %d wrong\n", n, k != j ? "INCOMPLETE" : b ? "WRONG" : i ? "ok" : "NEVER IN TIME", r, i, b}'
}
rc=0
while read -r line; do case " ${ONLY:-edge set put get chk offer burst frame} " in *" ${line%% *} "*)
  out=$(one "$line" "$here"); echo "$out"; [[ $out != *" ok: "* ]] && rc=1;; esac
done << 'LIST'
edge 1 1 33 2
set 1 2 33 2
put 1 3 33 2
get 1 4 33 4
chk 1 5 33 4
offer 2 0 57 8
burst 3 0 71 1
frame 4 0 235 2
LIST
exit $rc
