import subprocess, sys
M = "'samples/synthetic_ifc/exercise.ifc'"
CASES = {
 "numpy": "import numpy", "shapely": "import shapely", "wrapper": "import ifcopenshell.ifcopenshell_wrapper",
 "open": f"import ifcopenshell; ifcopenshell.open({M})",
 "geom_import": "import ifcopenshell.geom",
 "ids_import": "import ifctester.ids", "schema": "from ifctester import ids; ids.get_schema()",
 "ids_open": "from ifctester import ids; ids.open('ifc_check/rules/synthetic_mep.ids', validate=True)",
 "clash": f"from ifc_check import engine; from pathlib import Path; engine.run_ifcclash(Path({M}))",
 "clash_abs": f"from ifc_check import engine; from pathlib import Path; engine.run_ifcclash(Path({M}).resolve())",
 "run": f"from ifc_check import engine; engine.run({M},'ifc_check/rules/synthetic_mep.ids')",
}
print(ascii(sys.executable))
for n, c in CASES.items():
    r = subprocess.run([sys.executable, "-X", "faulthandler", "-c", c + "\nprint('done', flush=True)"], capture_output=True)
    print(n, "rc", hex(r.returncode & 0xffffffff), ascii(r.stdout[-100:]), ascii(r.stderr[-1200:]), flush=True)
