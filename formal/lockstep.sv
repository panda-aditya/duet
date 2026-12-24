// Lockstep: parties running the same program in different roles stay in step.
// SPDX-License-Identifier: Apache-2.0
//
// A, B and a monitor start a step with the same T and sampled data, and execute the same
// instruction, chosen freely, each at its own moment. When all three have finished it, either they
// agree again on T, on both sampled streams and on F, or one of them has raised LATE.
// So by induction over the steps of a program they agree for as long as nobody raises LATE.
// STEP picks what is executed:
//   1  one of edge (OP 1), set/rel (2), put (3), get (4), chk (5); any party, line, level and offset,
//      open drain or not
//   2  an offer followed by the edge that the offering party chose
//   3  a burst of 1 to 3 bits, half period of HALF to MAXD clocks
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
    input wire clk
);
  (* anyconst *) wire [11:0] arg1, arg2;
  (* anyconst *) wire [2:0]  i_d1, i_d2, i_d3;
  (* anyconst *) wire [5:0]  i_t;                              // T: 40 clocks ago .. 12 ahead
  (* anyconst *) wire [15:0] i_sa, i_sb, i_c;
  (* anyconst *) wire        i_f;
  (* anyconst *) wire [23:0] i_pin;                            // what each party drives: {oe, val} x3
  (* anyconst *) wire [11:0] i_od;                             // which lines each has open drain
  (* anyconst *) wire [2:0]  i_end;                            // only the offering party's own counts
  (* anyconst *) wire [8:0]  at1;      // when each party starts the first instruction
  (* anyconst *) wire [8:0]  gap;      // and how long after finishing it starts the second

  reg [7:0]  cyc = 0;
  always @(posedge clk) if (!(&cyc)) cyc <= cyc + 1'b1;

  // ---- time and pins, as in duet_core ----
  // The first clock only loads the starting state; the parties run from cyc 1, when now is 1000.
  // Threads only ever use differences of times, so that number does not matter.
  wire        load = (cyc == 0);
  reg  [15:0] now = 16'd999, nowl = 16'd996;
  always @(posedge clk) begin now <= now + 16'd1; nowl <= nowl + 16'd1; end
  wire [15:0] d1 = {13'd0, i_d1}, d2 = {13'd0, i_d2}, d3 = {13'd0, i_d3}, t0 = 16'd960 + {10'd0, i_t};
  wire [3:0]  op  = (`STEP == 1) ? `OP : (`STEP == 2) ? 4'd6 : 4'd11;
  wire [15:0] ir1 = {op, arg1}, ir2 = {4'd1, arg2};
  wire [3:0]  oe0, oe1, oe2, val0, val1, val2;
  wire [3:0]  pads  = ~((oe0 & ~val0) | (oe1 & ~val1) | (oe2 & ~val2));       // pulled up
  wire [3:0]  pads0 = ~((i_pin[7:4] & ~i_pin[3:0]) | (i_pin[15:12] & ~i_pin[11:8]));
  reg  [15:0] s1, s2;
  always @(posedge clk) begin
    s1 <= {12'hFFF, load ? pads0 : pads}; s2 <= load ? {12'hFFF, pads0} : s1;
  end

  localparam LAST = (`STEP == 2) ? 2 : 1;
  wire [2:0] busy, idle, late, en;
  genvar g;
  generate for (g = 0; g < 3; g = g + 1) begin : p
    localparam [1:0] ROLE = (g == 0) ? 2'd0 : (g == 1) ? 2'd1 : 2'd3;
    wire [155:0] key; wire [3:0] oe, val; reg [1:0] cnt = 2'd0;
    assign busy[g] = key[6]; assign late[g] = key[7];
    reg [2:0] wt = 3'd0;
    assign en[g]   = !busy[g] && (cnt == 0 ? cyc == 8'd1 + {5'd0, at1[3*g +: 3]} : cnt < LAST && wt == gap[3*g +: 3]);
    always @(posedge clk) begin
      if (en[g]) cnt <= cnt + 1'b1;
      if (cnt == 1 && !busy[g] && !en[g]) wt <= wt + 1'b1;
    end
    assign idle[g] = !busy[g] && cnt == LAST;
    duet_thread u (.clk(clk), .rst_n(1'b1), .now(now), .nowl(nowl), .lines(s2),
        .x_en(en[g]), .ir(cnt == 0 ? ir1 : ir2), .pc(), .running(), .rd_val(), .rs_val(), .bit_o(),
        .alu_y(16'd0), .alu_f(1'b0), .cfg_we(1'b0), .cfg_addr(3'd0), .cfg_wd(16'd0), .cfg_rd(),
        .clr_flags(1'b0), .tx_valid(1'b0), .tx_data(10'd0), .tx_pop(), .rx_full(1'b0), .rx_push(), .rx_data(),
        .drv_oe(oe), .drv_val(val), .map(), .flags(), .f_state(), .f_key(key), .f_load(load),
        .f_init({ROLE, i_od[4*g +: 4], d1, d2, d3, 16'h3210, t0, i_sa, i_sb, i_c, i_f, i_end[g],
                 g == 2 ? 8'd0 : i_pin[8*g +: 8]}));

    wire        k_f = key[8];
    wire [15:0] k_t = key[27:12], k_sa = key[43:28], k_sb = key[59:44];
  end endgenerate
  assign {oe0, val0, oe1, val1, oe2, val2} = {p[0].oe, p[0].val, p[1].oe, p[1].val, p[2].oe, p[2].val};

  // ---- the step ----
  wire [1:0] who = ir1[11:10];
  wire [1:0] ln  = ir1[9:8];
  always @* begin
    assume (i_d1 <= MAXD && i_d2 <= MAXD && i_d3 <= MAXD && i_t <= 6'd52);
    assume (at1[2:0] == 0 || at1[5:3] == 0 || at1[8:6] == 0);            // the first one starts at 0
  end

  wire who_a = who == 2'd0, who_b = who == 2'd1;
  wire ended0 = i_end[who_b];
  // the lines that the other party pulls low or drives, to start with
  wire [3:0] other = (`STEP == 3 ? ir1[10] : who_b) ? i_pin[7:4] : i_pin[15:12];
  generate if (`STEP == 1) begin
    always @* begin
      if (op != 4'd5) assume (who_a || who_b);
      if (op == 4'd1) begin
        assume (ir1[3:2] == 2'd0);                                         // no timeout
        assume (pads0[ln] == !ir1[5]);                                     // it is an edge
        assume (!other[ln]);                                               // and the party's own to make
      end
    end
  end else if (`STEP == 2) begin
    wire [1:0] ln2 = ir1[7:6];
    always @* begin
      assume ((who_a || who_b) && !ir1[3] && ln != ln2);
      assume (ir2[11:10] == who && ir2[3:2] == 2'd0);
      assume (ir2[9:8] == (ended0 ? ln2 : ln) && ir2[5] == (ended0 ? ir1[4] : ir1[5]));
      assume (pads0[ln] == !ir1[5] && pads0[ln2] == !ir1[4]);
      assume (!other[ln] && !other[ln2]);
    end
  end else begin
    wire [2:0] half   = ir1[7:6] == 2'd1 ? i_d1 : ir1[7:6] == 2'd2 ? i_d2 : i_d3;
    wire [2:0] atc    = ir1[10] ? at1[5:3] : at1[2:0];                    // the clocking party starts
    wire [6:0] ahead  = i_t > 6'd40 ? i_t - 6'd40 : 7'd0;
    wire [6:0] first  = ahead > atc ? ahead : {4'd0, atc};
    wire [6:0] second = first + {3'd0, half, 1'b0};
    always @* begin
      assume (ir1[7:6] != 2'd0 && half >= `HALF);
      // Whoever arrives after the clock's second edge has missed a pulse, and nothing on the pins can
      // tell it so. Firmware must see to this: T far enough ahead, as `anc` before the select does.
      assume (at1[2:0] <= second && at1[5:3] <= second && at1[8:6] <= second);
      assume (ln != ir1[4:3] && ln != ir1[2:1]);
      assume (i_c >= 16'd1 && i_c <= 16'd3);
      assume (pads0[ln] == !ir1[5] && !other[ln]);
    end
  end endgenerate

  // ---- the claim ----
  reg drove = 1'b0;
  always @(posedge clk) if (!load && oe2 != 4'd0) drove <= 1'b1;
  wire all = &idle;
  always @* if (cyc == `DONE_BY && late == 3'd0) begin
    same_t:  assert (p[0].k_t == p[1].k_t && p[0].k_t == p[2].k_t);
    same_sa: assert (p[0].k_sa == p[1].k_sa && p[0].k_sa == p[2].k_sa);
    same_sb: assert (p[0].k_sb == p[1].k_sb && p[0].k_sb == p[2].k_sb);
    same_f:  assert (p[0].k_f == p[1].k_f && p[0].k_f == p[2].k_f);
  end
  // it always finishes
  always @* if (cyc == `DONE_BY) done: assert (all);
  // a monitor never drives
  always @* if (cyc == `DONE_BY) mute: assert (!drove);

  always @* begin
    c_ok:   cover (all && late == 3'd0 && cyc > 4);
    c_edge: cover (all && late == 3'd0 && op == 4'd1 && ir1[7:6] != 0 && who_b);
    c_late: cover (all && late != 3'd0);
  end
endmodule
