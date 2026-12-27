"""Temporary: run the real CLI with the program and the IFC in different folders."""
import os, shutil, subprocess, sys, sqlite3
from pathlib import Path
T = Path(os.environ["RUNNER_TEMP"]) / ("x" + str(os.getpid())); T.mkdir()
S = Path("samples/synthetic")
sys.stdout.reconfigure(encoding="utf-8")
print("PROGRAM", os.getcwd())
for ifcdir, datadir in (("ascii", "data_a"), ("測試", "data_b"), ("ascii", "資料")):
    d = T / ifcdir; d.mkdir(exist_ok=True); shutil.copy("tools/_diag/m.ifc", d / "m.ifc")
    data = T / datadir
    r = subprocess.run([sys.executable, "-m", "impact_radar", "--data-dir", str(data), "run", "--project", "P",
        "--requirement", str(S / "req_SYN-REQ-001_revA.md"), "--requirement", str(S / "req_SYN-REQ-001_revB.md"),
        "--assets", str(d / "m.ifc"), "--mapping", "tools/_diag/map.json"], capture_output=True,
        env={**os.environ, "PYTHONIOENCODING": "utf-8"})
    n = "?"
    for db in data.rglob("*.db"):
        n = sqlite3.connect(db).execute("select count(*) from asset").fetchone()[0]
    print(f"== ifc in {ifcdir}, data in {datadir}: exit {r.returncode & 0xffffffff:#x}, assets {n}")
    print(r.stdout.decode("utf-8", "replace")[-900:]); print(r.stderr.decode("utf-8", "replace")[-900:], flush=True)
