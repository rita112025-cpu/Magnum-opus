import faulthandler, shutil, subprocess, sys, os
from pathlib import Path
CASES = {
 "open_str": "import ifcopenshell; print(ifcopenshell.open(p).schema)",
 "open_rel": "import os; os.chdir(os.path.dirname(p)); import ifcopenshell; print(ifcopenshell.open(os.path.basename(p)).schema)",
 "from_string": "import ifcopenshell; print(ifcopenshell.file.from_string(open(p,encoding='utf-8').read()).schema)",
 "clash": "from ifc_check import engine; from pathlib import Path; print(len(engine.run_ifcclash(Path(p))))",
 "geom_only": "import ifcopenshell; from ifc_check import engine; f=ifcopenshell.file.from_string(open(p,encoding='utf-8').read()); print(len(engine.load_meshes(f,f.by_type('IfcElement'))))",
 "ids": "from ifctester import ids; print(len(ids.open(p.replace('.ifc','.ids'),validate=True).specifications))",
}
for d in ("ascii", "sp ace", "測試"):
    t = Path(os.environ["RUNNER_TEMP"]) / d; t.mkdir(exist_ok=True)
    shutil.copy("samples/synthetic_ifc/exercise.ifc", t / "m.ifc"); shutil.copy("ifc_check/rules/synthetic_mep.ids", t / "m.ids")
    for n, c in CASES.items():
        r = subprocess.run([sys.executable, "-X", "faulthandler", "-c", f"p={str(t/'m.ifc')!r}\n{c}"], capture_output=True, text=True, encoding="utf-8", errors="replace")
        print(ascii(d), n, "rc", hex(r.returncode & 0xffffffff), ascii(r.stdout.strip()), ascii(r.stderr.strip()[-500:]), flush=True)
