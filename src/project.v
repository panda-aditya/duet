/*
 * Duet: Tiny Tapeout wrapper.
 * SPDX-License-Identifier: Apache-2.0
 */
`default_nettype none

module tt_um_panda_aditya_duet (
    input  wire [7:0] ui_in,
    output wire [7:0] uo_out,
    input  wire [7:0] uio_in,
    output wire [7:0] uio_out,
    output wire [7:0] uio_oe,
    input  wire       ena,
    input  wire       clk,
    input  wire       rst_n
);
  // rst_n may change at any moment. Reset starts at once, without a clock, and ends in step with it, so that the
  // core leaves it in one and the same cycle everywhere.
  reg [1:0] rs;
  always @(posedge clk or negedge rst_n) if (!rst_n) rs <= 2'b00; else rs <= {rs[0], 1'b1};
  // The core needs a clock to reset. Until then its registers may hold anything, so keep them off the pins.
  wire [7:0] oe; wire [2:0] aux;
  assign uio_oe = oe & {8{rs[1]}};
  assign uo_out[4:2] = aux | {3{!rs[1]}};
  duet_core core (
      .clk(clk), .rst_n(rs[1]),
      .hsck(ui_in[0]), .hcs_n(ui_in[1]), .hmosi(ui_in[2]), .hmiso(uo_out[0]),
      .irq(uo_out[1]),
      .bidir_in(uio_in), .bidir_out(uio_out), .bidir_oe(oe),
      .aux_out(aux), .aux_in(ui_in[7:3]), .dbg(uo_out[7:5]));
  wire _unused = &{ena, 1'b0};
endmodule
