"""Build the locked Rust release with the Cargo toolchain on PATH."""

import os
from pathlib import Path
import shutil
import subprocess

here = Path(__file__).resolve().parent
destination = here.parents[1] / "bin"
destination.mkdir(exist_ok=True)
target = Path(os.environ.get("CARGO_TARGET_DIR", destination / "cargo")).resolve()
subprocess.run(
    ["cargo", "build", "--release", "--locked", "--target-dir", target],
    cwd=here, check=True,
)
binary = "rust-bench.exe" if os.name == "nt" else "rust-bench"
shutil.copy2(target / "release" / binary, destination / binary)
