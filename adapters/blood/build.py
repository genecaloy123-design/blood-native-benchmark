"""Build the Blood adapter against the exact first-party package snapshot."""

import argparse
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tarfile
import tempfile
import urllib.request

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
VERSION = "0.0.28"
URL = f"https://codeload.github.com/anomalyco/blood/tar.gz/refs/tags/v{VERSION}"
SHA256 = "e17887a617fc51a5b75e21d86ca3c5bb9fe53cf51bafbd142d64c20af16fdb31"
PACKAGES = {"csv", "http", "html", "schedule", "tls", "verify"}


def prepare(work):
    archive = work / "blood.tar.gz"
    if os.getenv("BLOOD_ARCHIVE"):
        archive = Path(os.environ["BLOOD_ARCHIVE"])
    else:
        urllib.request.urlretrieve(URL, archive)
    with archive.open("rb") as src:
        if hashlib.file_digest(src, "sha256").hexdigest() != SHA256:
            sys.exit(f"Unexpected SHA-256 for {URL}")
    with tarfile.open(archive, "r:gz") as source:
        for entry in source:
            parts = entry.name.split("/")
            if (entry.isfile() and len(parts) >= 4 and parts[1] == "pkg"
                    and parts[2] in PACKAGES):
                dest = work.joinpath(*parts[1:])
                dest.parent.mkdir(parents=True, exist_ok=True)
                with source.extractfile(entry) as src, dest.open("wb") as dst:
                    shutil.copyfileobj(src, dst)
    shutil.copy(HERE / "workspace.blood", work)
    (work / "bench").mkdir()
    for name in ("package.blood", "main.blood", "main_tests.blood"):
        shutil.copy(HERE / name, work / "bench")


def smoke_tests(work):
    sys.path.insert(0, str(ROOT))
    import workload

    fixtures = work / "fixtures"
    workload.generate(fixtures, "smoke")

    def literal(name):
        return json.dumps((fixtures / name).read_bytes().decode("ascii"))

    (work / "bench/smoke_tests.blood").write_text(f"""namespace bench

test "csv smoke" {{
    assert aggregate({literal("input.csv")})? == {literal("csv.expected")}
}}

test "graph smoke" {{
    let g = parse_graph({literal("graph.txt")})?
    let rows: Vec<Vec<i64>> = []
    for src in g.sources {{
        rows.push(distances(g, src)?)
    }}
    assert encode(rows) == {literal("graph.expected")}
}}
""", encoding="ascii")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--verify", action="store_true",
                        help="check, lint, run VM tests and emit IR without linking")
    args = parser.parse_args()
    blood = shutil.which(os.getenv("BLOOD", "blood"))
    if not blood:
        sys.exit(f"Install Blood {VERSION} or set BLOOD to the compiler path")
    version = subprocess.check_output([blood, "--version"], text=True)
    if version.split()[:2] != ["blood", VERSION]:
        sys.exit(f"Expected Blood {VERSION}, found {version.strip()}")
    with tempfile.TemporaryDirectory(prefix="blood-bench-") as directory:
        work = Path(directory)
        prepare(work)

        def run(*options):
            result = subprocess.run([blood, *options], cwd=work)
            if result.returncode:
                sys.exit(result.returncode)

        if args.verify:
            smoke_tests(work)
            run("check", "bench")
            run("lint", "bench")
            run("test", "bench", "--engine", "vm")
            run("build", "bench.main", "--release", "--emit", "ir", "-o", "ir")
        else:
            output = ROOT / "bin" / ("blood-bench.exe" if os.name == "nt" else "blood-bench")
            output.parent.mkdir(exist_ok=True)
            run("build", "bench.main", "--release", "-o", output)


if __name__ == "__main__":
    main()

