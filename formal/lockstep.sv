// Lockstep: parties running the same program in different roles stay in step.
// SPDX-License-Identifier: Apache-2.0
//
// A, B and a monitor start a step with the same T and sampled data, and execute the same
// instruction, chosen freely, each at its own moment. When all three have finished it, either they
// agree again on T, on both sampled streams and on F, or one of them has raised LATE.
// So by induction over the steps of a program they agree for as long as nobody raises LATE. The step from
// here to whole programs is an argument, not a proof: it rests on the assembler's checks (shared branches,
// T shared before a sample) and leaves out timeouts, `stream` and queues, which only the tests cover.
// Agreeing is not enough, and neither is LATE as an excuse. From the start times alone the harness works out
// - which parties have come too late: these raise LATE, and no others (all steps);
// - what each party drives on every single clock: a change on the right line at the right clock, or none (1, 2);
// - T, F, both sampled streams, the bit register and `o` after the instruction (STEP 1).
// For the data of a burst it only asks for agreement: test/test.py compares that with models of real devices.
// STEP picks what is executed:
//   1  one of edge (OP 1), set/rel (2), put (3), get (4), chk (5); any party (set, put, chk: or all), line,
//      level and offset,
//      open drain or not
//   2  an offer followed by the edge that the offering party chose
//   3  a burst of 1 to 3 bits, half period of HALF to MAXD clocks
//   4  a frame with a message of two bytes, bits of 4 to MAXD clocks; by simulation only. All have to look within
//      8 bits of T, or 1 if it is framed by flags. They then agree on T, F, SA, SB and the CRC, and have
//      received what was sent.
// Each party starts at its own arbitrary moment. Once all are idle nothing changes any more, so the
// claim is checked once, at the end.
// Bounds: offsets up to MAXD clocks, T from 40 clocks ago to 12 ahead, start times within 8 clocks.
`default_nettype none
`ifndef STEP
`define STEP 1
`endif
`ifndef HALF
`define HALF 3
`endif
module lockstep #(parameter MAXD = 6) (
`ifdef SIM
    // lockstep_sim.cpp walks through these instead of leaving them free
    input wire         restart,
    input wire [11:0]  arg1, arg2,
    input wire [2:0]   i_d1, i_d2, i_d3,
    input wire [5:0]   i_t,
    input wire [15:0]  i_sa, i_sb, i_c,
    input wire         i_f,
    input wire [23:0]  i_pin,
    input wire [11:0]  i_od,
    input wire [2:0]   i_end, i_x, i_lst,
    input wire [47:0]  i_o,
    input wire [8:0]   at1, gap,
    input wire [3:0]   ext,
    output reg         legal,
    output wire        bad, was_late,
`endif
    input wire clk
);
`ifndef SIM
  wire restart = 1'b0;
  reg  legal;
  (* anyconst *) wire [11:0] arg1, arg2;
  (* anyconst *) wire [2:0]  i_d1, i_d2, i_d3;
  (* anyconst *) wire [5:0]  i_t;                              // T: 40 clocks ago .. 12 ahead
  (* anyconst *) wire [15:0] i_sa, i_sb, i_c;
  (* anyconst *) wire        i_f;
  (* anyconst *) wire [23:0] i_pin;                            // what each party drives: {oe, val} x3
  (* anyconst *) wire [11:0] i_od;                             // which lines each has open drain
  (* anyconst *) wire [2:0]  i_end;                            // only the offering party's own counts
  (* anyconst *) wire [2:0]  i_x, i_lst;                       // what put can send, private to each party
  (* anyconst *) wire [47:0] i_o;
  (* anyconst *) wire [8:0]  at1;      // when each party starts the first instruction
  (* anyconst *) wire [8:0]  gap;      // and how long after finishing it starts the second
  (* anyseq *)   wire [3:0]  ext;      // lines that the outside world holds high, clock by clock
  always @* assume (legal);
