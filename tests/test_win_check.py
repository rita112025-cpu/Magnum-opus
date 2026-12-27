"""tools/win_check.py is the environment gate used by setup.bat; keep it runnable and passing."""
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "tools" / "win_check.py"


def test_win_check_passes_on_supported_python():
    result = subprocess.run(
        [sys.executable, str(SCRIPT)],
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=60,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert "[通過] SQLite" in result.stdout
    assert "[通過] Python" in result.stdout
