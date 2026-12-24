#!/bin/bash
# One step of lockstep.sv as 53 separate proofs, one per value of T, side by side. Needs sby on the PATH.
# Usage: formal/cases.sh edge|get|chk|set|put [jobs]        SPDX-License-Identifier: Apache-2.0
export ROOT=$(cd "$(dirname "$0")/.." && pwd) OUT=${OUT:-$(mktemp -d)} STEP=${1:-edge}
one() {
  d=$OUT/$STEP.$1; mkdir -p "$d/formal"; cp -r "$ROOT/src" "$d/"; cp "$ROOT"/formal/lockstep.s* "$d/formal/"
  sed -i "s/^.script.$/&\nverilog_defines -DCASE_T=$1/" "$d/formal/lockstep.sby"
  cd "$d/formal" && sby -f lockstep.sby "${STEP}_a" > log 2>&1
  echo "$STEP T=$(($1 - 40)): $(grep -ao 'DONE (.*' log || echo 'no answer')"
}
export -f one
seq 0 52 | xargs -P"${2:-4}" -I{} bash -c 'one {}' | tee "$OUT/$STEP.txt" | grep -v PASS
n=$(grep -c PASS "$OUT/$STEP.txt"); echo "$STEP: $n of 53 cases proved"; [ "$n" = 53 ]
