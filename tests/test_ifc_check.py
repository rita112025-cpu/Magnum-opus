"""ifc_check acceptance tests (skipped unless requirements-ifccheck.txt is installed). Synthetic models only."""
import csv
import hashlib
import importlib.util
import json
import subprocess
import sys
from itertools import combinations
from pathlib import Path

import pytest

for _m in ("ifcopenshell", "ifcclash", "ifctester"):
    pytest.importorskip(_m)

import ifcopenshell.api as api  # noqa: E402
import numpy as np  # noqa: E402

from ifc_check import engine, report  # noqa: E402
from ifc_check.__main__ import DEFAULT_IDS, main  # noqa: E402

ROOT = Path(__file__).resolve().parents[1]
SAMPLES = ROOT / "samples" / "synthetic_ifc"
_spec = importlib.util.spec_from_file_location("make_ifc_check_sample", ROOT / "tools" / "make_ifc_check_sample.py")
sample = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(sample)
Builder, DUCT, PIPE = sample.Builder, sample.DUCT, sample.PIPE


def pairs(r):
    return {frozenset((i["a"]["name"], i["b"]["name"])) for i in r["clash"]["items"]}


def check(builder, tmp_path, ids=DEFAULT_IDS):
    p = tmp_path / "m.ifc"
    builder.write(p)
    return engine.run(p, ids)


# --- Acceptance: 3 known clashes, 2 missing fields, no false positives -------

CLASHES = {frozenset(p) for p in (("DUCT-01", "PIPE-01"), ("BEAM-01", "TRAY-01"), ("TRAY-02", "PIPE-02"))}


@pytest.mark.parametrize("fresh", [False, True])
def test_exercise_finds_exactly_the_planted_defects(tmp_path, fresh):
    r = check(sample.exercise(), tmp_path) if fresh else engine.run(SAMPLES / "exercise.ifc", DEFAULT_IDS)
    assert pairs(r) == CLASHES and len(r["clash"]["items"]) == 3
    assert all(i["methods"] == ["ifcclash", "取樣"] for i in r["clash"]["items"])
    missing = [(s["name"].split()[-1], f["element"]["name"]) for s in r["ids"] for f in s["failures"]]
    assert missing == [("Tag", "PIPE-03"), ("SYN_MEP.SystemCode", "TRAY-02")]
    assert r["status"] == "findings" and r["gaps"] == []


def test_corrected_model_is_clean():
    r = engine.run(SAMPLES / "exercise_fixed.ifc", DEFAULT_IDS)
    assert r["status"] == "clean" and not r["clash"]["items"]
    assert r["clash"]["bbox_pairs"] == 2  # both bounding-box decoys (wall opening, diagonal pipe) reach the detailed check


# --- Overlaps that ifcclash misses -------------------------------------------

def test_blind_spots_are_found_by_sampling_only():
    path = SAMPLES / "blind_spots.ifc"
    assert engine.run_ifcclash(path) == set()  # documents the gap in the pinned version
    r = engine.run(path, DEFAULT_IDS)
    assert pairs(r) == {frozenset(p) for p in (("DUP-A", "DUP-B"), ("LAP-A", "LAP-B"), ("IN-A", "IN-B"))}
    assert [i["category"] for i in r["clash"]["items"]].count("疑似重複建模") == 1


@pytest.mark.parametrize("seed", range(5))
def test_random_boxes_match_analytic_overlap(tmp_path, seed):
    """Ground truth from interval arithmetic, on a 50 mm grid so that touching and coplanar faces occur often."""
    rng = np.random.default_rng(seed)
    b, boxes = Builder(), {}
    for i in range(30):
        x, y, z = (rng.integers(0, 40, 3) * 50).tolist()
        w, h, length = (rng.integers(2, 13, 3) * 50).tolist()
        b.run(DUCT, f"D{i}", (x, y, z), "x", length, size=(w, h))
        boxes[f"D{i}"] = np.array([[x, y - w / 2, z - h / 2], [x + length, y + w / 2, z + h / 2]])
    truth = {frozenset((p, q)) for p, q in combinations(boxes, 2)
             if np.all(np.minimum(boxes[p][1], boxes[q][1]) - np.maximum(boxes[p][0], boxes[q][0]) > 0)}
    assert truth
    assert pairs(check(b, tmp_path)) == truth


