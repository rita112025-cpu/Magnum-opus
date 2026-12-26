"""Generate the synthetic IFC exercise files for ifc_check (fictional geometry only).

python tools/make_ifc_check_sample.py OUT_DIR     (never overwrites)
"""
from __future__ import annotations

import sys
import uuid
from pathlib import Path

import ifcopenshell
import ifcopenshell.api as api
import ifcopenshell.guid
import numpy as np

DUCT, PIPE, TRAY = "IfcDuctSegment", "IfcPipeSegment", "IfcCableCarrierSegment"
AXES = {"x": (1.0, 0.0, 0.0), "y": (0.0, 1.0, 0.0), "z": (0.0, 0.0, 1.0)}


class Builder:
    """Millimetre model with one storey."""

    def __init__(self, version="IFC4"):
        f = self.f = api.run("project.create_file", version=version)
        if version == "IFC2X3":  # owner history is mandatory in this schema
            person = api.run("owner.add_person", f, identification="SYN")
            org = api.run("owner.add_organisation", f, identification="SYN", name="Synthetic")
            api.run("owner.add_person_and_organisation", f, person=person, organisation=org)
            api.run("owner.add_application", f)
        proj = self.add_root("IfcProject", "【合成】IFC 自檢練習")
        api.run("unit.assign_unit", f, units=[api.run("unit.add_si_unit", f, unit_type="LENGTHUNIT", prefix="MILLI")])
        ctx = api.run("context.add_context", f, context_type="Model")
        self.body = api.run("context.add_context", f, context_type="Model", context_identifier="Body",
                            target_view="MODEL_VIEW", parent=ctx)
        site, bld = self.add_root("IfcSite", "Site"), self.add_root("IfcBuilding", "Building")
        self.storey = self.add_root("IfcBuildingStorey", "3F")
        for child, parent in ((site, proj), (bld, site), (self.storey, bld)):
            api.run("aggregate.assign_object", f, products=[child], relating_object=parent)

    def add_root(self, cls, name):
        return api.run("root.create_entity", self.f, ifc_class=cls, name=name)

    def place(self, el, profile, start, direction, length):
        f = self.f
        m = np.eye(4)
        z = np.array(direction, float) / np.linalg.norm(direction)
        # Local Y stays as vertical as possible, so profile height = world Z for horizontal runs.
        up = np.array((0.0, 0.0, 1.0)) if abs(z[2]) < 0.99 else np.array((0.0, 1.0, 0.0))
        x = np.cross(up, z)
        x /= np.linalg.norm(x)
        m[:3, 0], m[:3, 1], m[:3, 2], m[:3, 3] = x, np.cross(z, x), z, start
        api.run("geometry.edit_object_placement", f, product=el, matrix=m, is_si=False)
        # Position is optional in IFC4 but mandatory in IFC2X3.
        pos = f.createIfcAxis2Placement3D(f.createIfcCartesianPoint((0.0, 0.0, 0.0)))
        solid = f.createIfcExtrudedAreaSolid(profile, pos, f.createIfcDirection((0.0, 0.0, 1.0)), float(length))
        rep = f.createIfcShapeRepresentation(self.body, "Body", "SweptSolid", [solid])
        api.run("geometry.assign_representation", f, product=el, representation=rep)

    def run(self, cls, name, start, direction, length, *, size=None, dia=None, tag=True, system=True):
        """Straight element. start = centre of the start section; size = (width, height)."""
        f = self.f
        el = self.add_root(cls, name)
        origin = f.createIfcAxis2Placement2D(f.createIfcCartesianPoint((0.0, 0.0)))
        profile = (f.createIfcCircleProfileDef("AREA", None, origin, dia / 2.0) if dia
                   else f.createIfcRectangleProfileDef("AREA", None, origin, float(size[0]), float(size[1])))
        self.place(el, profile, start, AXES.get(direction, direction), length)
        if cls == "IfcOpeningElement":
            return el
        api.run("spatial.assign_container", f, products=[el], relating_structure=self.storey)
        if tag:
            el.Tag = f"SYN-{name}"
        if system and cls in (DUCT, PIPE, TRAY):
            ps = api.run("pset.add_pset", f, product=el, name="SYN_MEP")
            api.run("pset.edit_pset", f, pset=ps, properties={"SystemCode": name.split("-")[0]})
        return el

    def write(self, path):
        for e in self.f.by_type("IfcRoot"):  # stable ids, so that regenerated files can be compared
            e.GlobalId = ifcopenshell.guid.compress(uuid.uuid5(uuid.NAMESPACE_OID, f"ifc_check:{e.id()}").hex)
        self.f.header.file_name.time_stamp = "2000-01-01T00:00:00"
        with open(path, "x", encoding="utf-8", newline="\n") as fh:
            fh.write(self.f.to_string())


