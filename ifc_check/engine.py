"""Read-only IFC check: IDS requirements + clash candidates.

Clash detection uses two independent methods, because ifcclash 0.9.0 misses
solids that overlap without their surfaces crossing (exact duplicates,
same-section runs overlapping lengthwise, a pipe ending flush inside a duct):

1. ifcclash "intersection" mode (triangle meshes).
2. Sampling: random points in the overlap of two bounding boxes, tested for
   being inside both closed meshes.

Whatever could not be checked is reported; it never counts as a pass.
"""
from __future__ import annotations

import hashlib
import logging
import multiprocessing
from collections import Counter
from dataclasses import dataclass
from datetime import datetime, timezone
from importlib.metadata import version
from pathlib import Path

import ifcopenshell
import ifcopenshell.geom
import ifcopenshell.util.element
import numpy as np

SAMPLE_POINTS = 2000
MIN_OVERLAP_M = 0.001  # bounding boxes overlapping less than this (any axis) are treated as touching
# Irregular direction, so that rays do not run along the edges of axis-aligned geometry.
RAY = np.array([0.5377, 0.3129, 0.7831])

GROUPS = {
    "風管": ("IfcDuctSegment", "IfcDuctFitting", "IfcDuctSilencer", "IfcAirTerminal", "IfcAirTerminalBox", "IfcDamper"),
    "管路": ("IfcPipeSegment", "IfcPipeFitting", "IfcValve", "IfcFireSuppressionTerminal", "IfcSanitaryTerminal"),
    "電氣線架": ("IfcCableCarrierSegment", "IfcCableCarrierFitting", "IfcCableSegment", "IfcCableFitting"),
    "結構": ("IfcBeam", "IfcColumn", "IfcSlab", "IfcFooting", "IfcPile", "IfcMember", "IfcPlate"),
    "建築": ("IfcWall", "IfcDoor", "IfcWindow", "IfcCovering", "IfcRoof", "IfcStair", "IfcCurtainWall"),
}


class CheckError(Exception):
    """The check could not run (as opposed to: it ran and found something)."""


@dataclass
class Mesh:
    lo: np.ndarray
    hi: np.ndarray
    tris: np.ndarray  # (n, 3, 3), metres, world coordinates
    closed: bool


