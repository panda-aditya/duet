#!/bin/bash
# Kill a device at every STEP-th clock of its message, in many circumstances, with an understudy standing by, and count what came of it.
# usage: test/understudy_sweep.sh STEP [scene...]     JOBS=12 processes side by side; needs cocotb and Icarus on the PATH
# Scenes: test/understudy_sweep.py. Without any: all of them. STEP 61 takes about an hour in all with JOBS=11.
set -eu
here=$(cd "$(dirname "$0")/.." && pwd); export STEP=$1 JOBS=${JOBS:-12} PARTS=${PARTS:-8} FST=-none; shift
[ $# -gt 0 ] || set -- write read write_slow write_fast read_stretch ack_stretch ack_late silent_host refuses back_soon back_later back_read \
  c_read c_write c_regread c_other c_nobody c_read_stretch c_read_long c_ack_stretch c_slow \
  a_rest_low a_rest_high a_rest_too_long a_stop a_stop_alone m_reply m_slow m_fast
export work=$(mktemp -d); trap 'rm -rf "$work"' EXIT
mkdir "$work/base"; cp -r "$here/src" "$here/fw" "$here/tools" "$here/test" "$work/base/"; rm -rf "$work/base/test/"{sim_build,results.xml}
make -C "$work/base/test" COCOTB_TEST_MODULES=understudy_sweep COCOTB_TEST_FILTER='nothing$' > "$work/build.log" 2>&1 || true
one() {
  d=$work/$1.$2; cp -r "$work/base" "$d"
  SCENE=$1 PART=$2/$PARTS make -C "$d/test" COCOTB_TEST_MODULES=understudy_sweep COCOTB_TEST_FILTER='sweep\.sweep$' > "$work/$1.$2.log" 2>&1 || true
  grep -q "PASS=1 " "$work/$1.$2.log" || { echo "$1, part $2 broke off:"; grep "Error" "$work/$1.$2.log" | tail -3; }
  rm -rf "$d"
}
export -f one
for s in "$@"; do
  seq 0 $((PARTS - 1)) | xargs -P "$JOBS" -I{} bash -c "one $s {}"
  echo "== $s: $(cat "$work/$s".*.log | grep -c 'RES ') moments"
  # what the bus was doing | outcome | did the device pull a line low just then | LATE, OVF
  cat "$work/$s".*.log | grep -o 'RES .*' | sed 's/^RES [a-z_]* -\?[0-9]* //' | sort | uniq -c | sort -k3,3 -k1,1rn
done