def exercise(defects=True) -> Builder:
    """defects=True: 3 clashes and 2 missing fields. defects=False: the same layout, corrected."""
    b = Builder()
    b.run(DUCT, "DUCT-01", (0, 0, 3200), "x", 6000, size=(600, 400))
    b.run(PIPE, "PIPE-01", (2000, -1500, 3200 if defects else 2800), "y", 3000, dia=100)       # clash 1: duct
    b.run("IfcBeam", "BEAM-01", (8000, -3000, 3300), "y", 6000, size=(300, 600))
    b.run(TRAY, "TRAY-01", (7000, 1000, 3150 if defects else 2900), "x", 2500, size=(300, 100))  # clash 2: beam
    b.run(TRAY, "TRAY-02", (0, 4000, 3000), "x", 4000, size=(300, 100), system=not defects)    # missing SystemCode
    b.run(PIPE, "PIPE-02", (2000, 3000, 3000 if defects else 3200), "y", 2000, dia=80)          # clash 3: tray
    b.run(PIPE, "PIPE-03", (0, 6000, 3000), "x", 3000, dia=50, tag=not defects)                # missing Tag
    # Decoys: none of these may be reported.
    b.run(PIPE, "PIPE-04", (4000, -1500, 2940), "y", 3000, dia=100)          # 10 mm below DUCT-01
    b.run(TRAY, "TRAY-03", (7000, -1000, 2950), "x", 2500, size=(300, 100))  # flush with the underside of BEAM-01
    wall = b.run("IfcWall", "WALL-01", (12000, 0, 1500), "y", 4000, size=(200, 3000))
    hole = b.run("IfcOpeningElement", "OPENING-01", (11800, 2000, 2000), "x", 400, size=(300, 300))
    api.run("feature.add_feature", b.f, feature=hole, element=wall)
    b.run(PIPE, "PIPE-05", (11000, 2000, 2000), "x", 2000, dia=100)          # through the opening
    b.run("IfcColumn", "COLUMN-01", (17000, 1500, 0), "z", 4000, size=(400, 400))
    b.run(PIPE, "PIPE-06", (15000, 500, 2000), (1, 1, 0), 5000, dia=100)     # bounding boxes overlap, solids do not
    return b


def blind_spots() -> Builder:
    """Overlaps that ifcclash 0.9.0 does not report (surfaces coincide instead of crossing)."""
    b = Builder()
    b.run(DUCT, "DUP-A", (0, 0, 3000), "x", 2000, size=(400, 300))          # exact duplicate
    b.run(DUCT, "DUP-B", (0, 0, 3000), "x", 2000, size=(400, 300))
    b.run(DUCT, "LAP-A", (0, 2000, 3000), "x", 2000, size=(400, 300))       # same section, 1 m lengthwise overlap
    b.run(DUCT, "LAP-B", (1000, 2000, 3000), "x", 2000, size=(400, 300))
    b.run(DUCT, "IN-A", (0, 4000, 3000), "x", 2000, size=(400, 300))        # pipe inside duct, flush ends
    b.run(PIPE, "IN-B", (0, 4000, 3000), "x", 2000, dia=100)
    return b


def main() -> None:
    out = Path(sys.argv[1])
    out.mkdir(parents=True, exist_ok=True)
    exercise().write(out / "exercise.ifc")
    exercise(defects=False).write(out / "exercise_fixed.ifc")
    blind_spots().write(out / "blind_spots.ifc")


if __name__ == "__main__":
    main()
