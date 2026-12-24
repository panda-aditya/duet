// The claim of lockstep.sv, checked by simulation for every combination of start times, T, offsets and
// instruction variants within its bounds, with random data, lines and pin states. See lockstep_sim.sh.
// Usage: sim REPS SEED [SHARE OF]     SPDX-License-Identifier: Apache-2.0
#include "Vlockstep.h"
#include <cstdint>
#include <cstdio>
#include <cstdlib>

static uint64_t s;
static uint32_t rnd() { s ^= s << 13; s ^= s >> 7; s ^= s << 17; return uint32_t(s >> 16); }

int main(int argc, char **argv) {
  int reps = argc > 1 ? atoi(argv[1]) : 1, share = argc > 3 ? atoi(argv[3]) : 0, of = argc > 4 ? atoi(argv[4]) : 1;
  s = 0x9E3779B97F4A7C15ull * (2 * (argc > 2 ? atoi(argv[2]) : 1) + 1) + share;
  Vlockstep *d = new Vlockstep;
  uint64_t runs = 0, in_time = 0, bad = 0, illegal = 0;
  auto tick = [&] { d->clk = 0; d->eval(); d->clk = 1; d->eval(); };
  int variants = STEP == 4 ? 2 * 4 * 3 : STEP == 3 ? 8 * 3 * (7 - HALF) : STEP == 2 ? 2 * 2 * 7 : 3 * 7;
  for (int t = 0; t <= 52; t++) for (int at = 0; at < 512; at++) {
    if ((at & 7) && (at >> 3 & 7) && at >> 6) continue;                    // the first one starts at 0
    if ((t * 512 + at) % of != share) continue;
    for (int var = 0; var < variants; var++) for (int r = 0; r < reps; r++) {
      int ln = rnd() & 3, ln2 = (ln + 1 + rnd() % 3) & 3, off = 0, who, op, a1 = 0, a2 = 0, dv[3];
      for (int &x : dv) x = rnd() % 7;
      auto pick = [&](int want) { if (want) { off = 1 + rnd() % 3; dv[off - 1] = want; } };
      uint32_t pin = rnd() & 0xFFFFFF; int ends = rnd() & 7, c = rnd() & 0xFFFF, v = rnd() & 1;
      auto idle = [&](int party, int line, int level) {                    // line is free, and at `level`
        pin &= ~(0x10u << line) & ~(0x1000u << line);
        if (!level) pin = (pin | (party ? 0x1000u : 0x10u) << line) & ~((party ? 0x100u : 1u) << line);
      };
      if (STEP == 1) {
        op = OP; who = var % 3; pick(var / 3);
        if (who == 2 && (op == 1 || op == 4)) continue;
        a1 = who << 10 | ln << 8 | off << 6 | v << 5 | (op == 1 ? (rnd() & 1) << 4 : op == 5 ? 0 : (rnd() & 7) << 2);
        if (op == 1) idle(who, ln, !v);
      } else if (STEP == 2) {
        who = var & 1; int end = var >> 1 & 1, v2 = rnd() & 1; pick(var >> 2);
        ends = (ends & ~(1 << who)) | end << who;
        a1 = who << 10 | ln << 8 | ln2 << 6 | v << 5 | v2 << 4;
        a2 = who << 10 | (end ? ln2 : ln) << 8 | off << 6 | (end ? v2 : v) << 5 | (rnd() & 1) << 4;
        idle(who, ln, !v); idle(who, ln2, !v2);
      } else if (STEP == 4) {
        who = var & 1; int d3 = rnd() & 1; dv[1 + d3] = 4 + var / 8;
        a1 = who << 10 | ln << 8 | 1 << 7 | d3 << 6 | 1 << 5 | (var >> 1 & 1) << 4 | (var >> 2 & 1 ? 1 << 3 : 1 << 2);
        idle(who, ln, 1); idle(who, ln ^ 1, 1);
      } else {
        who = var >> 2 & 1; v = var >> 1 & 1; c = 1 + var / 8 % 3; pick(HALF + var / 24);
        a1 = (var & 1) << 11 | who << 10 | ln << 8 | off << 6 | v << 5 | ((ln + 1 + rnd() % 3) & 3) << 3
           | ((ln + 1 + rnd() % 3) & 3) << 1 | (rnd() & 1);
        idle(who, ln, !v);
      }
      d->arg1 = a1; d->arg2 = a2; d->i_d1 = dv[0]; d->i_d2 = dv[1]; d->i_d3 = dv[2]; d->i_t = t; d->at1 = at;
      d->gap = rnd() & 511; d->i_sa = rnd(); d->i_sb = rnd(); d->i_c = c; d->i_f = rnd() & 1; d->i_pin = pin;
      d->i_od = rnd() & 0xFFF; d->i_end = ends; d->ext = 15;
      d->i_o = uint64_t(rnd()) << 16 ^ rnd() ^ (rnd() & 1 ? 0xFFFFFFFFull >> (rnd() & 15) : 0); d->i_x = rnd() & 7; d->i_lst = rnd() & 7;
      d->restart = 1; tick(); d->restart = 0;
      bool world = STEP == 1 && (OP == 4 || OP == 5) && off;
      bool legal = true;
      for (int k = 0; k < DONE_BY; k++) { if (world && k) d->ext = rnd(); tick(); legal &= d->legal; }
      if (!legal) { illegal++; continue; }
      runs++; in_time += !d->was_late;
      if (d->bad && bad++ < 3)
        printf("BAD: T %d, starts %o, gaps %o, arg1 %03x, arg2 %03x, offsets %d %d %d, count %d, pins %06x\n",
               t - 40, at, unsigned(d->gap), a1, a2, dv[0], dv[1], dv[2], c, pin);
    }
  }
  printf("runs %llu in_time %llu bad %llu illegal %llu\n", (unsigned long long)runs, (unsigned long long)in_time,
         (unsigned long long)bad, (unsigned long long)illegal);
  return bad != 0 || in_time == 0;
}