`endif

  reg [7:0]  cyc = 0;
  always @(posedge clk) if (restart) cyc <= 0; else if (!(&cyc)) cyc <= cyc + 1'b1;

  // ---- time and pins, as in duet_core ----
  // The first clock only loads the starting state; the parties run from cyc 1, when now is 1000.
  // Threads only ever use differences of times, so that number does not matter.
  wire        load = (cyc == 0);
  reg  [15:0] now = 16'd999, nowl = 16'd996;
  always @(posedge clk) if (restart) begin now <= 16'd999; nowl <= 16'd996; end
                       else begin now <= now + 16'd1; nowl <= nowl + 16'd1; end
  wire [15:0] d1 = {13'd0, i_d1}, d2 = {13'd0, i_d2}, d3 = {13'd0, i_d3}, t0 = 16'd960 + {10'd0, i_t};
  wire [3:0]  op  = (`STEP == 1) ? `OP : (`STEP == 2) ? 4'd6 : (`STEP == 4) ? 4'd0 : 4'd11;
  wire [15:0] ir1 = {op, arg1}, ir2 = {4'd1, arg2};
  wire [3:0]  oe0, oe1, oe2, val0, val1, val2;
  // Pulled up. While the parties only sample, a device outside may do anything to the lines.
  wire        world = (`STEP == 1) && (op == 4'd4 || op == 4'd5);
  wire [3:0]  pads  = ~((oe0 & ~val0) | (oe1 & ~val1) | (oe2 & ~val2) | (world ? ~ext : 4'd0));
  wire [3:0]  pads0 = ~((i_pin[7:4] & ~i_pin[3:0]) | (i_pin[15:12] & ~i_pin[11:8]));
  reg  [15:0] s1, s2;
  always @(posedge clk) begin
    s1 <= {12'hFFF, load ? pads0 : pads}; s2 <= load ? {12'hFFF, pads0} : s1;
  end

  wire [1:0] who = ir1[11:10];
  // step 4's message: with a pair the first byte is a PID, which carries its own complement
  wire [15:0] msg = {i_o[15:8], ir1[3] ? ~i_o[3:0] : i_o[7:4], i_o[3:0]};
  wire [1:0] ln  = ir1[9:8];
  wire who_a = who == 2'd0, who_b = who == 2'd1;
  // The instruction that acts on the pins, the time it asks for, and when the edge is made
  wire [15:0] irl    = `STEP == 2 ? ir2 : ir1;
  wire [15:0] plan   = t0 + (irl[7:6] == 2'd0 ? 16'd0 : irl[7:6] == 2'd1 ? d1 : irl[7:6] == 2'd2 ? d2 : d3);
  wire [15:0] made, clock1;                                               // when the edge, a burst's first edge, is made

  localparam LAST = (`STEP == 2) ? 2 : 1;
  wire [2:0] busy, idle, late, en;
  genvar g;
  generate for (g = 0; g < 3; g = g + 1) begin : p
    localparam [1:0] ROLE = (g == 0) ? 2'd0 : (g == 1) ? 2'd1 : 2'd3;
    wire [158:0] key; wire [3:0] oe, val; reg [1:0] cnt = 2'd0;
    assign busy[g] = key[6]; assign late[g] = key[7];
    reg [2:0] wt = 3'd0;
    assign en[g]   = !busy[g] && (cnt == 0 ? cyc == 8'd1 + {5'd0, at1[3*g +: 3]} : cnt < LAST && wt == gap[3*g +: 3]);
    always @(posedge clk) begin
      if (restart) begin cnt <= 2'd0; wt <= 3'd0; end else begin
        if (en[g]) cnt <= cnt + 1'b1;
        if (cnt == 1 && !busy[g] && !en[g]) wt <= wt + 1'b1;
      end
    end
    assign idle[g] = !busy[g] && cnt == LAST;
    // what its host gets: both bytes from the other party, the first one marked, and nothing of its own
    wire put_; wire [9:0] got_; reg [1:0] n_ = 2'd0; reg wrong_ = 1'b0;
    always @(posedge clk) if (load) begin n_ <= 2'd0; wrong_ <= 1'b0; end else if (put_) begin
      n_ <= n_ + {1'b0, n_ != 2'd3};
      if (n_[1] || got_ != {n_ == 2'd0, who[0], n_[0] ? msg[15:8] : msg[7:0]}) wrong_ <= 1'b1;
    end
    wire handed = !wrong_ && n_ == (who == g ? 2'd0 : 2'd2);
    wire pop; reg [1:0] sent = 2'd0;                                       // the queue of step 4
    always @(posedge clk) if (load) sent <= 2'd0; else if (pop) sent <= sent + 2'd1;
    duet_thread u (.clk(clk), .rst_n(1'b1), .now(now), .nowl(nowl), .lines(s2),
        .x_en(en[g]), .ir(cnt == 0 ? ir1 : ir2), .pc(), .running(), .rd_val(), .rs_val(), .bit_o(),
        .alu_y(16'd0), .alu_f(1'b0), .cfg_we(1'b0), .cfg_addr(3'd0), .cfg_wd(16'd0), .cfg_rd(),
        .clr_flags(1'b0), .tx_lost(1'b0), .tx_valid(`STEP == 4 && !sent[1]), .tx_data({1'b0, sent[0], sent[0] ? msg[15:8] : msg[7:0]}),
        .tx_pop(pop), .tx_whole(!sent[1]), .rx_full(1'b0), .rx_tight(1'b0), .rx_push(put_), .rx_data(got_),
        .drv_oe(oe), .drv_val(val), .map(), .flags(), .f_state(), .f_key(key), .f_load(load),
        .f_init({i_o[16*g +: 16], i_x[g], i_lst[g], ROLE, i_od[4*g +: 4], d1, d2, d3, 16'h3210, t0, i_sa, i_sb, i_c, i_f, i_end[g],
                 g == 2 ? 8'd0 : i_pin[8*g +: 8]}));

    // What this party has to drive, clock by clock: its starting state until `fire`, then the line as asked.
    localparam [1:0] ME = g;
    wire        acts  = (`STEP < 3) && g != 2 && (who == ME || (`STEP == 1 && who == 2'd2));
    wire        makes = acts && (`STEP == 2 || op <= 4'd3);
    wire [15:0] begun = 16'd1001 + {13'd0, at1[3*g +: 3]};                 // its first clock on step 1
    wire [15:0] ready = `STEP == 2 ? begun + 16'd1 + {13'd0, gap[3*g +: 3]} : begun;
    wire [15:0] fire  = plan > ready ? plan : ready;
    wire [15:0] o0    = i_o[16*g +: 16];
    wire        want  = op != 4'd3 ? irl[5] : ir1[4:3] == 2'd0 ? (ir1[5] ? o0[0] : o0[15]) :
                        ir1[4:3] == 2'd1 ? i_lst[g] : ir1[4:3] == 2'd2 ? i_f : i_x[g];
    wire [3:0]  bit_  = 4'd1 << irl[9:8];
    wire        on    = !(op == 4'd2 && ir1[4]) && !(i_od[4*g + irl[9:8]] && want);
    wire [3:0]  oe_i  = g == 2 ? 4'd0 : i_pin[8*g + 4 +: 4], val_i = g == 2 ? 4'd0 : i_pin[8*g +: 4];
    wire        done  = makes && now > fire;
    wire [3:0]  oe_x  = done ? (oe_i & ~bit_) | (on ? bit_ : 4'd0) : oe_i;
    wire [3:0]  val_x = done ? (val_i & ~bit_) | (want ? bit_ : 4'd0) : val_i;
    wire        as_driven = oe == oe_x && ((val ^ val_x) & oe) == 4'd0;
    // Must it raise LATE? A drive has to happen at `plan`; a sample is due 3 clocks after its time, as is an
    // edge; whoever finds the edge there on its first look can't tell when it was, unless T says so.
    wire [15:0] look  = begun - 16'd3;
    wire [15:0] begin_ = t0 > begun ? t0 : begun;                          // a burst starts here
    wire        tardy = `STEP == 4 ? 1'b0 : `STEP == 3 ? (ME[0] != ir1[10] || g == 2) && begin_ >= clock1 + 16'd3 :
                        makes ? irl[7:6] != 2'd0 && plan < ready :
                        world ? ir1[7:6] != 2'd0 && plan < look :
                        (`STEP == 2 || op == 4'd1) ? look >= made && look > t0 : 1'b0;
    // and what `put` leaves in o
    wire [15:0] o_x   = acts && op == 4'd3 && ir1[4:3] == 2'd0 ? (ir1[5] ? {1'b0, o0[15:1]} : {o0[14:0], 1'b0}) : o0;
    wire        k_b = key[158];
    wire [15:0] k_o = key[155:140];
    wire        k_f = key[8];
    wire [15:0] k_t = key[27:12], k_sa = key[43:28], k_sb = key[59:44];
  end endgenerate
  assign {oe0, val0, oe1, val1, oe2, val2} = {p[0].oe, p[0].val, p[1].oe, p[1].val, p[2].oe, p[2].val};


  // ---- the step ----
  wire ended0 = i_end[who_b];
  // the lines that the other party pulls low or drives, to start with
  wire [3:0] other = (`STEP == 3 ? ir1[10] : who_b) ? i_pin[7:4] : i_pin[15:12];
  wire [1:0] ln2 = ir1[7:6];                                              // an offer's second line
  // a burst: its half period, and when its clock's first and second edges come
  wire [2:0] half   = ir1[7:6] == 2'd1 ? i_d1 : ir1[7:6] == 2'd2 ? i_d2 : i_d3;
  assign made   = who_b ? p[1].fire : p[0].fire;
  assign clock1 = (ir1[10] ? p[1].begin_ : p[0].begin_) + {13'd0, half};
  wire [2:0] atc    = ir1[10] ? at1[5:3] : at1[2:0];                      // the clocking party starts
  wire [6:0] ahead  = i_t > 6'd40 ? i_t - 6'd40 : 7'd0;
  wire [6:0] first  = ahead > {4'd0, atc} ? ahead : {4'd0, atc};
  wire [6:0] second = first + {3'd0, half, 1'b0};
  reg  [3:0] ext_q = 4'hF;
  always @(posedge clk) ext_q <= load || restart ? 4'hF : ext;

  // a frame: the length of a bit, and the last start that still sees where it begins (a look is 2 clocks earlier)
  wire [2:0] cell_  = ir1[6] ? i_d3 : i_d2;
  wire signed [15:0] window_ = $signed(t0) + (ir1[2] ? {13'd0, cell_} : {10'd0, cell_, 3'd0}) + 16'sd2 - 16'sd1001;
  wire       shut   = window_[15];

  // The situations that the claim is about
  always @* begin
    legal = i_d1 <= MAXD && i_d2 <= MAXD && i_d3 <= MAXD && i_t <= 6'd52;
    if (at1[2:0] != 0 && at1[5:3] != 0 && at1[8:6] != 0) legal = 1'b0;     // the first one starts at 0
    if (`STEP == 1) begin
      if (who == 2'd3 || (who == 2'd2 && (op == 4'd1 || op == 4'd4))) legal = 1'b0;
      if (op == 4'd1) begin
        if (ir1[3:2] != 2'd0) legal = 1'b0;                                // no timeout
        if (pads0[ln] == ir1[5]) legal = 1'b0;                             // it is an edge
        if (other[ln]) legal = 1'b0;                                       // and the party's own to make
      end
      // Without an offset a sample is taken "as soon as possible", by each party in its own time.
      // They can only agree if the line holds still.
      if (world && ir1[7:6] == 2'd0 && ext != ext_q) legal = 1'b0;
    end else if (`STEP == 2) begin
      if (!(who_a || who_b) || ir1[3] || ln == ln2) legal = 1'b0;
      if (ir2[11:10] != who || ir2[3:2] != 2'd0) legal = 1'b0;
      if (ir2[9:8] != (ended0 ? ln2 : ln) || ir2[5] != (ended0 ? ir1[4] : ir1[5])) legal = 1'b0;
      if (pads0[ln] == ir1[5] || pads0[ln2] == ir1[4]) legal = 1'b0;
      if (other[ln] || other[ln2]) legal = 1'b0;
    end else if (`STEP == 4) begin
      if (!(who_a || who_b) || !ir1[7] || !ir1[5] || ir1[2:0] != {ir1[2], 2'b00} || ir1[3] == ir1[2]) legal = 1'b0;
      if (cell_ < 3'd4 || !pads0[ln] || other[ln] || other[ln ^ 2'd1]) legal = 1'b0;
      if (shut || at1[2:0] > window_ || at1[5:3] > window_ || at1[8:6] > window_) legal = 1'b0;
    end else begin
      if (ir1[7:6] == 2'd0 || half < `HALF) legal = 1'b0;
      // Whoever arrives after the clock's second edge has missed a pulse, and nothing on the pins can
      // tell it so. Firmware must see to this: T far enough ahead, as `anc` before the select does.
      if ({4'd0, at1[2:0]} > second || {4'd0, at1[5:3]} > second || {4'd0, at1[8:6]} > second) legal = 1'b0;
      if (ln == ir1[4:3] || ln == ir1[2:1]) legal = 1'b0;
      if (i_c < 16'd1 || i_c > 16'd3) legal = 1'b0;
      if (pads0[ln] == ir1[5] || other[ln]) legal = 1'b0;
    end
`ifdef CASE_T
    // one case of several, to prove them side by side
    if (i_t != `CASE_T) legal = 1'b0;                                      // 0 to 52: T at the start
`endif
`ifdef CASE_AT
    // when the acting party (in a burst, the one with the clock) starts, 0 to 7
    if (((`STEP == 3 ? ir1[10] : who_b) ? at1[5:3] : at1[2:0]) != `CASE_AT) legal = 1'b0;
`endif
  end

  // ---- the claim ----
  reg drove = 1'b0;
  always @(posedge clk) if (restart) drove <= 1'b0; else if (!load && oe2 != 4'd0) drove <= 1'b1;
  wire all = &idle;
  wire same_t  = p[0].k_t  == p[1].k_t  && p[0].k_t  == p[2].k_t;
  wire same_sa = p[0].k_sa == p[1].k_sa && p[0].k_sa == p[2].k_sa;
  wire same_sb = p[0].k_sb == p[1].k_sb && p[0].k_sb == p[2].k_sb;
  wire same_f  = p[0].k_f  == p[1].k_f  && p[0].k_f  == p[2].k_f;
  wire [2:0] tardy = {p[2].tardy, p[1].tardy, p[0].tardy};
  wire fair = late == tardy;                                               // LATE exactly where it has to be
  reg  strayed = 1'b0;                                                     // a drive that nobody asked for, or not then
  always @(posedge clk) if (restart || load) strayed <= 1'b0;
    else if (`STEP < 3 && !(p[0].as_driven && p[1].as_driven && p[2].as_driven)) strayed <= 1'b1;
  reg  level = 1'b0;                                                       // the pad at the time asked for
  always @(posedge clk) if (load) level <= pads0[ln]; else if (now == plan + 16'd1) level <= pads[ln];
  wire [15:0] sa_x = op == 4'd4 && who_a ? (ir1[5] ? {level, i_sa[15:1]} : {i_sa[14:0], level}) : i_sa;
  wire [15:0] sb_x = op == 4'd4 && who_b ? (ir1[5] ? {level, i_sb[15:1]} : {i_sb[14:0], level}) : i_sb;
  wire        f_x  = op == 4'd5 ? level != ir1[5] : i_f;
  wire as_asked = `STEP != 1 || (p[0].k_t == (op == 4'd1 ? made : plan) && p[0].k_sa == sa_x && p[0].k_sb == sb_x
                  && p[0].k_f == f_x && (op != 4'd4 || (p[0].k_b == level && p[1].k_b == level && p[2].k_b == level))
                  && p[0].k_o == p[0].o_x && p[1].k_o == p[1].o_x && p[2].k_o == p[2].o_x);
`ifdef SIM
  // step 4: when the pair went from both low to idle, and what arrived
  reg [15:0] rose = 16'd0; reg [3:0] pads_q = 4'hF;
  always @(posedge clk) begin pads_q <= pads; if (pads[ln] && !pads_q[ln] && !pads_q[ln ^ 2'd1]) rose <= now - 16'd1; end
  // the CRC, bit by bit most significant bit first and then turned round
  function [15:0] crc(input [15:0] m, input two);
    integer i; reg [15:0] r;
    begin
      r = 16'hFFFF;
      for (i = two ? 0 : 8; i < 16; i = i + 1) r = {r[14:0], 1'b0} ^ ((r[15] ^ m[i]) ? 16'h8005 : 16'd0);
      for (i = 0; i < 16; i = i + 1) crc[i] = r[15 - i];
    end
  endfunction
  wire framed = `STEP != 4 || (p[0].u.x == crc(msg, ir1[2]) && p[0].u.x == p[1].u.x && p[0].u.x == p[2].u.x && p[0].k_sb == {i_sb[7:0], msg[7:0]}
                && !p[0].k_f && p[0].k_sa == msg && (ir1[2] || p[0].k_t == rose) && p[0].handed && p[1].handed && p[2].handed);
  assign was_late = late != 3'd0;
  assign bad = cyc == `DONE_BY && (!all || drove || strayed || !fair || (tardy == 3'd0 && !(same_t && same_sa && same_sb && same_f && as_asked && framed)));
`else
  always @* if (cyc == `DONE_BY) begin
    if (tardy == 3'd0) begin
      t_agrees:  assert (same_t);
      sa_agrees: assert (same_sa);
      sb_agrees: assert (same_sb);
      f_agrees:  assert (same_f);
      asked:     assert (as_asked);
    end
    in_time: assert (fair);
    driven:  assert (!strayed);
    done: assert (all);                                                    // it always finishes
    mute: assert (!drove);                                                 // a monitor never drives
  end

  always @* begin
    c_ok:   cover (all && late == 3'd0 && cyc > 4);
    c_edge: cover (all && late == 3'd0 && op == 4'd1 && ir1[7:6] != 0 && who_b);
    c_late: cover (all && late != 3'd0);
  end
`endif
endmodule