# --- "Nothing found" must not hide "not checked" -----------------------------

def test_elements_without_geometry_are_reported(tmp_path):
    b = sample.exercise(defects=False)
    b.add_root("IfcValve", "VALVE-NOGEOM")
    r = check(b, tmp_path)
    assert r["status"] == "incomplete"
    assert [(u["name"], u["reason"]) for u in r["clash"]["unchecked"]] == [("VALVE-NOGEOM", "沒有幾何")]


def test_model_without_any_geometry_is_not_clean(tmp_path):
    r = check(Builder(), tmp_path)
    assert r["status"] == "incomplete" and any("未執行碰撞檢查" in g for g in r["gaps"])
    assert {s["status"] for s in r["ids"]} == {"not_checked"}


def test_rules_for_another_schema_are_not_a_pass(tmp_path):
    ids = tmp_path / "r.ids"
    ids.write_text(DEFAULT_IDS.read_text(encoding="utf-8").replace("IFC4 IFC4X3_ADD2", "IFC2X3"), encoding="utf-8")
    r = check(sample.exercise(defects=False), tmp_path, ids)
    assert r["status"] == "incomplete" and {s["status"] for s in r["ids"]} == {"not_checked"}


def test_duplicate_global_ids_are_reported(tmp_path):
    b = sample.exercise(defects=False)
    p = tmp_path / "m.ifc"
    b.write(p)
    a, c = [e.GlobalId for e in b.f.by_type(PIPE)[:2]]
    p.write_text(p.read_text(encoding="utf-8").replace(c, a), encoding="utf-8")
    r = engine.run(p, DEFAULT_IDS)
    assert r["status"] == "incomplete" and len(r["clash"]["unchecked"]) == 2


def test_open_mesh_is_reported_as_unavailable_for_sampling(tmp_path):
    b = Builder()
    b.run(DUCT, "D", (0, 0, 0), "x", 2000, size=(400, 400))
    el = b.add_root(PIPE, "SHEET")  # a surface whose bounding box contains the duct, without touching it
    el.Tag = "S"
    f = b.f
    pts = f.createIfcCartesianPointList3D(((6000.0, -1000.0, -300.0), (-1000.0, 6000.0, -300.0), (-1000.0, 6000.0, 300.0)))
    face = f.createIfcTriangulatedFaceSet(pts, None, False, ((1, 2, 3),), None)
    api.run("geometry.assign_representation", f, product=el,
            representation=f.createIfcShapeRepresentation(b.body, "Body", "Tessellation", [face]))
    r = check(b, tmp_path)
    assert len(r["clash"]["sampling_unavailable"]) == 1 and any("未封閉" in g for g in r["gaps"])


# --- Other behaviour ---------------------------------------------------------

def test_connected_ports_get_their_own_category(tmp_path):
    b = Builder()
    els = [b.run(PIPE, n, (x, 0, 0), "x", 1000, dia=100) for n, x in (("P1", 0), ("P2", 950))]
    ports = [api.run("system.add_port", b.f, element=e) for e in els]
    api.run("system.connect_port", b.f, port1=ports[0], port2=ports[1])
    assert [i["category"] for i in check(b, tmp_path)["clash"]["items"]] == ["模型已宣告接頭相連"]


def test_ifc2x3_model_runs(tmp_path):
    b = Builder("IFC2X3")
    b.run("IfcBeam", "B1", (0, 0, 0), "x", 2000, size=(300, 600))
    b.run("IfcBeam", "B2", (1000, -1000, 100), "y", 2000, size=(300, 600))
    r = check(b, tmp_path)
    assert r["clash"]["unchecked"] == []
    assert pairs(r) == {frozenset(("B1", "B2"))} and r["clash"]["items"][0]["category"] == "結構×結構"


