/*
 * Duet: four-thread barrel core, shared program memory, FIFOs, pin merge.
 * SPDX-License-Identifier: Apache-2.0
 */
`default_nettype none

module duet_core (
    input  wire        clk,
    input  wire        rst_n,
    input  wire        hsck, hcs_n, hmosi,
    output wire        hmiso,
    output wire        irq,
    input  wire [7:0]  bidir_in,       // lines 0-7
    output reg  [7:0]  bidir_out,
    output reg  [7:0]  bidir_oe,
    output reg  [2:0]  aux_out,        // lines 8-10
    input  wire [4:0]  aux_in,         // lines 11-15
`ifdef FORMAL
    // formal/isolation.sv replaces the host port and the memory with free inputs
    input  wire        f_hreq, f_hwe, f_cfg, f_tx, f_clr, f_pop,
    input  wire [1:0]  f_tid,
    input  wire [2:0]  f_ca,
    input  wire [15:0] f_wd, f_memq,
    output wire [`DUET_F_THREAD-1:0] f_th0,
    output wire [355:0] f_fifo0,
    output wire [67:0] f_shared,        // clocks, slot counter, inputs as the threads see them
    output wire [17:0] f_exec0,         // what thread 0 executes this cycle
    output wire [11:0] f_fetch,         // {en, write, address}
`endif
    output wire [2:0]  dbg
);
  // ---- time ------------------------------------------------------------------
  reg [15:0] now, nowl;
  always @(posedge clk)
    if (!rst_n) begin now <= 16'd3; nowl <= 16'd0; end
    else        begin now <= now + 16'd1; nowl <= nowl + 16'd1; end

  // ---- lines -------------------------------------------------------------------
  reg [15:0] s1, s2;
  always @(posedge clk)
    if (!rst_n) begin s1 <= 0; s2 <= 0; end
    else begin s1 <= {aux_in, aux_out, bidir_in}; s2 <= s1; end

  // ---- barrel: fetch, memory, execute ------------------------------------------
  reg  [1:0]  slot;
  always @(posedge clk) if (!rst_n) slot <= 0; else slot <= slot + 2'd1;
  wire [1:0]  xslot = slot - 2'd2;

  wire [3:0]  running;
  wire [39:0] pcs;
  wire [9:0]  fetch_pc = pcs[slot*10 +: 10];

  wire        h_req, h_we;
  wire [9:0]  h_addr;
  wire [15:0] h_wd, mem_q;
  // The host only gets the slots of stopped threads: loading never disturbs a running one.
  wire        h_ack = h_req && !running[slot];
  reg         h_rv;
  always @(posedge clk) if (!rst_n) h_rv <= 0; else h_rv <= h_ack && !h_we;

`ifdef FORMAL
  assign mem_q = f_memq;
  assign f_fetch = {h_ack || running[slot], h_ack && h_we, h_ack ? h_addr : fetch_pc};
`else
  duet_mem mem (
      .clk (clk), .en (h_ack || running[slot]), .we (h_ack && h_we),
      .addr(h_ack ? h_addr : fetch_pc), .d(h_wd), .q(mem_q));
