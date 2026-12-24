"""
LibreLane plugin: run the IR-drop report with the SRAM's Metal4 as it is really drawn.

The SRAM's LEF blocks Metal4 (OBS) across its power columns, between the VDD! and VDDARRAY! pins.
There is no metal there in the GDS, and the power stripes have to cross it. Since OpenROAD 26.4 the
power-grid check takes such a blockage for metal, calls every crossing a short (PSM-0043) and stops:
https://github.com/TinyTapeout/ttihp-cmos5l-sram-example/issues/1 and /4. The idea of analysing a copy
without the blockage comes from the reports there; this is a separate implementation.

Project.IRDropReport replaces OpenROAD.IRDropReport. It
  1. compares the macro's GDS and LEF, and fails unless all Metal4 in the GDS belongs to a pin in the LEF,
     so that nothing real is hidden by dropping the blockage;
  2. makes a scratch database whose SRAMs have no Metal4 blockage (odb_sram_scratch.py);
  3. runs LibreLane's own IR-drop report on it: every power shape must still be connected.
The step has no outputs, so the scratch database goes nowhere else. Routing, DRC, LVS and the
delivered files use the PDK's own LEF and GDS, unedited.
SPDX-License-Identifier: Apache-2.0
"""
import os

from librelane.logging import info
from librelane.state import DesignFormat
from librelane.steps import Step, StepError
from librelane.steps.step import CompositeStep
from librelane.steps.odb import OdbpyStep
from librelane.steps.openroad import IRDropReport

HERE = os.path.dirname(os.path.abspath(__file__))
LAYER, GDS_LAYER = "Metal4", (50, 0)


def hidden_metal(name, lef, gds):
    """Area in um2 of the Metal4 in the GDS that no Metal4 pin in the LEF covers, and of all of it."""
    import klayout.db as kdb

    layout = kdb.Layout()
    layout.read(gds)
    cell = layout.cell(name)
    metal = kdb.Region(cell.begin_shapes_rec(layout.layer(*GDS_LAYER))).merged()
    pins, layer, in_pin = kdb.Region(), None, False
    for line in open(lef, encoding="utf8"):
        w = line.split()
        if w[:1] in (["PIN"], ["OBS"]):
            in_pin = w[0] == "PIN"
        elif w[:1] == ["LAYER"]:
            layer = w[1]
        elif w[:1] == ["RECT"] and in_pin and layer == LAYER:
            pins.insert(kdb.DBox(*map(float, w[1:5])).to_itype(layout.dbu))
    um2 = layout.dbu**2
    return (metal - pins).area() * um2, metal.area() * um2


@Step.factory.register()
class SramScratchView(OdbpyStep):
    id = "Project.SramScratchView"
    name = "Scratch Database With the SRAM's Metal4 As Drawn"
    outputs = [DesignFormat.ODB]

    def get_script_path(self):
        return os.path.join(HERE, "odb_sram_scratch.py")

    def get_command(self):
        cmd = super().get_command() + ["--layer", LAYER]
        for name in self.config["MACROS"]:
            cmd += ["--macro", name]
        return cmd

    def run(self, state_in, **kwargs):
        for name, macro in self.config["MACROS"].items():
            hidden, total = hidden_metal(name, str(macro.lef[0]), str(macro.gds[0]))
            info(f"{name}: {total:.1f} um2 of {LAYER} in the GDS, {hidden:.6f} um2 of it not in a LEF pin")
            if total == 0 or hidden != 0:
                raise StepError(f"{name}: the LEF's pins do not account for all {LAYER} in the GDS")
        return super().run(state_in, **kwargs)


@Step.factory.register()
class SramIRDropReport(CompositeStep):
    id = "Project.IRDropReport"
    name = "IR Drop Report With the SRAM's Metal4 As Drawn"
    outputs = []
    Steps = [SramScratchView, IRDropReport]
