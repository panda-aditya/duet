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
  // rst_n may change at any moment; the core has to leave reset in one and the same cycle everywhere
  reg [1:0] rs;
  always @(posedge clk) rs <= {rs[0], rst_n};
  duet_core core (
      .clk(clk), .rst_n(rs[1]),
      .hsck(ui_in[0]), .hcs_n(ui_in[1]), .hmosi(ui_in[2]), .hmiso(uo_out[0]),
      .irq(uo_out[1]),
      .bidir_in(uio_in), .bidir_out(uio_out), .bidir_oe(uio_oe),
      .aux_out(uo_out[4:2]), .aux_in(ui_in[7:3]), .dbg(uo_out[7:5]));
  wire _unused = &{ena, 1'b0};
endmodule