`endif

  reg [15:0] ir; reg [1:0] live;
  always @(posedge clk)
    if (!rst_n) begin ir <= 0; live <= 0; end
    else begin ir <= mem_q; live <= {live[0], running[slot]}; end

  // ---- shared ALU ------------------------------------------------------------------
  wire [63:0] rds, rss; wire [3:0] bits;
  wire [15:0] a = rds[xslot*16 +: 16];
  wire [15:0] s = rss[xslot*16 +: 16];
  wire        bt = bits[xslot];
  reg  [15:0] y;
  always @* case (ir[9:7])
    3'd0: y = s;
    3'd1: y = a + s;
    3'd2: y = a - s;
    3'd3: y = a & s;
    3'd4: y = a ^ s;
    3'd7: y = ir[0] ? ({1'b0, a[15:1]} ^ ((a[0]  ^ bt) ? s : 16'd0))
                    : ({a[14:0], 1'b0} ^ ((a[15] ^ bt) ? s : 16'd0));
    default: y = a;
  endcase
  wire alu_f = (ir[9:7] == 3'd5) ? (a[7:0] != s[7:0]) : (a != s);

  // ---- host port ---------------------------------------------------------------------
  wire [1:0]  tid; wire [2:0] cfg_addr; wire cfg_we, tx_we, clr_we, rx_pop; wire [15:0] wd;
  wire [63:0] cfg_rds, rx_rds, st_rds;
`ifdef FORMAL
  assign {h_req, h_we, h_addr, h_wd} = {f_hreq, f_hwe, f_wd[9:0], f_wd};
  assign {tid, cfg_addr, cfg_we, tx_we, clr_we, rx_pop, wd} = {f_tid, f_ca, f_cfg, f_tx, f_clr, f_pop, f_wd};
  assign f_shared = {now, nowl, slot, s1, s2, live[1] && slot == 2'd2, live[0] && slot == 2'd1};
  assign f_exec0  = {live[1] && slot == 2'd2, running[0], ir};
  assign hmiso = 1'b0;
`else
  duet_host host (
      .clk(clk), .rst_n(rst_n), .hsck(hsck), .hcs_n(hcs_n), .hmosi(hmosi), .hmiso(hmiso),
      .mem_req(h_req), .mem_we(h_we), .mem_addr(h_addr), .mem_wd(h_wd),
      .mem_ack(h_ack), .mem_rv(h_rv), .mem_rd(mem_q),
      .tid(tid), .cfg_addr(cfg_addr), .cfg_we(cfg_we), .tx_we(tx_we), .clr_we(clr_we),
      .rx_pop(rx_pop), .wd(wd),
      .cfg_rd(cfg_rds[tid*16 +: 16]), .rx_rd(rx_rds[tid*16 +: 16]), .st_rd(st_rds[tid*16 +: 16]));
`endif

  // ---- threads -------------------------------------------------------------------------
  wire [15:0] oe_f, val_f; wire [63:0] maps; wire [3:0] attn;
  genvar i;
  generate for (i = 0; i < 4; i = i + 1) begin : th
    wire txf_full, txv, txpop, rxfull, rxpush, rxv; wire [9:0] txq; wire [9:0] rxd, rxq;
    wire [4:0] txn, rxn; wire txw; wire [7:0] fl;
    wire sel = (tid == i);
`ifdef FORMAL
    wire [`DUET_F_THREAD-1:0] fst; wire [177:0] ftx, frx;
`endif
    duet_thread u (
`ifdef FORMAL
        .f_state(fst), .f_load(1'b0), .f_init(162'd0),
`endif
        .clk(clk), .rst_n(rst_n), .now(now), .nowl(nowl), .lines(s2),
        .x_en(live[1] && xslot == i), .ir(ir), .pc(pcs[i*10 +: 10]), .running(running[i]),
        .rd_val(rds[i*16 +: 16]), .rs_val(rss[i*16 +: 16]), .bit_o(bits[i]),
        .alu_y(y), .alu_f(alu_f),
        .cfg_we(cfg_we && sel), .cfg_addr(cfg_addr), .cfg_wd(wd), .cfg_rd(cfg_rds[i*16 +: 16]),
        .clr_flags(clr_we && sel), .tx_lost(tx_we && sel && txf_full && !txpop),
        .tx_valid(txv), .tx_data(txq), .tx_pop(txpop), .tx_whole(txw),
        .rx_full(rxfull && !(rx_pop && sel)), .rx_tight(rxfull || (&rxn[3:0] && !(rx_pop && sel))),
        .rx_push(rxpush), .rx_data(rxd),
        .drv_oe(oe_f[i*4 +: 4]), .drv_val(val_f[i*4 +: 4]), .map(maps[i*16 +: 16]), .flags(fl));
    duet_fifo #(.W(10), .AW(4)) txf (
`ifdef FORMAL
        .f_state(ftx),
`endif
        .clk(clk), .rst_n(rst_n), .clr(cfg_we && sel && cfg_addr == 3'd0 && !wd[0] && running[i]), .push(tx_we && sel), .d(wd[9:0]),
        .pop(txpop), .q(txq), .valid(txv), .full(txf_full), .level(txn), .whole(txw));
    duet_fifo #(.W(10), .AW(4)) rxf (
`ifdef FORMAL
        .f_state(frx),
`endif
        .clk(clk), .rst_n(rst_n), .clr(1'b0), .push(rxpush), .d(rxd),
        .pop(rx_pop && sel), .q(rxq), .valid(rxv), .full(rxfull), .level(rxn), .whole());
    assign rx_rds[i*16 +: 16] = {rxv, 5'd0, rxv ? rxq : 10'd0};
    assign st_rds[i*16 +: 16] = {txn[4] ? 4'd15 : txn[3:0], rxn[4] ? 4'd15 : rxn[3:0], fl};   // 16 reads as 15
    assign attn[i] = rxv || fl[5];
  end endgenerate
`ifdef FORMAL
  assign f_th0    = th[0].fst;
  assign f_fifo0  = {th[0].ftx, th[0].frx};