def test_cli_outputs_source_untouched_and_no_overwrite(tmp_path, capsys):
    src = SAMPLES / "exercise.ifc"
    before = hashlib.sha256(src.read_bytes()).hexdigest()
    out = tmp_path / "out"
    assert main([str(src), "--out", str(out)]) == 1
    r = json.loads((out / "result.json").read_text(encoding="utf-8"))
    assert r["source"]["sha256"] == before == hashlib.sha256(src.read_bytes()).hexdigest()
    rows = list(csv.DictReader((out / "review.csv").open(encoding="utf-8-sig", newline="")))
    assert len(rows) == 5 and {x["判斷結果"] for x in rows} == {"待判斷"}
    first = (out / "report.html").read_bytes()
    assert main([str(src), "--out", str(out)]) == 4 and "不覆寫" in capsys.readouterr().err
    assert (out / "report.html").read_bytes() == first


def test_cli_exit_codes(tmp_path):
    assert main([str(SAMPLES / "exercise_fixed.ifc"), "--out", str(tmp_path / "a")]) == 0
    b = Builder()
    b.write(tmp_path / "empty.ifc")
    assert main([str(tmp_path / "empty.ifc"), "--out", str(tmp_path / "b")]) == 3
    assert main([str(tmp_path / "none.ifc"), "--out", str(tmp_path / "c")]) == 4
    (tmp_path / "bad.ifc").write_text("not an ifc file", encoding="utf-8")
    assert main([str(tmp_path / "bad.ifc"), "--out", str(tmp_path / "d")]) == 4
    (tmp_path / "bad.ids").write_text("<ids/>", encoding="utf-8")
    assert main([str(SAMPLES / "exercise.ifc"), "--ids", str(tmp_path / "bad.ids"), "--out", str(tmp_path / "e")]) == 4
    assert not (tmp_path / "e").exists()


def test_names_from_the_model_cannot_inject(tmp_path):
    b = Builder()
    b.run(DUCT, "<script>x</script>", (0, 0, 0), "x", 1000, size=(400, 400))
    b.run(DUCT, "=1+1", (500, 0, 0), "x", 1000, size=(400, 400))
    r = check(b, tmp_path)
    assert "<script>" not in report.html(r)
    report.write_all(r, tmp_path / "o")
    row = next(csv.reader((tmp_path / "o" / "review.csv").read_text(encoding="utf-8-sig").splitlines()[1:]))
    assert not any(c.startswith("=") for c in row)


def test_gpl_and_web_dependencies_are_not_loaded():
    code = ("import sys; from ifc_check.__main__ import main; from ifc_check import engine; "
            f"engine.run({str(SAMPLES / 'exercise.ifc')!r}, {str(DEFAULT_IDS)!r}); "
            "print([m for m in ('bcf', 'flask', 'odf', 'pystache') if m in sys.modules])")
    out = subprocess.run([sys.executable, "-c", code], cwd=ROOT, capture_output=True, text=True, check=True)
    assert out.stdout.strip() == "[]"


def test_unsupported_install_path_is_explained():
    from ifc_check import install_path_problem
    assert install_path_problem("C:\\tools\\測試\\x.py", "cp950") == ""
    assert "「測試」" in install_path_problem("C:\\tools\\測試\\x.py", "cp1252")
    assert install_path_problem() == ""


def test_check_install(capsys, monkeypatch):
    assert main(["--check-install"]) == 0
    monkeypatch.setattr("ifc_check.__main__.install_path_problem", lambda: "路徑問題")
    assert main(["--check-install"]) == 4 and main(["x.ifc", "--out", "y"]) == 4
    assert "路徑問題" in capsys.readouterr().err
