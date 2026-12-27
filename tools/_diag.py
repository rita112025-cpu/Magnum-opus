import os, subprocess, sys, itertools
from pathlib import Path
T = Path(os.environ["RUNNER_TEMP"]); n = 0
def go(label, args, env=None, cwd="."):
    global n; n += 1
    e = {**os.environ, "PYTHONPATH": os.getcwd(), **(env or {})}
    a = [x.replace("OUT", str(T / f"o{n}")) for x in args]
    r = subprocess.run([sys.executable, "-X", "faulthandler", *a], capture_output=True, env=e, cwd=cwd)
    print(label, "rc", hex(r.returncode & 0xffffffff), "out", ascii(r.stdout[:160]), "err", ascii(r.stderr[-1500:]), flush=True)
S = "samples/synthetic_ifc/"
for i in range(3):
    go(f"plain{i}", ["-m", "ifc_check", S + "exercise.ifc", "--out", "OUT"])
go("cp950", ["-m", "ifc_check", S + "exercise.ifc", "--out", "OUT"], {"PYTHONIOENCODING": "cp950"})
go("fixed", ["-m", "ifc_check", S + "exercise_fixed.ifc", "--out", "OUT"])
go("import", ["-c", "import ifc_check.engine, ifc_check.report; print('ok')"])
go("run", ["-u", "-c", "from ifc_check import engine; r=engine.run('samples/synthetic_ifc/exercise.ifc','ifc_check/rules/synthetic_mep.ids'); print(r['status'], flush=True)"])
go("run_exit", ["-u", "-c", "from ifc_check import engine; import os; r=engine.run('samples/synthetic_ifc/exercise.ifc','ifc_check/rules/synthetic_mep.ids'); print(r['status'], flush=True); os._exit(0)"])
