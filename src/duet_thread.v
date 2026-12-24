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
    // FIFOs. TX word: {restart, last, byte}; RX word: {first of a frame, stream, byte}
    input  wire        tx_valid,
    input  wire [9:0]  tx_data,
    output wire        tx_pop,
    input  wire        tx_whole,      // the queue holds the end of a message, or is full
    input  wire        rx_full,
    input  wire        rx_tight,      // room for one word at most
    output wire        rx_push,
    output wire [9:0]  rx_data,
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

  // ---- frame unit state (self-clocked frames with bit stuffing, see docs/isa.md) -------
  reg        cst;            // the event in progress is a frame
  reg        cmore, cnrzi, cpair, cflag, cquiet, cparty;   // from the instruction
  // sending
  reg        cask, cnb, cpre, cfirst;   // looking for a message in the queue; not waiting for one; idle not driven
                                   // yet; nothing sent yet
  reg        csend, chdr, cfin;    // still sending; in a flag, which is not stuffed; it is the closing one
  reg        clvl;                 // level of the line
  reg [4:0]  cn;                   // bits left in o
  reg [2:0]  cones;                // ones in a row
  reg [1:0]  ctail;
  // receiving: everyone does, the sender too
  reg        crun, cidle, cdone;   // sampling; both lines low, waiting for idle; the frame is over
  reg [14:0] cph;                  // clocks to the next sample
  reg        clast, cprev, chunt;  // the line a clock ago, and at the last sample; not yet aligned to bytes
  reg [2:0]  rones, rn;
  reg        cany, cbad, cpush, cpfirst, cwide;
  // Bits wait here until it is sure that they are data: the last one of a pair's frame may be stretched into
  // two, and with flags the last six are the beginning of the closing flag.
  reg [5:0]  chold; reg [2:0] chn;
  reg        clz, clost;           // both lines low a clock ago; a frame began before we listened for it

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

  wire [15:0] d_now  = now - tgt;
  wire        due    = !d_now[15];

  // PULL waits for the host unless it is non-blocking or the frame has ended
  wire is_pull = (op == 4'd7) && !ir[9];
  wire is_push = (op == 4'd7) &&  ir[9];
  wire pull_stall = is_pull && mine && !lst && !tx_valid && !ir[7];
  wire ex = go && !pull_stall;
  wire       is_flag = ir[2] && !ir[3];   // a frame between flags; both bits: a pair, and quiet
  wire [1:0] ln_x = ir[9:8] ^ 2'd1;       // a frame's second line is the other one of its pair
  wire [3:0] p_ir = map[{ir[9:8], 2'b00} +: 4];
  wire       lnow = lines[p_ir];

  // A burst moves bytes to and from the queues itself. The thread is busy then, so the
  // instruction slot and the burst never want a queue in the same cycle.
  wire   bpull   = busy && bst && need && talks;
  wire   bpusha  = busy && bst && pusha;
  wire   bpushb  = busy && bst && pushb && !pusha;
  wire   ctick   = busy && cst && csend && due            // the sender's next bit begins
                       && !cask;
  wire   cpull   = busy && cst && need && csend;
  // A frame takes its message from the queue once all of it is there. The first byte is the header.
  wire   chead   = busy && cst && csend && cask && due && tx_whole && tx_valid;
  assign tx_pop  = (ex && is_pull && mine && !lst && tx_valid) || ((bpull || (cpull && cmore && !ctick)) && !lst && tx_valid)
                || (chead && !cflag);
  wire   deliver = (ex && is_push && !muted && (act != role))
                || (bpusha && !muted && role != 2'd0) || (bpushb && !muted && role != 2'd1)
                || (busy && cst && cpush && !muted && role != {1'b0, cparty} && !(cquiet && talks));
  // A frame leaves the last place free, for what the program pushes about it: whoever acknowledges a frame can still say so.
  wire        rx_no   = (busy && cst) ? rx_tight : rx_full;
  assign rx_push = deliver && !rx_no;
  wire        s_b   = busy ? bpushb : act[0];
  wire [15:0] s_sel = s_b ? sb : sa;
  assign rx_data = {busy && cst && cpfirst, (busy && cst) ? cparty : s_b,
                    (busy ? (lsb || cst) : ir[8]) ? s_sel[15:8] : s_sel[7:0]};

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
  wire [15:0] d_nowl = nowl - tgt;
  wire        duel   = !d_nowl[15] || armed;

  wire [3:0] p1 = map[{ln,  2'b00} +: 4];
  wire [3:0] p2 = map[{ln2, 2'b00} +: 4];
  wire l1 = lines[p1];
  wire l2 = lines[p2];
  wire [15:0] d_to  = d_nowl - dv[{tosel, 4'd0} +: 16];
  wire [15:0] t_to  = tgt + dv[{tosel, 4'd0} +: 16];           // T after a timeout: the deadline, however late we look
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

  // ---- frame unit conditions ------------------------------------------------
  // over d1 clocks after T; on the first look, over 8 bits: a sync that began two bits after T is over
  wire [15:0] d_lim  = age + ~(fresh ? {bdt[12:0], 3'd3} : d1);     // what we look at is 3 clocks old
  wire        cover_ = old || (!d_lim[15] && !(fresh && bdt[15:12] != 4'd0));
  wire [2:0]  clim   = cflag ? 3'd5 : 3'd6;                   // so many ones, then a stuffed 0
  // a 0 that is owed to the last bits of the frame goes out before the closing flag
  wire        cstuff = (cones == clim) && (!chdr || (cfin && cn == 5'd8));
  wire        cbit   = cstuff ? 1'b0 : (cn != 5'd0 && !cpre) ? o[0] : 1'b1;
  wire        cnext  = cnrzi ? (clvl ^ !cbit) : cbit;
  wire        ctrans = l1 != clast;                           // an edge: the next sample is half a bit from here
  // crun stays set after a closing flag, which may open the next frame too: its first bits wait in chold.
  wire        clstn  = busy && cst && !cdone;
  wire        cskew  = cpair && !l1 && !l2 && !clz;           // both low since this clock: may be skew, so look again
  wire        csamp  = crun && !cidle && !ctrans && (cph == 15'd0) && !cskew;
  wire [14:0] chalf  = {1'b0, bdt[14:1]} - 15'd1;
  wire        rbit   = cnrzi ? (l1 == cprev) : l1;
  wire        cse0   = cpair && !l1 && !l2;
  wire        cflg   = cflag && (rones == 3'd6) && !rbit;     // six ones and a 0: a flag
  wire        cdata  = csamp && !cse0 && !cflg && (rones < clim) && !chunt;
  wire        cfull  = chn == (cflag ? 3'd6 : 3'd1);
  wire        ctake  = clstn && ((cdata && cfull) || (csamp && cse0 && !chunt && chn[0] && rn == 3'd7));
  wire        cbit_r = cflag ? chold[5] : chold[0];
  wire [15:0] sa_c   = {cbit_r, sa[15:1]};
  wire        cwrong = cbad || chunt || !cany || rn != 3'd0;  // not a whole number of bytes
  wire        cpid   = sb[3:0] == ~sb[7:4];                   // a pair's first byte checks itself
  // the next frame instruction goes on where the last one stopped
  wire        ccont  = is_flag && !mine && crun && cflag && !chunt && (ir[9:8] == ln) && (ir[4] == cnrzi);
  wire        timed  = (op != 4'd0 && op <= 4'd6) || is_burst || (op == 4'd0 && ir[7]);

  // An observer that finds the line already there on its first look, after T, came too late to know
  // when the edge was: its T may be wrong.
  wire        missed = fresh && d_nowl != 16'd0;

  always @(posedge clk) begin
    if (!rst_n) begin
      bst <= 0; bstm <= 0; bcpha <= 0; blead <= 0; bclk <= 0; bs <= 0; bda <= 0; bdb <= 0; bdt <= 0;
      phase <= 0; need <= 0; pusha <= 0; pushb <= 0; nd <= 0; ns <= 0; smp <= 0;
      cst <= 0; cmore <= 0; cnrzi <= 0; cpair <= 0; cflag <= 0; cquiet <= 0; cparty <= 0; csend <= 0; cask <= 0; cnb <= 0; cpre <= 0; cwide <= 0; cfirst <= 0; chdr <= 0; cfin <= 0;
      clvl <= 0; cn <= 0; cones <= 0; ctail <= 0; crun <= 0; cidle <= 0; cdone <= 0; cph <= 0; clast <= 0;
      cprev <= 0; chunt <= 0; rones <= 0; rn <= 0; cany <= 0; cbad <= 0; cpush <= 0; cpfirst <= 0; chold <= 0; chn <= 0; clz <= 0; clost <= 0;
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
      cst <= 1'b0; csend <= 1'b0; crun <= 1'b0; cidle <= 1'b0; clost <= 1'b0; y <= 16'hA001;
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
        if (cst) begin
          // ---- sending ----
          if (ctick) begin
            tgt <= ((cfirst && !cpre) ? now : tgt) + bdt; cpre <= 1'b0; if (!cpre) cfirst <= 1'b0;
            if (cpre) begin                                   // one bit of idle, one bit after T or as soon as we can
              drv_val[ln] <= cnext; drv_oe[ln] <= !(od[ln] && cnext);
              if (cpair) begin drv_val[ln2] <= !cnext; drv_oe[ln2] <= !(od[ln2] && !cnext); end
            end else if (cstuff || cn != 5'd0 || cflag) begin          // a bit, a stuffed 0, or idle after the closing flag
              clvl <= cnext; drv_val[ln] <= cnext; drv_oe[ln] <= !(od[ln] && cnext);
              if (cpair) begin drv_val[ln2] <= !cnext; drv_oe[ln2] <= !(od[ln2] && !cnext); end
              cones <= cbit ? cones + 3'd1 : 3'd0;
              if (!cstuff) begin
                if (cn == 5'd0) begin csend <= 1'b0; if (need) late <= 1'b1; end
                else begin
                  o <= {1'b0, o[15:1]}; cn <= cn - 5'd1;
                  if (cn == 5'd1) begin chdr <= 1'b0; need <= !cfin; end
                end
              end
            end else begin                                    // the end of a pair: two bits of both low, one of idle
              if (need) begin late <= 1'b1; need <= 1'b0; end // the next byte did not come in time
              ctail <= ctail + 2'd1;
              if (ctail == 2'd3) begin csend <= 1'b0; drv_oe[ln] <= 1'b0; drv_oe[ln2] <= 1'b0; end
              else begin drv_val[ln] <= (ctail == 2'd2); drv_val[ln2] <= 1'b0; drv_oe[ln] <= 1'b1; drv_oe[ln2] <= 1'b1; end
            end
            if (cfirst && !cpre && tosel != 2'd0 && cover_) late <= 1'b1;   // the others have given up on us
          end else if (csend && cask) begin
            if (chead) begin
              cask <= 1'b0;
              if (!cflag) begin o[15:8] <= tx_data[7:0]; lst <= tx_data[8]; rs <= tx_data[9]; end
            end else if (due && cnb) begin cask <= 1'b0; cmore <= 1'b0; end
            else if (due) tgt <= now;                         // waiting for the host, however long: stay due
          end else if (cpull) begin
            if (lst || !cmore) begin
              need <= 1'b0;
              if (cflag) begin o <= 16'h007E; cn <= 5'd8; chdr <= 1'b1; cfin <= 1'b1; end
            end else if (tx_valid) begin
              o <= {8'd0, tx_data[7:0]}; cn <= 5'd8; lst <= tx_data[8]; rs <= tx_data[9]; need <= 1'b0;
            end
          end
          // ---- receiving: the start, and giving up ----
          cpush <= 1'b0; if (fresh) cwide <= cover_;
          if (cpush && deliver && rx_no) begin ovf <= 1'b1; cbad <= 1'b1; end      // lost: don't accept the frame
          // the others may be past a sync that we have not seen, or may have given up
          if (fresh && cover_ && tosel != 2'd0 && !csend && !cflag) late <= 1'b1;
          if (clstn && !crun) begin
            // a sender listens from its first bit on
            if ((csend ? !cfirst : duel) && (cflag || !l1)) begin        // flags are found at any time, a sync only from idle
              crun <= 1'b1; cprev <= cflag ? l1 : 1'b1; cph <= chalf;
              chunt <= 1'b1; rones <= 3'd0; rn <= 3'd0; chn <= 3'd0;
              if (cflag ? clost : (fresh && cover_)) late <= 1'b1;
              clost <= 1'b0;
            end else if (!csend && tmo) begin cdone <= 1'b1; crun <= 1'b0; cidle <= 1'b0; t <= t_to; old <= 1'b0; f <= 1'b1; b <= 1'b0; x <= 16'd0; sa <= 16'd0; sb <= 16'd0; end      // nobody has sent anything
          end
          if (cdone && !csend && !cpush) begin busy <= 1'b0; cst <= 1'b0; end
        end else if (bst) begin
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
            t <= t_to; busy <= 1'b0; old <= 1'b0; f <= 1'b1;
          end
          default: if (hit1 || hit2) begin          // K_OFFER
            t <= nowl; busy <= 1'b0; old <= 1'b0; synced <= 1'b1; f <= !hit1;
            if (missed) late <= 1'b1;
          end
        endcase
      end

      // ---------------- frame unit: the sampler, also between two frames that share a flag ----------------
      clast <= l1; clz <= !l1 && !l2;
      if (cidle) begin                                        // both low. After 8 bits of it B is set: a USB reset
        if ((l1 || l2) && !cpush) begin
          cidle <= 1'b0; crun <= 1'b0;
          if (!cany && !b && cfirst) begin cbad <= 1'b0; cwide <= 1'b0; end       // no frame at all: go on looking
          else begin                                          // only the pair's idle level ends a frame well
            cdone <= 1'b1; t <= nowl; old <= 1'b0; f <= b || cwrong || !cpid || l2;
            if (b || cwrong || !cpid || l2) begin x <= 16'd0; sa <= 16'd0; sb <= 16'd0; end
          end
        end else if (cph == 15'd0) begin
          cph <= bdt[14:0] - 15'd1;
          if (rones == 3'd7) b <= 1'b1; else rones <= rones + 3'd1;
        end else cph <= cph - 15'd1;
      end else if (crun) begin
        cph <= ctrans ? chalf : csamp ? bdt[14:0] - 15'd1 : cph - {14'd0, cph != 15'd0};
        if (ctrans && chunt && !cflag) cprev <= clast;        // we may have joined in the middle of the sync
      end
      if (csamp) begin
        cprev <= l1; if (clstn) b <= rbit;
        rones <= !rbit ? 3'd0 : (rones == 3'd7) ? 3'd7 : rones + 3'd1;
        // whatever ends badly leaves F set, and X, SA and SB at 0
        if (cse0) begin
          cidle <= 1'b1; rones <= 3'd0; b <= 1'b0;
          if (cnrzi && chn[0] && rn == 3'd0 && !chold[0]) cbad <= 1'b1;        // a stretched bit repeats the level: this was one more
        end
        else if (cflg) begin
          chn <= 3'd0; rn <= 3'd0; cbad <= 1'b0; chunt <= 1'b0;
          if (clstn && !chunt && cany) begin                  // it closes a frame, and may open another
            cdone <= 1'b1; t <= nowl; old <= 1'b0; f <= cwrong;
            if (cwrong) begin x <= 16'd0; sa <= 16'd0; sb <= 16'd0; end
          end else if (clstn) begin                           // less than a byte is no frame
            x <= 16'hFFFF;
            if (!chunt && tmo && !csend) begin cdone <= 1'b1; crun <= 1'b0; cidle <= 1'b0; t <= t_to; old <= 1'b0; f <= 1'b1; b <= 1'b0; x <= 16'd0; sa <= 16'd0; sb <= 16'd0; end
          end
        end else if (rones >= clim) begin                     // here belongs a stuffed 0
          // Seven ones never come inside a frame: the sender gave up, or it was noise and the line is idle again.
          if (rbit && (!cflag || rones == 3'd6)) begin
            if (!clstn) crun <= 1'b0;
            else if (cflag && (chunt || !cany)) begin chunt <= 1'b1; chn <= 3'd0; rn <= 3'd0; end
            else if (cpair && l1 && !cany && cfirst) begin crun <= 1'b0; cbad <= 1'b0; cwide <= 1'b0; end
            else begin cdone <= 1'b1; crun <= 1'b0; cidle <= 1'b0; t <= nowl; old <= 1'b0; f <= 1'b1; b <= 1'b0; x <= 16'd0; sa <= 16'd0; sb <= 16'd0; end
          end
        end else if (chunt && cflag) begin                    // after the timeout, a flag that has begun may still end
          rn <= tmo ? rn + {2'd0, !rbit} : 3'd0;
          if (tmo && !rbit && rn == 3'd7 && !csend) begin cdone <= 1'b1; crun <= 1'b0; cidle <= 1'b0; t <= t_to; old <= 1'b0; f <= 1'b1; b <= 1'b0; x <= 16'd0; sa <= 16'd0; sb <= 16'd0; end
        end else if (chunt) begin
          if (rbit) begin                                     // the end of the sync
            chunt <= 1'b0; rn <= 3'd0; if (cwide && rn < 3'd5) cbad <= 1'b1;
          end else if (rn != 3'd7) rn <= rn + 3'd1;
          else begin cdone <= 1'b1; crun <= 1'b0; cidle <= 1'b0; t <= nowl; old <= 1'b0; f <= 1'b1; b <= 1'b0; x <= 16'd0; sa <= 16'd0; sb <= 16'd0; end                                  // a sync has seven 0s
        end else begin
          chold <= {chold[4:0], rbit}; if (!cfull) chn <= chn + 3'd1;
          if (!clstn && cfull) begin crun <= 1'b0; clost <= 1'b1; end      // the program is not back in time
        end
      end
      if (csamp && cpair && l1 && l2 && !chunt) cbad <= 1'b1;      // nobody sends that
      if (ctake) begin
        sa <= sa_c; rn <= rn + 3'd1;
        if (cany || cflag) x <= {1'b0, x[15:1]} ^ ((x[0] ^ cbit_r) ? y : 16'd0);
        if (rn == 3'd7) begin
          cpush <= 1'b1; cpfirst <= !cany; cany <= 1'b1;
          if (!cany) sb <= {sb[7:0], sa_c[15:8]};             // the last two frames' first bytes
        end
      end
      // only idle ones since we looked for a flag, and none has begun
      if (clstn && crun && cflag && chunt && !csend && tmo && rones == 3'd7 && l1 == cprev) begin cdone <= 1'b1; crun <= 1'b0; cidle <= 1'b0; t <= t_to; old <= 1'b0; f <= 1'b1; b <= 1'b0; x <= 16'd0; sa <= 16'd0; sb <= 16'd0; end
      // we have sent it all, and a bit later still not heard the end of it
      if (clstn && !csend && !cfirst && due) begin cdone <= 1'b1; crun <= 1'b0; cidle <= 1'b0; t <= nowl; old <= 1'b0; f <= 1'b1; b <= 1'b0; x <= 16'd0; sa <= 16'd0; sb <= 16'd0; end

      // ---------------- instruction slot ----------------
      if (ex) begin
        pc <= pc + 10'd1;
        // fields shared by all timed instructions
        if (timed) begin
          ln <= ir[9:8]; if (!(op == 4'd0 && ccont)) crun <= 1'b0;
          if (op != 4'd0 || mine || !is_flag || ir[9:8] != ln) clost <= 1'b0;
        end
        v <= ir[5]; tosel <= 2'd0; tgt <= t_next; hard <= (ir[7:6] != 0);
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
            4'd8, 4'd9, 4'd10, 4'd11, 4'd12, 4'd13, 4'd14, 4'd15: begin        // FRAME
              busy <= 1'b1; fresh <= 1'b1; armed <= 1'b0; cst <= 1'b1; tgt <= mine ? t_next : t; ln2 <= ln_x;
              bdt <= ir[6] ? d3 : d2; tosel <= {1'b0, ir[0]}; cmore <= ir[5]; cask <= ir[5] && mine; if (ir[5]) lst <= 1'b0; cnb <= ir[1]; cnrzi <= ir[4]; cpair <= ir[3]; cflag <= is_flag; cquiet <= ir[2] && ir[3]; cparty <= ir[10];
              if (mine) o[7:0] <= is_flag ? 8'h7E : 8'h80;       // the flag, or the sync
              csend <= mine; cpre <= 1'b1; cfirst <= 1'b1; cwide <= 1'b0; chdr <= is_flag; cfin <= 1'b0; cn <= is_flag ? 5'd8 : 5'd16; cones <= 3'd0; ctail <= 2'd0;
              clvl <= !is_flag || lnow; need <= 1'b0;
              cidle <= 1'b0; cdone <= 1'b0; cany <= 1'b0; cbad <= 1'b0; cpush <= 1'b0; x <= 16'hFFFF;
              if (ir[0] && old) late <= 1'b1;                  // a timeout from a T that has moved
            end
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
          busy <= 0; bst <= 0; cst <= 0; csend <= 0; crun <= 0; cidle <= 0; clost <= 0; drv_oe <= 0; t <= now; far <= 0; old <= 0;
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
      cst, cmore, cnrzi, cpair, cflag, cquiet, cparty, csend, cask, cnb, cpre, cwide, cfirst, chdr, cfin, clvl, cn, cones, ctail, crun, cidle, cdone, cph,
      clast, cprev, chunt, rones, rn, cany, cbad, cpush, cpfirst, chold, chn, clz, clost,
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
