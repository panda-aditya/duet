`default_nettype none
`timescale 1ns / 1ps

// Pads are modelled as wires with pull-ups, or pull-downs. Tests drive ext_oe/ext_val as the outside world.
// Two strong drivers disagreeing on a pin raises `contention`.
module tb ();
`ifdef DUMP
  initial begin $dumpfile("tb.fst"); $dumpvars(0, tb); end
`endif
  reg clk, rst_n, ena;
  reg [7:0] ui_in, ext_oe, ext_val;
  wire [7:0] uo_out, uio_out, uio_oe;
  wire [7:0] low   = (uio_oe & ~uio_out) | (ext_oe & ~ext_val);
  wire [7:0] high  = (uio_oe &  uio_out) | (ext_oe &  ext_val);
  reg  [7:0] pull_down = 8'd0;            // these have a resistor to ground instead
  wire [7:0] pads  = ~(low | (pull_down & ~high));
  wire [7:0] contention = low & high;

  tt_um_panda_aditya_duet user_project (
      .ui_in(ui_in), .uo_out(uo_out), .uio_in(pads), .uio_out(uio_out), .uio_oe(uio_oe),
      .ena(ena), .clk(clk), .rst_n(rst_n));
endmodule
