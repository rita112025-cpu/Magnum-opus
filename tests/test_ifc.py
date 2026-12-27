"""Optional IFC adapter (skipped when ifcopenshell is not installed). Synthetic model."""
import pytest

from impact_radar.report import build_report

from .conftest import SAMPLES, impacts_for, run_pipeline

ifcopenshell = pytest.importorskip("ifcopenshell")


def make_ifc(path, prefix="MILLI"):
    import ifcopenshell.api as api
    f = api.run("project.create_file", version="IFC4")
    proj = api.run("root.create_entity", f, ifc_class="IfcProject", name="【合成】IFC 測試")
    length = api.run("unit.add_si_unit", f, unit_type="LENGTHUNIT", prefix=prefix)
    api.run("unit.assign_unit", f, units=[length])
    site = api.run("root.create_entity", f, ifc_class="IfcSite", name="Site")
    bld = api.run("root.create_entity", f, ifc_class="IfcBuilding", name="B")
    st = api.run("root.create_entity", f, ifc_class="IfcBuildingStorey", name="3F")
    api.run("aggregate.assign_object", f, products=[site], relating_object=proj)
    api.run("aggregate.assign_object", f, products=[bld], relating_object=site)
    api.run("aggregate.assign_object", f, products=[st], relating_object=bld)
    out = {}
    for tag, h in (("SP-101", 3300.0), ("SP-102", 3600.0)):
        el = api.run("root.create_entity", f, ifc_class="IfcFireSuppressionTerminal", name="灑水頭")
        el.Tag = tag
        api.run("spatial.assign_container", f, products=[el], relating_structure=st)
        ps = api.run("pset.add_pset", f, product=el, name="SYN_Install")
        api.run("pset.edit_pset", f, pset=ps, properties={"Datum": "FFL"})
        # typed IfcLengthMeasure so the project length unit applies
        prop = f.createIfcPropertySingleValue("MountHeight", None, f.createIfcLengthMeasure(h), None)
        ps.HasProperties = list(ps.HasProperties) + [prop]
        out[tag] = el
    f.write(str(path))
    return out


MAPPING = {"asset_tag": "Tag", "location": "Storey", "category": "Name", "height": "SYN_Install.MountHeight",
           "height_unit": {"column": "SYN_Install.MountHeight__unit"}, "height_datum": {"column": "SYN_Install.Datum"}}


def test_ifc_adapter_feeds_pipeline(app, runner, tmp_path):
    ifc = tmp_path / "model.ifc"
    make_ifc(ifc)
    pid, _, status = run_pipeline(app, runner, "ifc", [
        {"path": str(SAMPLES / "req_SYN-REQ-001_revA.md"), "kind": "requirement"},
        {"path": str(SAMPLES / "req_SYN-REQ-001_revB.md"), "kind": "requirement"},
        {"path": str(ifc), "kind": "asset_table", "mapping": MAPPING}])
    assert status == "succeeded"
    assets = {a["asset_tag"]: a for a in app.db.query("SELECT * FROM asset WHERE project_id=?", (pid,))}
    assert assets["SP-101"]["height_mm"] == "3300" and assets["SP-101"]["height_datum"] == "FFL"
    assert assets["SP-101"]["location"] == "3F" and assets["SP-101"]["source_label"].startswith("IFC 實體 #")
    rep = build_report(app, pid)
    sp101 = impacts_for(rep, "3.2.1", "SP-101")[0]
    sp102 = impacts_for(rep, "3.2.1", "SP-102")[0]
    assert sp101["evaluation"] == "does_not_meet"
    assert sp102["evaluation"] == "undeterminable" and any("尚未人工確認" in r for r in sp102["reasons"])
    # citation resolves back to the IFC entity
    src = sp101["asset_source"]
    assert src["locator_text"].startswith("IFC 實體 #")
    step_id = int(src["locator"]["entity_ref"].split()[0][1:])
    blob = app.db.one("SELECT blob_path FROM document_version WHERE id=?", (src["version_id"],))["blob_path"]
    el = ifcopenshell.open(blob).by_id(step_id)
    assert el.Tag == "SP-101" and el.GlobalId == src["locator"]["entity_ref"].split()[1]


def test_ifc_untyped_or_unknown_unit_not_normalized(app, runner, tmp_path):
    ifc = tmp_path / "dm.ifc"
    make_ifc(ifc, prefix="DECI")  # decimetre: valid SI, but outside the explicit mm/cm/m set
    from impact_radar.parsers import parse_file
    r = parse_file(str(ifc))
    assert r.status == "parsed" and r.meta["project_length_unit"].startswith("scale=")
    assert "SYN_Install.MountHeight__unit" not in r.meta["header"]
    ifc_cm = tmp_path / "cm.ifc"
    make_ifc(ifc_cm, prefix="CENTI")
    r2 = parse_file(str(ifc_cm))
    rec = r2.meta["records"][0]["cells"]
    assert rec["SYN_Install.MountHeight__unit"] == "cm"


def test_ifc_corrupt_is_failed(tmp_path):
    from impact_radar.parsers import parse_file
    p = tmp_path / "bad.ifc"
    p.write_text("ISO-10303-21;\nthis is not ifc\n", encoding="ascii")
    assert parse_file(str(p)).status == "failed"


def test_unsupported_install_path_is_reported_and_recovers_after_moving(app, runner, tmp_path, monkeypatch):
    """ifcopenshell crashes when installed in a folder outside the ANSI code page (see ifc_check)."""
    from impact_radar import parsers
    ifc = tmp_path / "model.ifc"
    make_ifc(ifc)
    inputs = [{"path": str(ifc), "kind": "asset_table", "mapping": MAPPING}]
    with monkeypatch.context() as m:
        m.setattr("ifc_check.install_path_problem", lambda: "路徑含有「测试」")
        m.setattr(parsers.get_adapter("ifcopenshell"), "isolated", False)  # the patch does not reach a subprocess
        st = next(a for a in parsers.adapter_status() if a["name"] == "ifcopenshell")
        assert (st["available"], st["reason"]) == (False, "路徑含有「测试」")
        for _ in range(2):  # importing again must not turn the failure into a success
            pid, jid, status = run_pipeline(app, runner, "moved", inputs)
            assert status == "partial"
            assert "路徑含有「测试」" in app.db.one("SELECT error FROM job WHERE id=?", (jid,))["error"]
    # Program moved to a supported folder, same project and same file.
    pid, _, status = run_pipeline(app, runner, "moved", inputs)
    assert status == "succeeded"
    assert len(app.db.query("SELECT * FROM asset WHERE project_id=?", (pid,))) == 2
    assert not app.db.query("SELECT * FROM issue WHERE project_id=? AND kind LIKE 'parse_%'", (pid,))
