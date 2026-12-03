"""Run every chirp build gate locally: unit tests, both panel smokes, validation, doctor.

    python tools/gate.py

Exit code 0 only when every gate passes; output is streamed, not swallowed.
"""

from __future__ import annotations

import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PY = ROOT / "app" / ".venv" / "Scripts" / "python.exe"
if not PY.is_file():
    PY = Path(sys.executable)

STEPS = [
    ("unit tests", [str(PY), "-m", "unittest", "discover", "-s", "tests"]),
    ("pack UI smoke", [str(PY), "tools/smoke-pack-ui.py"]),
    ("profiles UI smoke", [str(PY), "tools/smoke-profiles-ui.py"]),
    ("panel UX smoke", [str(PY), "tools/smoke-panel-ux.py"]),
]

HERMES = shutil.which("hermes")
if HERMES:
    STEPS += [
        ("plugin validate", [HERMES, "plugins", "validate", "."]),
        ("doctor --contrast", [HERMES, "chirp", "doctor", "--contrast"]),
    ]
else:
    print("note: `hermes` not on PATH; skipping validate and doctor")


def main() -> int:
    failures = 0
    for label, command in STEPS:
        print(f"\n== {label} ==", flush=True)
        result = subprocess.run(command, cwd=ROOT)
        if result.returncode:
            failures += 1
            print(f"FAIL: {label} (exit {result.returncode})", flush=True)
    print("\nPASS: all gates" if not failures else f"\nFAILED: {failures} gate(s)")
    return 1 if failures else 0


if __name__ == "__main__":
    raise SystemExit(main())