`endif
  assign irq = |attn;
  assign dbg = {running[3], running[1], running[0]};

  // ---- pin merge: any driven 0 wins, then any driven 1, else released --------------------
  // Drives are already registered in the threads; this is one level of logic to the pads.
  integer j, l;
  reg [15:0] lo, hi;
  always @* begin
    lo = 16'd0; hi = 16'd0;
    for (j = 0; j < 4; j = j + 1)
      for (l = 0; l < 4; l = l + 1)
        if (oe_f[j*4 + l]) begin
          if (val_f[j*4 + l]) hi[maps[(j*4 + l)*4 +: 4]] = 1'b1;
          else                lo[maps[(j*4 + l)*4 +: 4]] = 1'b1;
        end
    bidir_oe  = lo[7:0] | hi[7:0];
    bidir_out = ~lo[7:0] & hi[7:0];
    aux_out   = ~lo[10:8];                 // these cannot float: released is high, as with a pull-up
  end
  wire _unused = &{lo[15:11], hi[15:8], 1'b0};
endmodule

// Small FIFO, 2**AW entries. `whole`: it is full, or some entry ends a message (bit 8) that no other is
// chained to (bit 9).
module duet_fifo #(parameter W = 10, parameter AW = 4) (
    input  wire clk, input wire rst_n,
    input  wire clr,                               // empties it
    input  wire push, input wire [W-1:0] d,
    input  wire pop, output wire [W-1:0] q, output wire valid, output wire full,
`ifdef FORMAL
    output wire [(W<<AW)+4*AW+1:0] f_state,
`endif
    output reg  [AW:0] level, output wire whole
);
  reg [AW:0] ends;
  assign whole = level[AW] || ends != 0;
  reg [W-1:0] m [0:(1<<AW)-1];
  reg [AW-1:0] wp, rp;
`ifdef FORMAL
  // pointers, and the entries in use (the others hold whatever the flops powered up with)
  genvar e;
  generate for (e = 0; e < (1<<AW); e = e + 1) begin : ent
    wire [AW-1:0] pos = e[AW-1:0] - rp;
    assign f_state[e*W +: W] = ({1'b0, pos} < level) ? m[e] : {W{1'b0}};
  end endgenerate
  assign f_state[(W<<AW)+4*AW+1 : (W<<AW)] = {wp, rp, level, ends};
`endif
  assign valid = level != 0;
  assign full  = level[AW];
  assign q = m[rp];
  wire do_pop = pop && valid, do_push = push && (!full || do_pop);
  always @(posedge clk) if (do_push) m[wp] <= d;
  always @(posedge clk)
    if (!rst_n || clr) begin wp <= 0; rp <= 0; level <= 0; ends <= 0; end
    else begin
      if (do_push) wp <= wp + 1'b1;
      if (do_pop)  rp <= rp + 1'b1;
      level <= level + {{AW{1'b0}}, do_push} - {{AW{1'b0}}, do_pop};
      ends  <= ends + {{AW{1'b0}}, do_push && d[8] && !d[9]} - {{AW{1'b0}}, do_pop && q[8] && !q[9]};
    end
endmodule

// Program memory: 1024 x 16, one port. IHP macro for silicon, registers-of-reg for simulation.
module duet_mem (
    input  wire clk, input wire en, input wire we,
    input  wire [9:0] addr, input wire [15:0] d, output wire [15:0] q
);
`ifdef DUET_SRAM_MACRO
  RM_IHPSG13_1P_1024x16_c2_bm_bist sram (
      .A_CLK(clk), .A_MEN(en), .A_WEN(we), .A_REN(~we), .A_ADDR(addr), .A_DIN(d),
      .A_DLY(1'b1), .A_DOUT(q), .A_BM(16'hFFFF),
      .A_BIST_CLK(1'b0), .A_BIST_EN(1'b0), .A_BIST_MEN(1'b0), .A_BIST_WEN(1'b0),
      .A_BIST_REN(1'b0), .A_BIST_ADDR(10'd0), .A_BIST_DIN(16'd0), .A_BIST_BM(16'd0));
`else
  reg [15:0] m [0:1023]; reg [15:0] r;
  always @(posedge clk) if (en) begin if (we) m[addr] <= d; else r <= m[addr]; end
  assign q = r;
`endif
endmodule
