// Thread isolation: nothing about threads 1-3, or about the host's traffic with them, can change
// what thread 0 does. SPDX-License-Identifier: Apache-2.0
//
// Two copies of the core run side by side. Thread 0 is treated the same in both: same host writes,
// same program words, same pin levels. Everything else is free and may differ: the programs, roles
// and configuration of the other threads, their queues, and host loads into the program memory.
// Then every register of thread 0, its pin drives included, is equal in both copies on every clock.
// The threads are instances of one module and the proof for the others is the same by symmetry.
`default_nettype none
module isolation (
    input wire        clk, rst_n,
    input wire [1:0]  hreq, hwe, cfg, tx, clr, pop,
    input wire [3:0]  tid,
    input wire [5:0]  ca,
    input wire [31:0] wd, memq,
    input wire [15:0] bidir, aux
);
  wire [`DUET_F_THREAD-1:0] th [0:1];
  wire [355:0] ff [0:1]; wire [67:0] sh [0:1]; wire [17:0] ex [0:1]; wire [11:0] fe [0:1];
  wire [7:0] po [0:1]; wire [7:0] oe [0:1];
  genvar g;
  generate for (g = 0; g < 2; g = g + 1) begin : c
    duet_core core (
        .clk(clk), .rst_n(rst_n), .hsck(1'b0), .hcs_n(1'b1), .hmosi(1'b0), .hmiso(), .irq(),
        .bidir_in(bidir[8*g +: 8]), .bidir_out(po[g]), .bidir_oe(oe[g]), .aux_out(), .aux_in(aux[8*g +: 5]),
        .f_hreq(hreq[g]), .f_hwe(hwe[g]), .f_cfg(cfg[g]), .f_tx(tx[g]), .f_clr(clr[g]), .f_pop(pop[g]),
        .f_tid(tid[2*g +: 2]), .f_ca(ca[3*g +: 3]), .f_wd(wd[16*g +: 16]), .f_memq(memq[16*g +: 16]),
        .f_th0(th[g]), .f_fifo0(ff[g]), .f_shared(sh[g]), .f_exec0(ex[g]), .f_fetch(fe[g]), .dbg());
  end endgenerate

  function [4:0] enders(input [159:0] m);
    integer e;
    begin
      enders = 5'd0;
      for (e = 0; e < 16; e = e + 1) enders = enders + {4'd0, m[10*e + 8] && !m[10*e + 9]};
    end
  endfunction

  reg init = 1'b1;
  always @(posedge clk) init <= 1'b0;

  wire [15:0] s2_0 = sh[0][17:2], s2_1 = sh[1][17:2];
  wire [1:0]  slot = sh[0][35:34];
  wire [1:0]  me   = {tid[3:2] == 2'd0, tid[1:0] == 2'd0};      // the host is talking to thread 0

  always @* begin
    if (init) assume (!rst_n);
    // the host does the same things to thread 0
    assume ((cfg[0] && me[0]) == (cfg[1] && me[1]));
    assume ((tx[0]  && me[0]) == (tx[1]  && me[1]));
    assume ((clr[0] && me[0]) == (clr[1] && me[1]));
    assume ((pop[0] && me[0]) == (pop[1] && me[1]));
    if ((cfg[0] || tx[0]) && me[0]) assume (wd[15:0] == wd[31:16] && ca[2:0] == ca[5:3]);
    // thread 0 sees the same pins (another thread may of course drive a pin it listens to)
    assume (s2_0 == s2_1);
    // the word at thread 0's address is the same in both memories
    if (sh[0][0]) assume (memq[15:0] == memq[31:16]);
  end

  always @(posedge clk) if (!init) begin
    drives:  assert (th[0][7:0] == th[1][7:0]);
    state:   assert (th[0] == th[1]);
    queues:  assert (ff[0] == ff[1]);
    // queue pointers agree with the fill level (ff = {tx: wp rp level ends entries, rx: the same})
    txq:     assert (ff[0][355:352] == ff[0][351:348] + ff[0][346:343] && ff[0][347:343] <= 5'd16);
    rxq:     assert (ff[0][177:174] == ff[0][173:170] + ff[0][168:165] && ff[0][169:165] <= 5'd16);
    // and `whole` counts exactly the entries that end a message without another chained to it
    txe:     assert (ff[0][342:338] == enders(ff[0][337:178]));
    rxe:     assert (ff[0][164:160] == enders(ff[0][159:0]));
    burst:   assert (!th[0][49] || th[0][153]);          // bst implies busy; lockstep.sv relies on it
    frame:   assert (!th[0][117] || (th[0][153] && !th[0][49]));   // and so does cst, without bst
    clocks:  assert (sh[0][67:34] == sh[1][67:34]);
    decode:  assert (ex[0][17:16] == ex[1][17:16] && sh[0][0] == sh[1][0]);
    if (ex[0][17]) words: assert (ex[0][15:0] == ex[1][15:0]);
    // in thread 0's slot, a running thread 0 always gets its own fetch
    if (slot == 2'd0 && ex[0][16]) fetch: assert (fe[0] == fe[1] && fe[0][11:10] == 2'b10);
  end

  // the proof is about something: thread 0 drives a pin while the other threads differ
  reg other = 1'b0;
  always @(posedge clk) if (rst_n && po[0] != po[1]) other <= 1'b1;
  always @(posedge clk) cover (!init && other && th[0][4]);
endmodule
