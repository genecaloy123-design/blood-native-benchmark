"""Build the native Go benchmark with the Go toolchain on PATH."""

import os
from pathlib import Path
import subprocess

here = Path(__file__).resolve().parent
binary = here.parents[1] / "bin" / ("go-bench.exe" if os.name == "nt" else "go-bench")
binary.parent.mkdir(exist_ok=True)
subprocess.run(["go", "build", "-trimpath", "-o", binary, "."], cwd=here, check=True)
