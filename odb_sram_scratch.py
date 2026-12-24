# Put every instance of the named macros on a copy of its master that has no obstruction on one layer.
# For the power-grid analysis only: librelane_plugin_sram_irdrop.py says why.
# SPDX-License-Identifier: Apache-2.0
import sys

import click
import odb
from reader import click_odb


def without_obs(lib, m, layer):
    """A copy of master m, in library lib, minus its obstructions on layer."""
    if m.getPolygonObstructions():
        sys.exit(f"{m.getName()}: polygon obstructions are not handled")
    new = odb.dbMaster_create(lib, m.getName() + "_scratch")
    new.setType(m.getType())
    new.setWidth(m.getWidth())
    new.setHeight(m.getHeight())
    new.setOrigin(*m.getOrigin())
    for has, put in ((m.getSymmetryX, new.setSymmetryX), (m.getSymmetryY, new.setSymmetryY),
                     (m.getSymmetryR90, new.setSymmetryR90)):
        if has():
            put()
    if m.getSite() is not None:
        new.setSite(m.getSite())

    def copy(box, owner):
        if box.getTechLayer() is None:
            sys.exit(f"{m.getName()}: vias in pins or obstructions are not handled")
        odb.dbBox_create(owner, box.getTechLayer(), box.xMin(), box.yMin(), box.xMax(), box.yMax())

    for term in m.getMTerms():
        t = odb.dbMTerm_create(new, term.getName(), term.getIoType(), term.getSigType())
        for pin in term.getMPins():
            p = odb.dbMPin_create(t)
            for box in pin.getGeometry():
                copy(box, p)
    dropped = 0
    for box in m.getObstructions():
        if box.getTechLayer() is not None and box.getTechLayer().getName() == layer:
            dropped += 1
        else:
            copy(box, new)
    new.setFrozen()
    if m.staCell() is not None:
        new.staSetCell(m.staCell())
    print(f"[INFO] {m.getName()}: left out {dropped} obstructions on {layer}")
    return new


@click.command()
@click.option("--layer", required=True)
@click.option("--macro", "macros", multiple=True, required=True)
@click_odb
def main(reader, layer, macros):
    lib, copies, moved = odb.dbLib_create(reader.db, "scratch", reader.tech, "/"), {}, 0
    for inst in reader.block.getInsts():
        m = inst.getMaster()
        if m.getName() not in macros:
            continue
        if m.getName() not in copies:
            copies[m.getName()] = without_obs(lib, m, layer)
        if not inst.swapMaster(copies[m.getName()]):
            sys.exit(f"{inst.getName()}: could not change its master")
        moved += 1
    if not moved:
        sys.exit("no instance of " + ", ".join(macros))
    print(f"[INFO] {moved} instance(s) moved to a scratch master")


if __name__ == "__main__":
    main()
