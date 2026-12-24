/*
 * Duet: one thread (one party of a choreography).
 * SPDX-License-Identifier: Apache-2.0
 *
 * The thread executes at most one instruction every four clocks (its barrel
 * slot, x_en). Anything that touches a pin is handed to the event unit below,
 * which runs on every clock, so pin timing has one-clock resolution.
 *
 * Time: T is the thread's virtual time. A drive "at T" changes the pin
 * register at the end of the cycle in which now == T. The new level is seen
 * through the input synchroniser three cycles later, when nowl == T, so every
 * party that observes an edge computes the same T as the party that made it.
 */
`default_nettype none

module duet_thread (
    input  wire        clk,
    input  wire        rst_n,
    input  wire [15:0] now,
    input  wire [15:0] nowl,      // now - 3: the time the synchronised inputs belong to
    input  wire [15:0] lines,     // synchronised physical lines
    // barrel slot
    input  wire        x_en,
    input  wire [15:0] ir,
    output reg  [9:0]  pc,
    output wire        running,
    // shared ALU
    output reg  [15:0] rd_val,
    output reg  [15:0] rs_val,
    output wire        bit_o,
    input  wire [15:0] alu_y,
    input  wire        alu_f,
    // host configuration
    input  wire        cfg_we,
    input  wire [2:0]  cfg_addr,
    input  wire [15:0] cfg_wd,
    output reg  [15:0] cfg_rd,
    input  wire        clr_flags,
    input  wire        tx_lost,       // the host wrote to a full queue
    // FIFOs. TX word: {restart, last, byte}; RX word: {stream, byte}
    input  wire        tx_valid,
    input  wire [9:0]  tx_data,
    output wire        tx_pop,
    input  wire        rx_full,
    output wire        rx_push,
    output wire [8:0]  rx_data,
    // pins
    output reg  [3:0]  drv_oe,
    output reg  [3:0]  drv_val,
    output reg  [15:0] map,
`ifdef FORMAL
    output wire [`DUET_F_THREAD-1:0] f_state,
    output wire [158:0] f_key,
    input  wire         f_load,      // start from f_init: lockstep.sv only, tied low in duet_core
    input  wire [161:0] f_init,
`endif
    output wire [7:0]  flags
);
  // ---- host-owned configuration -------------------------------------------
  reg        run;
  reg [1:0]  role;           // 0 = A, 1 = B, 3 = monitor
  reg [3:0]  od;             // open-drain, per logical line
  reg [15:0] d1, d2, d3, k;
  assign running = run;

  // ---- architectural state --------------------------------------------------
  reg [15:0] t, o, sa, sb, c, x, y;
  reg f, b, lst, rs, ended, synced, muted;
  reg fault, late, ovf;
  reg far, old;              // T is over 1024 clocks ahead; T is older than it says
  assign bit_o = b;

  // ---- event unit state -----------------------------------------------------
  localparam K_DRIVE = 2'd0, K_SAMPLE = 2'd1, K_WAIT = 2'd2, K_OFFER = 2'd3;
  reg        busy, fresh, armed;
  reg [1:0]  kind;
  reg [15:0] tgt;
  reg [1:0]  ln, ln2, tosel;
  reg        v, v2, tog, rel, wired, hard, chk, lsb, strm;

  // ---- burst unit state (a run of clocked bits, see docs/isa.md) --------------
  localparam B_START = 2'd0, B_RUN = 2'd1, B_DRAIN = 2'd2;
  reg        bst;            // the event in progress is a burst
  reg        bstm;           // byte stream: queues, and an end line
  reg        bcpha, blead, bclk;   // sample on the trailing edge; level of the leading edge; we clock it
  reg [1:0]  bs, bda, bdb;
  reg [15:0] bdt;
  reg        phase, need, pusha, pushb;
  reg [3:0]  nd, ns;         // bits still to be clocked, and to be sampled, minus 1
  reg [2:0]  smp;            // the sampling edge on its way through the input path

  assign flags = {ovf, late, fault, muted, ended, f, busy, run};

  // ---- decode -----------------------------------------------------------------
  wire [3:0] op   = ir[15:12];
  wire       is_burst = (op == 4'd8) || (op == 4'd11);
  wire [1:0] act  = is_burst ? {1'b0, ir[10]} : ir[11:10];
  // A party that has quit is a monitor: it takes part in what everyone does, and never drives or pulls.
  wire       acts  = act == 2'd2 || (act == role && !muted);
  wire       talks = !muted && !role[1];                      // A or B, still taking part
  wire       mine  = acts && talks;                           // for pins and queues

  // Selected with plain wires: a function that reads module signals is not
  // re-evaluated when those signals change.
  wire [63:0] dv     = {d3, d2, d1, 16'd0};
  wire [15:0] t_next = t + dv[{ir[7:6], 4'd0} +: 16];
  wire [15:0] age    = now - t;           // > 0: T is in the past
  // The horizon: an offset of up to 31743 clocks on a T at most 1024 ahead stays within the signed
  // comparisons below. A thread that has run further ahead of the clock than that waits.
  wire        go     = x_en && run && !busy && !far;

  // PULL waits for the host unless it is non-blocking or the frame has ended
  wire is_pull = (op == 4'd7) && !ir[9];
  wire is_push = (op == 4'd7) &&  ir[9];
  wire pull_stall = is_pull && mine && !lst && !tx_valid && !ir[7];
  wire ex = go && !pull_stall;

  // A burst moves bytes to and from the queues itself. The thread is busy then, so the
  // instruction slot and the burst never want a queue in the same cycle.
  wire   bpull   = busy && bst && need && talks;
  wire   bpusha  = busy && bst && pusha;
  wire   bpushb  = busy && bst && pushb && !pusha;
  assign tx_pop  = (ex && is_pull && mine && !lst && tx_valid) || (bpull && !lst && tx_valid);
  wire   deliver = (ex && is_push && !muted && (act != role))
                || (bpusha && !muted && role != 2'd0) || (bpushb && !muted && role != 2'd1);
  assign rx_push = deliver && !rx_full;
  wire        s_b   = busy ? bpushb : act[0];
  wire [15:0] s_sel = s_b ? sb : sa;
  assign rx_data = {s_b, (busy ? lsb : ir[8]) ? s_sel[15:8] : s_sel[7:0]};

  always @* begin
    case (ir[6:4])
      3'd0: rd_val = o;   3'd1: rd_val = sa; 3'd2: rd_val = sb; 3'd3: rd_val = c;
      3'd4: rd_val = x;   3'd5: rd_val = y;  3'd6: rd_val = k;  default: rd_val = t;
    endcase
    case (ir[3:1])
      3'd0: rs_val = o;   3'd1: rs_val = sa; 3'd2: rs_val = sb; 3'd3: rs_val = c;
      3'd4: rs_val = x;   3'd5: rs_val = y;  3'd6: rs_val = k;  default: rs_val = t;
    endcase
  end

  reg taken;
  always @* begin
    case (ir[13:10])
      4'd0:  taken = 1'b1;
      4'd1:  taken = f;
      4'd2:  taken = !f;
      4'd3:  taken = b;
      4'd4:  taken = !b;
      4'd5:  taken = (c != 16'd1);
      4'd6:  taken = lst;
      4'd7:  taken = !lst;
      4'd8:  taken = (role != 2'd0) || muted;
      4'd9:  taken = sa[0];
      4'd10: taken = !sa[0];
      4'd11: taken = (role == 2'd0) && !muted;
      default: taken = 1'b0;
    endcase
  end

  // bit source for PUT
  reg put_bit;
  always @* begin
    case (ir[4:3])
      2'd0: put_bit = ir[5] ? o[0] : o[15];
      2'd1: put_bit = lst;
      2'd2: put_bit = f;
      default: put_bit = x[0];
    endcase
  end

  // ---- event unit conditions ------------------------------------------------
  wire [15:0] d_now  = now  - tgt;
  wire [15:0] d_nowl = nowl - tgt;
  wire        due    = !d_now[15];
  wire        duel   = !d_nowl[15] || armed;

  wire [3:0] p1 = map[{ln,  2'b00} +: 4];
  wire [3:0] p2 = map[{ln2, 2'b00} +: 4];
  wire l1 = lines[p1];
  wire l2 = lines[p2];
  wire [15:0] d_to  = d_nowl - dv[{tosel, 4'd0} +: 16];
  wire        tmo   = duel && (tosel != 2'd0) && !d_to[15] && !d_nowl[15];
  wire        hit1  = duel && (l1 == v);
  wire        hit2  = duel && (l2 == (tog ? !b : v2));

  // ---- burst unit conditions ------------------------------------------------
  // The clocking party makes edges from `now` and samples three clocks later, when they come
  // back through the synchroniser. Everyone else takes both from the edge as it arrives.
  wire        lck   = l1;
  wire        lda   = lines[map[{bda, 2'b00} +: 4]];
  wire        ldb   = lines[map[{bdb, 2'b00} +: 4]];
  wire        lend  = lines[map[{ln ^ bda ^ bdb, 2'b00} +: 4]];
  wire        level = phase ? !blead : blead;                 // the level the next edge brings
  wire        brun  = busy && bst && (bs == B_RUN);
  wire        bquit = busy && bst && bstm && !bclk && lend && bs != B_DRAIN
                      && !(brun && lck == level && phase);
  wire        bedge = brun && (bclk ? due : (lck == level)) && !bquit;
  wire        btake = bedge && (phase == bcpha);              // this edge samples
  wire        bsamp = bclk ? smp[2] : btake;
  wire        bfin  = bedge && phase && (nd == 4'd0);         // last edge of the byte or burst
  wire        bgo   = busy && bst && (bs == B_START) && due && !(need && talks && bclk);
  wire        bstop = bstm && bclk && ended;
  // The next bit goes out as the burst starts and on trailing edges, or on leading edges with cpha.
  wire        bput  = talks && ((!bcpha && (bgo || (bedge && phase && (!bfin || (bstm && !(need && bclk))))))
                             || ( bcpha && bedge && !phase));
  wire [1:0]  bln   = role[0] ? bdb : bda;
  wire        bbit  = lsb ? o[0] : o[15];

  // An observer that finds the line already there on its first look, after T, came too late to know
  // when the edge was: its T may be wrong.
  wire        missed = fresh && d_nowl != 16'd0;

  always @(posedge clk) begin
    if (!rst_n) begin
      bst <= 0; bstm <= 0; bcpha <= 0; blead <= 0; bclk <= 0; bs <= 0; bda <= 0; bdb <= 0; bdt <= 0;
      phase <= 0; need <= 0; pusha <= 0; pushb <= 0; nd <= 0; ns <= 0; smp <= 0;
      run <= 0; role <= 0; od <= 0; d1 <= 0; d2 <= 0; d3 <= 0; k <= 0; map <= 16'h3210;
      pc <= 0; t <= 0; o <= 0; sa <= 0; sb <= 0; c <= 0; x <= 0; y <= 0;
      f <= 0; b <= 0; lst <= 0; rs <= 0; ended <= 0; synced <= 0; muted <= 0;
      fault <= 0; late <= 0; ovf <= 0; far <= 0; old <= 0;
      busy <= 0; fresh <= 0; armed <= 0; kind <= 0; tgt <= 0; ln <= 0; ln2 <= 0; tosel <= 0;
      v <= 0; v2 <= 0; tog <= 0; rel <= 0; wired <= 0; hard <= 0; chk <= 0; lsb <= 0; strm <= 0;
      drv_oe <= 0; drv_val <= 0;
`ifdef FORMAL
    end else if (f_load) begin
      {o, x[0], lst, role, od, d1, d2, d3, map, t, sa, sb, c, f, ended, drv_oe, drv_val} <= f_init;
      run <= 1'b1; busy <= 1'b0; bst <= 1'b0; late <= 1'b0; muted <= 1'b0; synced <= 1'b0; far <= 1'b0; old <= 1'b0;
`endif
    end else begin
      // new errors win over a clear in the same cycle
      if (clr_flags) begin fault <= 0; late <= 0; ovf <= 0; end
      if (tx_lost) ovf <= 1'b1;

      // T never lags by more than 2^14 clocks, so signed comparison stays valid. A deadline counted from a T
      // that was moved for this may have passed unnoticed: `old` makes it LATE.
      if (age[15:14] == 2'b01) begin t <= t + 16'd1; old <= 1'b1; end
      far <= age[15] && !(&age[14:10]);

      // ---------------- event unit: every clock ----------------
      if (busy) begin
        fresh <= 1'b0;
        if (!d_nowl[15]) armed <= 1'b1;
        if (bst) begin
          smp <= {smp[1:0], btake && bclk};
          if (bgo) begin
            t <= bclk ? now : t; tgt <= now + bdt; phase <= 1'b0; if (bclk) old <= 1'b0;
            bs <= bstop ? B_DRAIN : B_RUN;
            if (!bclk && lck == blead) late <= 1'b1;         // the clock has started without us
          end else if (bs == B_START && due) tgt <= now;     // waiting for data, however long: stay due
          if (bedge) begin
            t <= bclk ? now : nowl; tgt <= tgt + bdt; phase <= !phase; old <= 1'b0;
            if (bclk) begin drv_val[ln] <= level; drv_oe[ln] <= !(od[ln] && level); end
            if (phase) nd <= bfin ? 4'd7 : nd - 4'd1;
            if (bfin) begin
              if (!bstm || bstop) bs <= B_DRAIN;
              else if (bclk && need) begin bs <= B_START; tgt <= now; end   // the clock pauses for data
            end
          end
          if (bput) begin
            drv_val[bln] <= bbit; drv_oe[bln] <= !(od[bln] && bbit);
            o <= lsb ? {1'b0, o[15:1]} : {o[14:0], 1'b0};
          end
          // The byte is used up once its last bit has been driven: fetch the next one now
          if (bstm && bedge && nd == (bcpha ? 4'd0 : 4'd1) && phase == !bcpha) need <= 1'b1;
          else if (bpull) begin
            if (lst) begin ended <= 1'b1; o <= {16{rs}}; need <= 1'b0; end
            else if (tx_valid) begin
              o <= {tx_data[7:0], tx_data[7:0]}; lst <= tx_data[8]; rs <= tx_data[9]; need <= 1'b0;
            end else if (!bclk) begin o <= 16'd0; need <= 1'b0; end
          end
          if (bsamp) begin
            sa <= lsb ? {lda, sa[15:1]} : {sa[14:0], lda};
            sb <= lsb ? {ldb, sb[15:1]} : {sb[14:0], ldb};
            b  <= ldb;
            ns <= (ns == 4'd0) ? 4'd7 : ns - 4'd1;
            if (bstm && ns == 4'd0) begin pusha <= 1'b1; pushb <= 1'b1; end
          end
          if (pusha) pusha <= 1'b0; else if (pushb) pushb <= 1'b0;
          if (deliver && rx_full) ovf <= 1'b1;
          if (bs == B_DRAIN && smp == 3'd0 && !pusha && !pushb) begin
            busy <= 1'b0; bst <= 1'b0; if (bstm) f <= 1'b1;
          end
          if (bquit) begin                                   // the end line rose
            if (pusha || pushb) bs <= B_DRAIN;               // hand over the last byte first
            else begin busy <= 1'b0; bst <= 1'b0; end
            f <= 1'b1; synced <= 1'b1; t <= nowl; old <= 1'b0;
            if (talks) drv_oe[bln] <= 1'b0;                  // another target may be next
            if (ns != 4'd7) fault <= 1'b1;                   // in the middle of a byte
          end
        end else case (kind)
          K_DRIVE: if (due) begin
            drv_val[ln] <= v;
            drv_oe[ln]  <= !rel && !(od[ln] && v);
            if (hard && (old || (fresh && d_now != 0))) late <= 1'b1;
            if (chk) begin t <= now; old <= 1'b0; end      // an edge: T is when it really happened, as the others see it
            if (wired) kind <= K_WAIT; else busy <= 1'b0;
          end
          K_SAMPLE: if (duel) begin
            if (hard && (old || (fresh && d_nowl != 0))) late <= 1'b1;
            if (chk) f <= (l1 != v);
            else begin
              b <= l1;
              if (strm) sb <= lsb ? {l1, sb[15:1]} : {sb[14:0], l1};
              else      sa <= lsb ? {l1, sa[15:1]} : {sa[14:0], l1};
            end
            busy <= 1'b0;
          end
          K_WAIT: if (hit1) begin
            t <= nowl; busy <= 1'b0; old <= 1'b0;
            if (tosel != 0) f <= 1'b0;
            if (missed) late <= 1'b1;
          end else if (tmo) begin
            t <= nowl; busy <= 1'b0; old <= 1'b0; f <= 1'b1;
          end
          default: if (hit1 || hit2) begin          // K_OFFER
            t <= nowl; busy <= 1'b0; old <= 1'b0; synced <= 1'b1; f <= !hit1;
            if (missed) late <= 1'b1;
          end
        endcase
      end

      // ---------------- instruction slot ----------------
      if (ex) begin
        pc <= pc + 10'd1;
        // fields shared by all timed instructions
        ln <= ir[9:8]; v <= ir[5]; tosel <= 2'd0; tgt <= t_next; hard <= (ir[7:6] != 0);
        rel <= 1'b0; wired <= 1'b0; chk <= 1'b0; lsb <= ir[5]; strm <= ir[10];
        case (op)
          4'd0: case (ir[7:4])
            4'd1: begin run <= 1'b0; drv_oe <= 4'd0; end                       // HALT
            4'd2: if (acts && (age[15] ? (age[14:0] > 15'h7FF7) : 1'b1))       // ANC
                    begin t <= now + 16'd8; old <= 1'b0; end
            4'd3: if (act == 2'd2 || act == role) begin                        // CLR
                    lst <= 0; rs <= 0; ended <= 0; muted <= 0; synced <= 0; end
            4'd4: if (acts) fault <= 1'b1;                                     // FAULT
            4'd5: if (acts && f) begin muted <= 1'b1; drv_oe <= 4'd0; end      // QUIT
            default: ;
          endcase
          4'd1: begin                                                          // EDGE
            if (mine) begin
              t <= t_next; busy <= 1'b1; fresh <= 1'b1; armed <= 1'b0;
              kind <= K_DRIVE; wired <= ir[4]; chk <= 1'b1;
            end else if (synced) synced <= 1'b0;
            else begin
              busy <= 1'b1; fresh <= 1'b1; armed <= 1'b0; kind <= K_WAIT;
              tgt <= t; tosel <= ir[3:2];
              if (ir[3:2] != 2'd0 && old) late <= 1'b1;        // a timeout from a T that has moved
            end
          end
          4'd2: begin                                                          // SET / REL
            t <= t_next; rel <= ir[4];
            if (mine) begin busy <= 1'b1; fresh <= 1'b1; armed <= 1'b0; kind <= K_DRIVE; end
          end
          4'd3: begin                                                          // PUT
            t <= t_next; v <= put_bit;
            if (mine) begin
              busy <= 1'b1; fresh <= 1'b1; armed <= 1'b0; kind <= K_DRIVE;
              if (ir[4:3] == 0) o <= ir[5] ? {1'b0, o[15:1]} : {o[14:0], 1'b0};
            end
          end
          4'd4, 4'd5: begin                                                    // GET, CHK
            t <= t_next; chk <= op[0];
            busy <= 1'b1; fresh <= 1'b1; armed <= 1'b0; kind <= K_SAMPLE;
          end
          4'd6: begin                                                          // OFFER
            if (mine) f <= ended;
            else begin
              busy <= 1'b1; fresh <= 1'b1; armed <= 1'b0; kind <= K_OFFER; tgt <= t;
              ln2 <= ir[7:6]; v2 <= ir[4]; tog <= ir[3];
            end
          end
          4'd7: begin
            if (is_pull && mine) begin                                         // PULL
              if (ir[7]) f <= !lst && !tx_valid;                               // nb: was there nothing?
              if (lst) begin ended <= 1'b1; o <= {16{rs}}; end
              else if (tx_valid) begin
                o <= {tx_data[7:0], tx_data[7:0]}; lst <= tx_data[8]; rs <= tx_data[9];
              end else o <= 16'd0;
            end
            if (deliver && rx_full) ovf <= 1'b1;                               // PUSH
          end
          4'd9: begin                                                          // ALU
            // T has moved, so whatever is computed from it is not what the others get
            if (acts && old && (ir[3:1] == 3'd7 || (ir[6:4] == 3'd7 && ir[9:7] != 3'd0))) late <= 1'b1;
            if (ir[9:7] == 3'd5 || ir[9:7] == 3'd6) f <= acts && alu_f;
            else if (acts) case (ir[6:4])
              3'd0: o <= alu_y; 3'd1: sa <= alu_y; 3'd2: sb <= alu_y; 3'd3: c <= alu_y;
              3'd4: x <= alu_y; 3'd5: y <= alu_y; 3'd6: k <= alu_y; default: begin t <= alu_y; old <= 1'b0; end
            endcase
          end
          4'd10: case (ir[11:9])                                               // LDI
              3'd0: o  <= ir[8] ? {ir[7:0], o[7:0]}  : {8'd0, ir[7:0]};
              3'd1: sa <= ir[8] ? {ir[7:0], sa[7:0]} : {8'd0, ir[7:0]};
              3'd2: sb <= ir[8] ? {ir[7:0], sb[7:0]} : {8'd0, ir[7:0]};
              3'd3: c  <= ir[8] ? {ir[7:0], c[7:0]}  : {8'd0, ir[7:0]};
              3'd4: x  <= ir[8] ? {ir[7:0], x[7:0]}  : {8'd0, ir[7:0]};
              3'd5: y  <= ir[8] ? {ir[7:0], y[7:0]}  : {8'd0, ir[7:0]};
              3'd6: k  <= ir[8] ? {ir[7:0], k[7:0]}  : {8'd0, ir[7:0]};
              default: begin t <= ir[8] ? {ir[7:0], t[7:0]} : {8'd0, ir[7:0]}; old <= 1'b0; end
            endcase
          4'd12, 4'd13, 4'd14, 4'd15: begin                                    // branches
            if (ir[13:10] == 4'd5) c <= c - 16'd1;
            if (taken) pc <= ir[9:0];
          end
          4'd8, 4'd11: begin                                                   // STREAM, BURST
            busy <= 1'b1; bst <= 1'b1; bs <= B_START; bstm <= !op[0]; bclk <= acts;
            bcpha <= ir[11]; blead <= ir[5]; bda <= ir[4:3]; bdb <= ir[2:1]; lsb <= ir[0];
            bdt <= dv[{ir[7:6], 4'd0} +: 16]; tgt <= t;
            phase <= 1'b0; need <= 1'b0; pusha <= 1'b0; pushb <= 1'b0; smp <= 3'd0;
            nd <= op[0] ? c[3:0] - 4'd1 : 4'd7; ns <= op[0] ? c[3:0] - 4'd1 : 4'd7;
          end
          default: ;
        endcase
      end

      // ---------------- host ----------------
      if (cfg_we) case (cfg_addr)
        3'd0: begin
          run <= cfg_wd[0]; role <= cfg_wd[2:1]; od <= cfg_wd[7:4];
          busy <= 0; bst <= 0; drv_oe <= 0; t <= now; far <= 0; old <= 0;
          f <= 0; lst <= 0; rs <= 0; ended <= 0; synced <= 0; muted <= 0;
        end
        3'd1: pc  <= cfg_wd[9:0];
        3'd2: map <= cfg_wd;
        3'd3: d1  <= cfg_wd;
        3'd4: d2  <= cfg_wd;
        3'd5: d3  <= cfg_wd;
        3'd6: k   <= cfg_wd;
        default: y <= cfg_wd;
      endcase
    end
  end

`ifdef FORMAL
  // every register in this module, for the proofs in formal/
  assign f_state = {run, role, od, d1, d2, d3, k, map, pc, t, o, sa, sb, c, x, y,
      f, b, lst, rs, ended, synced, muted, fault, late, ovf, far, old,
      busy, fresh, armed, kind, tgt, ln, ln2, tosel, v, v2, tog, rel, wired, hard, chk, lsb, strm,
      bst, bstm, bcpha, blead, bclk, bs, bda, bdb, bdt, phase, need, pusha, pushb, nd, ns, smp,
      drv_oe, drv_val};
  assign f_key = {b, lst, x[0], o, c, d3, d2, d1, map, sb, sa, t, synced, muted, ended, f, late, busy, run, role, od[0], 1'b0, bst};
`endif

  always @* case (cfg_addr)
    3'd0: cfg_rd = {8'd0, od, 1'b0, role, run};
    3'd1: cfg_rd = {6'd0, pc};
    3'd2: cfg_rd = map;
    3'd3: cfg_rd = d1;
    3'd4: cfg_rd = d2;
    3'd5: cfg_rd = d3;
    3'd6: cfg_rd = k;
    default: cfg_rd = t;
  endcase
endmodule
