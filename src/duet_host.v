/*
 * Duet: host port. SPI mode 0, MSB first, oversampled by clk (hsck <= clk/8).
 * SPDX-License-Identifier: Apache-2.0
 *
 * Header (16 bits): {write, space[2:0], thread[1:0], addr[9:0]}, then 16-bit words.
 * Writes: every word goes to addr, addr+1, ... (FIFO spaces ignore addr).
 * Reads: one dummy word, then data words.
 * Spaces: 0 program, 1 thread config, 2 TX FIFO (write), 3 RX FIFO (read), 4 status.
 */
`default_nettype none

module duet_host (
    input  wire        clk,
    input  wire        rst_n,
    input  wire        hsck, hcs_n, hmosi,
    output wire        hmiso,
    // program memory
    output reg         mem_req,
    output reg         mem_we,
    output reg  [9:0]  mem_addr,
    output reg  [15:0] mem_wd,
    input  wire        mem_ack,        // request accepted
    input  wire        mem_rv,         // read data valid
    input  wire [15:0] mem_rd,
    // threads
    output wire [1:0]  tid,
    output wire [2:0]  cfg_addr,
    output wire        cfg_we,
    output wire        tx_we,
    output wire        clr_we,
    output wire        rx_pop,
    output wire [15:0] wd,
    input  wire [15:0] cfg_rd,
    input  wire [15:0] rx_rd,          // {valid, 6'b0, stream, byte}
    input  wire [15:0] st_rd
);
  reg [2:0] ck; reg [1:0] cs, mo;
  always @(posedge clk)
    if (!rst_n) begin ck <= 0; cs <= 2'b11; mo <= 0; end
    else begin ck <= {ck[1:0], hsck}; cs <= {cs[0], hcs_n}; mo <= {mo[0], hmosi}; end
  wire rise = ck[1] && !ck[2] && !cs[1];

  reg  [15:0] sh, hdr, out, hold;
  reg  [3:0]  n;
  reg         have_hdr, have_dummy, load, shown;
  wire [15:0] word = {sh[14:0], mo[1]};
  wire        done = rise && (n == 4'd15);
  wire        wr   = hdr[15];
  wire [2:0]  sp   = hdr[14:12];

  assign hmiso    = out[15];
  assign tid      = hdr[11:10];
  assign cfg_addr = hdr[2:0];
  assign wd       = word;
  wire   wstrobe  = done && have_hdr && wr;
  assign cfg_we   = wstrobe && sp == 3'd1;
  assign tx_we    = wstrobe && sp == 3'd2;
  assign clr_we   = wstrobe && sp == 3'd4;
  // Drop a word only once the host has seen all of it. `shown` matters: a byte that
  // arrives while an empty word is being shifted out must stay in the queue.
  assign rx_pop   = done && have_dummy && !wr && sp == 3'd3 && shown;

  always @(posedge clk) begin
    if (!rst_n) begin
      sh <= 0; hdr <= 0; out <= 0; hold <= 0; n <= 0; have_hdr <= 0; have_dummy <= 0; load <= 0; shown <= 0;
      mem_req <= 0; mem_we <= 0; mem_addr <= 0; mem_wd <= 0;
    end else begin
      load <= 1'b0;
      if (mem_ack) mem_req <= 1'b0;
      if (mem_rv)  hold <= mem_rd;
      if (cs[1]) begin
        n <= 0; have_hdr <= 0; have_dummy <= 0; out <= 0;
      end else if (rise) begin
        sh <= word; n <= n + 4'd1; out <= {out[14:0], 1'b0};
        if (done) begin
          if (!have_hdr) begin
            hdr <= word; have_hdr <= 1'b1;
            if (!word[15] && word[14:12] == 0) begin
              mem_req <= 1'b1; mem_we <= 1'b0; mem_addr <= word[9:0];
            end
          end else begin
            // the program port prefetches; the others are read as each word is loaded
            if (wr || have_dummy || sp == 0) hdr[9:0] <= hdr[9:0] + 10'd1;
            if (!wr) begin have_dummy <= 1'b1; load <= 1'b1; end
            if (sp == 0) begin
              mem_req <= 1'b1; mem_we <= wr; mem_wd <= word;
              mem_addr <= wr ? hdr[9:0] : hdr[9:0] + 10'd1;
            end
          end
        end
      end
      if (load) case (sp)
        3'd0: out <= hold;
        3'd1: out <= cfg_rd;
        3'd3: begin out <= rx_rd; shown <= rx_rd[15]; end
        default: out <= st_rd;
      endcase
    end
  end
endmodule
