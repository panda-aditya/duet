#!/bin/bash
# Do the proofs notice bugs? Plant one bug at a time in a copy of the RTL: each must make its proof fail.
# Needs sby and verilator on the PATH. Usage: formal/mutants.sh [jobs] [only names matching this]        SPDX-License-Identifier: Apache-2.0
export ROOT=$(cd "$(dirname "$0")/.." && pwd) OUT=${OUT:-$(mktemp -d)}
one() {
  IFS='|' read -r name file from to proof task narrow <<< "$1"
  d=$OUT/$name; mkdir -p "$d/formal"; cp -r "$ROOT/src" "$d/"; cp "$ROOT"/formal/*.s[vb]* "$d/formal/"
  F="$from" T="$to" python3 - "$d/src/$file" <<'PY' || { echo "BROKEN   $name: its text is not in $file exactly once"; exit 0; }
import os, sys
p = sys.argv[1]; s = open(p, newline="").read(); f, t = (os.environ[k].replace("\\n", "\n") for k in "FT")
if s.count(f) != 1: sys.exit(1)
open(p, "w", newline="").write(s.replace(f, t))
PY
  if [ "$proof" = sim ]; then
    r=$(SRC=$d/src OUT=$d/sim ONLY=$task "$ROOT/formal/lockstep_sim.sh" 2 1 | tail -1)
    [[ $r == *" WRONG: "* ]] && echo "caught   $name  (simulation, $r)" || echo "MISSED   $name  (simulation, $r)"; exit 0
  fi
  # one counterexample is enough, so look in one corner of the starting states
  [ -n "$narrow" ] && sed -i "s/^.script.$/&\nverilog_defines $narrow/" "$d/formal/$proof.sby"
  cd "$d/formal" && timeout "${LIMIT:-300}" sby -f "$proof.sby" "$task" > log 2>&1
  why=$(grep -aoE 'failed assertion [^ ]+|Assert failed in [^ ]+: [^ ]+' log | head -1)
  if grep -aq 'DONE (FAIL' log; then echo "caught   $name  ($proof $task${why:+; $why})"
  else echo "MISSED   $name  ($proof $task: $(grep -ao 'DONE (.*' log || echo 'no answer in time'))"; fi
}
export -f one
[ -d "$OUT" ] || mkdir -p "$OUT"
list() { cat << 'LIST'
wrong_slot|duet_core.v|.x_en(live[1] && xslot == i)|.x_en(live[1] && (i == 0 ? xslot <= 1 : xslot == i))|isolation|bmc
shared_flags|duet_core.v|.clr_flags(clr_we && sel)|.clr_flags(clr_we)|isolation|bmc
shared_queue|duet_core.v|.push(tx_we && sel)|.push(tx_we)|isolation|bmc
missed_edge_silent|duet_thread.v|if (missed) late <= 1'b1;\n          end else if (tmo)|end else if (tmo)|lockstep|edge_a|-DCASE_T=38 -DCASE_AT=0
edge_keeps_planned_time|duet_thread.v|if (chk) begin t <= now; old|if (1'b0) begin t <= now; old|lockstep|edge_a|-DCASE_T=30 -DCASE_AT=2
late_sample_silent|duet_thread.v|(fresh && d_nowl != 0)|(fresh && 1'b0)|sim|get
input_delay_forgotten|duet_thread.v|K_WAIT: if (hit1) begin\n            t <= nowl;|K_WAIT: if (hit1) begin t <= now;|lockstep|edge_a|-DCASE_T=41 -DCASE_AT=0
observer_skips_offset|duet_thread.v|t <= t_next; v <= put_bit;|t <= acts ? t_next : t; v <= put_bit;|lockstep|put_a
monitor_drives|duet_thread.v|t <= t_next; rel <= ir[4];\n            if (mine)|t <= t_next; rel <= ir[4]; if (mine + role[1])|lockstep|set_a
burst_starts_late_silent|duet_thread.v|if (!bclk && lck == blead) late <= 1'b1;|if (1'b0) late <= 1'b1;|sim|burst
burst_forgets_input_delay|duet_thread.v|t <= bclk ? now : nowl; tgt|t <= now; tgt|sim|burst
offer_missed_silent|duet_thread.v|t <= nowl; busy <= 1'b0; old <= 1'b0; synced <= 1'b1; f <= !hit1;\n            if (missed) late <= 1'b1;|t <= nowl; busy <= 1'b0; old <= 1'b0; synced <= 1'b1; f <= !hit1;|sim|offer
wrong_level|duet_thread.v|drv_val[ln] <= v;|drv_val[ln] <= !v;|sim|set
samples_a_clock_late|duet_thread.v|d_nowl = nowl - tgt;|d_nowl = nowl - tgt - 16'd1;|sim|get
always_late|duet_thread.v|(fresh && d_now != 0)|1'b1|sim|set
sample_always_late|duet_thread.v|(fresh && d_nowl != 0)|1'b1|sim|chk
drives_a_clock_late|duet_thread.v|K_DRIVE: if (due) begin|K_DRIVE: if (due && d_now != 0) begin|sim|set
put_x_inverted|duet_thread.v|default: put_bit = x[0];|default: put_bit = !x[0];|sim|put
put_keeps_its_bit|duet_thread.v|if (ir[4:3] == 0) o <= ir[5]|if (1'b0) o <= ir[5]|sim|put
shift_loses_a_bit|duet_thread.v|else      sa <= lsb ? {l1, sa[15:1]}|else      sa <= lsb ? {l1, 1'b0, sa[14:1]}|sim|get
bit_register_wrong|duet_thread.v|b <= l1;|b <= !l1;|sim|get
monitor_drives_for_all|duet_thread.v|mine  = acts && talks;|mine  = acts;|sim|set
offer_waits_twice|duet_thread.v|end else if (synced) synced <= 1'b0;|end else if (1'b0) synced <= 1'b0;|sim|offer
frame_sampled_late|duet_thread.v|cph <= ctrans ? chalf :|cph <= ctrans ? bdt[14:0] - 15'd1 :|sim|frame
frame_keeps_stuffed_bit|duet_thread.v|end else if (rones >= clim) begin|end else if (rones >= clim && rbit) begin|sim|frame
frame_stuffs_too_late|duet_thread.v|clim   = cflag ? 3'd5 : 3'd6;|clim   = 3'd6;|sim|frame
frame_end_forgets_input_delay|duet_thread.v|cdone <= 1'b1; t <= nowl; old <= 1'b0; f <= b |cdone <= 1'b1; t <= now; old <= 1'b0; f <= b |sim|frame
frame_joins_sync_wrongly|duet_thread.v|if (ctrans && chunt && !cflag) cprev <= clast;|;|sim|frame
frame_monitor_drives|duet_thread.v|csend <= mine;|csend <= mine + role[1];|sim|frame
frame_loses_its_last_bit|duet_thread.v|chn[0] && rn == 3'd7|1'b0|sim|frame
frame_crc_takes_in_the_pid|duet_thread.v|rn <= rn + 3'd1;\n        if (cany|rn <= rn + 3'd1;\n        if (1'b1 + cany|sim|frame
frame_first_byte_unmarked|duet_thread.v|cpfirst <= !cany;|cpfirst <= 1'b0;|sim|frame
LIST
}
# Only a counterexample or a wrong simulation counts as caught.
list | grep -E "^[^|]*(${2:-.})" > "$OUT/list"
xargs -P"${1:-2}" -d '\n' -I{} bash -c 'one "$1"' _ {} < "$OUT/list" | tee "$OUT/results"
n=$(grep -c '^caught' "$OUT/results"); all=$(wc -l < "$OUT/list")
echo "$n of $all planted bugs caught; copies and logs: $OUT"; [ "$n" = "$all" ] && [ "$all" -gt 0 ]