def sha256(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def describe(el) -> dict:
    storey = ifcopenshell.util.element.get_container(el, ifc_class="IfcBuildingStorey")
    return {"id": el.id(), "global_id": el.GlobalId, "ifc_class": el.is_a(), "name": el.Name or "",
            "tag": getattr(el, "Tag", None) or "", "storey": (storey.Name or "") if storey else ""}


# --- IDS ---------------------------------------------------------------------

def check_ids(model, ids_path: Path) -> list[dict]:
    from ifctester import ids

    try:
        rules = ids.open(str(ids_path), validate=True)
    except Exception as exc:  # XML syntax errors and schema errors have unrelated types
        raise CheckError(f"IDS 規則檔無法讀取或不符合 IDS 格式：{type(exc).__name__}: {str(exc)[:300]}") from exc
    rules.validate(model, should_filter_version=True)
    out = []
    for spec in rules.specifications:
        failures = [{"element": describe(f["element"]), "requirement": req.to_string("requirement", spec, req),
                     "reason": f["reason"]}
                    for req in spec.requirements for f in req.failures]
        n = len(spec.applicable_entities)
        note = ""
        if not spec.is_ifc_version:
            status, note = "not_checked", f"規則適用 {', '.join(spec.ifcVersion)}，模型為 {model.schema_identifier}"
        elif spec.status is False:
            status = "fail"
            if not failures:
                note = "模型缺少規則要求必須存在的構件" if n == 0 else "模型含有規則禁止的構件"
        elif n == 0 and spec.maxOccurs != 0:
            # ifctester reports this as passed; nothing was actually checked.
            status, note = "not_checked", "模型中沒有適用此規則的構件"
        else:
            status = "pass"
        out.append({"name": spec.name, "status": status, "applicable": n, "note": note, "failures": failures})
    return out


# --- Geometry ----------------------------------------------------------------

def _is_closed(faces: np.ndarray, verts: np.ndarray) -> bool:
    # Merge coincident vertices first: the kernel may emit one vertex per face corner.
    _, inv = np.unique(np.round(verts, 6), axis=0, return_inverse=True)
    f = inv.reshape(-1)[faces]
    edges = Counter()
    for a, b in ((0, 1), (1, 2), (2, 0)):
        for u, v in np.sort(f[:, [a, b]], axis=1).tolist():
            if u != v:
                edges[u, v] += 1
    return bool(edges) and all(n % 2 == 0 for n in edges.values())


def load_meshes(model, elements) -> dict[int, Mesh]:
    if not elements:
        return {}
    settings = ifcopenshell.geom.settings()
    settings.set("use-world-coords", True)
    it = ifcopenshell.geom.iterator(settings, model, multiprocessing.cpu_count(), include=elements)
    out: dict[int, Mesh] = {}
    if not it.initialize():
        return out
    while True:
        shape = it.get()
        verts = np.array(shape.geometry.verts, dtype=float).reshape(-1, 3)
        faces = np.array(shape.geometry.faces, dtype=int).reshape(-1, 3)
        if len(faces):
            out[shape.id] = Mesh(verts.min(0), verts.max(0), verts[faces], _is_closed(faces, verts))
        if not it.next():
            return out


def inside(points: np.ndarray, tris: np.ndarray) -> np.ndarray:
    """Ray-parity point-in-mesh test (Moller-Trumbore)."""
    v0, e1, e2 = tris[:, 0], tris[:, 1] - tris[:, 0], tris[:, 2] - tris[:, 0]
    p = np.cross(RAY, e2)
    det = np.einsum("ij,ij->i", e1, p)
    ok = np.abs(det) > 1e-15
    v0, e1, e2, p, inv = v0[ok], e1[ok], e2[ok], p[ok], 1.0 / det[ok]
    result = np.zeros(len(points), dtype=bool)
    step = max(1, 2_000_000 // max(1, len(v0)))  # bound memory on dense meshes
    for i in range(0, len(points), step):
        s = points[i:i + step, None, :] - v0
        u = np.einsum("ijk,jk->ij", s, p) * inv
        q = np.cross(s, e1)
        v = (q @ RAY) * inv
        t = np.einsum("ijk,jk->ij", q, e2) * inv
        hits = ((u >= 0) & (v >= 0) & (u + v <= 1) & (t > 0)).sum(1)
        result[i:i + step] = hits % 2 == 1
    return result


def candidate_pairs(meshes: dict[int, Mesh]):
    """Pairs whose bounding boxes overlap by more than MIN_OVERLAP_M on every axis."""
    active: list[int] = []
    for i in sorted(meshes, key=lambda k: meshes[k].lo[0]):
        m = meshes[i]
        active = [j for j in active if meshes[j].hi[0] - m.lo[0] > MIN_OVERLAP_M]
        for j in active:
            if np.all(np.minimum(m.hi, meshes[j].hi) - np.maximum(m.lo, meshes[j].lo) > MIN_OVERLAP_M):
                yield min(i, j), max(i, j)
        active.append(i)


def sample_overlap(a: Mesh, b: Mesh) -> bool:
    lo, hi = np.maximum(a.lo, b.lo), np.minimum(a.hi, b.hi)
    pts = np.random.default_rng(0).uniform(lo, hi, (SAMPLE_POINTS, 3))
    pts = pts[inside(pts, a.tris)]
    return bool(len(pts)) and bool(inside(pts, b.tris).any())


# --- Clash -------------------------------------------------------------------

def run_ifcclash(path: Path) -> set[tuple[str, str]]:
    from ifcclash.ifcclash import Clasher, ClashSettings

    settings = ClashSettings()
    settings.logger = logging.getLogger("ifc_check.ifcclash")
    clasher = Clasher(settings)
    clash_set = {"name": "all", "a": [{"file": str(path)}], "mode": "intersection",
                 "tolerance": 0.0, "check_all": True}
    clasher.clash_sets = [clash_set]
    clasher.clash()
    return {tuple(sorted((c["a_global_id"], c["b_global_id"]))) for c in clash_set["clashes"].values()}


def related_pairs(model) -> dict[tuple[int, int], str]:
    """Pairs the model itself declares as belonging together."""
    out: dict[tuple[int, int], str] = {}

    def add(a, b, why):
        if a is not None and b is not None and a != b:
            out[tuple(sorted((a.id(), b.id())))] = why

    owner = {}
    for rel in model.by_type("IfcRelNests") if model.schema != "IFC2X3" else []:
        for port in rel.RelatedObjects:
            if port.is_a("IfcPort"):
                owner[port] = rel.RelatingObject
    for rel in model.by_type("IfcRelConnectsPortToElement"):
        owner[rel.RelatingPort] = rel.RelatedElement
    for rel in model.by_type("IfcRelConnectsPorts"):
        add(owner.get(rel.RelatingPort), owner.get(rel.RelatedPort), "模型已宣告接頭相連")
    for rel in model.by_type("IfcRelCoversBldgElements"):
        for cov in rel.RelatedCoverings:
            add(rel.RelatingBuildingElement, cov, "模型已宣告為包覆層")
    return out


def _group_map(model):
    # is_a() raises for classes that the file's schema does not define.
    schema = ifcopenshell.schema_by_name(model.schema_identifier)
    known = set()
    for classes in GROUPS.values():
        for c in classes:
            try:
                schema.declaration_by_name(c)
                known.add(c)
            except RuntimeError:
                pass
    return lambda el: next((g for g, cs in GROUPS.items() if any(c in known and el.is_a(c) for c in cs)), "其他")


def check_clashes(model, path: Path) -> dict:
    elements = [e for e in model.by_type("IfcElement") if not e.is_a("IfcFeatureElement")]
    by_id = {e.id(): e for e in elements}
    meshes = load_meshes(model, elements)

    unchecked = []
    for e in elements:
        if e.id() in meshes:
            continue
        parts = ifcopenshell.util.element.get_parts(e)
        if parts and all(p.id() in meshes for p in parts):
            continue  # an assembly represented by its parts
        why = "幾何轉換失敗" if getattr(e, "Representation", None) else "沒有幾何"
        unchecked.append({**describe(e), "reason": why})
    guid_count = Counter(e.GlobalId for e in elements)
    for e in elements:
        if guid_count[e.GlobalId] > 1:
            unchecked.append({**describe(e), "reason": "GlobalId 重複，ifcclash 結果無法對應到單一構件"})

    result = {"elements": len(elements), "with_geometry": len(meshes), "unchecked": unchecked,
              "bbox_pairs": 0, "sampling_unavailable": [], "items": []}
    if not meshes:
        return result

    guid_to_id = {by_id[i].GlobalId: i for i in meshes}
    found: dict[tuple[int, int], list[str]] = {}
    for a, b in run_ifcclash(path):
        if a in guid_to_id and b in guid_to_id and a != b:
            found[tuple(sorted((guid_to_id[a], guid_to_id[b])))] = ["ifcclash"]
    for i, j in candidate_pairs(meshes):
        result["bbox_pairs"] += 1
        if not (meshes[i].closed and meshes[j].closed):
            if (i, j) not in found:
                result["sampling_unavailable"].append([describe(by_id[i]), describe(by_id[j])])
        elif sample_overlap(meshes[i], meshes[j]):
            found.setdefault((i, j), []).append("取樣")

    related, group = related_pairs(model), _group_map(model)
    for (i, j), methods in sorted(found.items()):
        a, b, ma, mb = by_id[i], by_id[j], meshes[i], meshes[j]
        lo, hi = np.maximum(ma.lo, mb.lo), np.minimum(ma.hi, mb.hi)
        if (i, j) in related:
            category = related[i, j]
        elif np.allclose(ma.lo, mb.lo, atol=0.001) and np.allclose(ma.hi, mb.hi, atol=0.001) and a.is_a() == b.is_a():
            category = "疑似重複建模"
        else:
            category = "×".join(sorted((group(a), group(b))))
        result["items"].append({"no": len(result["items"]) + 1, "category": category, "a": describe(a), "b": describe(b),
                                "methods": methods, "location_m": [round(float(x), 3) for x in (lo + hi) / 2]})
    return result


# --- Entry point -------------------------------------------------------------

def run(ifc_path, ids_path) -> dict:
    ifc_path, ids_path = Path(ifc_path).resolve(), Path(ids_path).resolve()
    for p in (ifc_path, ids_path):
        if not p.is_file():
            raise CheckError(f"找不到檔案：{p}")
    digest = sha256(ifc_path)
    try:
        model = ifcopenshell.open(str(ifc_path))
    except Exception as exc:
        raise CheckError(f"IFC 無法開啟：{type(exc).__name__}: {str(exc)[:300]}") from exc
    if not isinstance(model, ifcopenshell.file):
        raise CheckError("不支援的 IFC 格式")

    ids_result = check_ids(model, ids_path)
    clash = check_clashes(model, ifc_path)
    if sha256(ifc_path) != digest:
        raise CheckError("檢查期間 IFC 檔案內容改變，結果作廢")

    findings = sum(len(s["failures"]) or s["status"] == "fail" for s in ids_result) + len(clash["items"])
    gaps = []
    skipped = [s["name"] for s in ids_result if s["status"] == "not_checked"]
    if skipped:
        gaps.append(f"{len(skipped)} 條 IDS 規則沒有實際檢查到構件")
    if clash["with_geometry"] == 0:
        gaps.append("模型沒有可用幾何，未執行碰撞檢查")
    if clash["unchecked"]:
        gaps.append(f"{len(clash['unchecked'])} 筆構件未能完整納入碰撞檢查")
    if clash["sampling_unavailable"]:
        gaps.append(f"{len(clash['sampling_unavailable'])} 組構件的網格未封閉，無法做補充取樣檢查")
    return {
        "status": "findings" if findings else "incomplete" if gaps else "clean",
        "gaps": gaps,
        "source": {"file": ifc_path.name, "sha256": digest, "schema": model.schema_identifier},
        "rules": {"file": ids_path.name, "sha256": sha256(ids_path)},
        "checked_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "tools": {p: version(p) for p in ("ifcopenshell", "ifcclash", "ifctester")},
        "ids": ids_result,
        "clash": clash,
    }
