"""Parallel NDJSON benchmark. Run from the repository root."""

import argparse
from collections import defaultdict
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import platform
import random
import shutil
from statistics import median
import subprocess
import tempfile
import time

from bench import LANGS, TIME, orders, pin, positive, save
from workload import digest

SRC = Path("parallel_log")
SHARDS = 16
WORKERS = (1, 2, 4)
ROWS = {"smoke": 16, "small": 6250, "large": 62500}
VERSIONS = {"blood": ["blood", "--version"], "rust": ["rustc", "-Vv"], "go": ["go", "version"]}


def reference(paths):
    """Independent serial reduction of the serialized input."""
    counts, totals = defaultdict(int), defaultdict(int)
    for path in paths:
        with path.open("rb") as stream:
            for line in stream:
                record = json.loads(line)
                if record["status"] // 100 == 5:
                    key = record["service"]
                    counts[key] += 1
                    totals[key] += record["bytes"]
    return "".join(f"{k}\t{counts[k]}\t{totals[k]}\n" for k in sorted(counts)).encode()


def generate(directory, size):
    directory.mkdir(parents=True, exist_ok=True)
    rng = random.Random(1729)
    paths = []
    for i in range(SHARDS):
        path = directory / f"{i}.ndjson"
        paths.append(path)
        with path.open("wb") as stream:
            for j in range(ROWS[size]):
                if j < 5:
                    status = (499, 500, 599, 600, 503)[j]
                    service = ("excluded", "shared", "shared", "excluded", f"edge-{i}")[j]
                    amount = (10, 0, 2**32 + i, 20, i)[j]
                else:
                    status = rng.choice((200, 200, 204, 302, 404, 500, 502, 503))
                    service = f"svc-{rng.randrange(128)}"
                    amount = rng.randrange(65536)
                message = ('retry "later"\n\\', "café 東京", "", "ok")[j % 4]
                event = dict(service=service, status=status, bytes=amount, message=message)
                line = json.dumps(event, ensure_ascii=j % 3 == 0, sort_keys=j % 2 == 0,
                                  separators=(",", ":"))
                end = b"\r\n" if i % 3 == 0 else b"\n"
                if i % 2 and j == ROWS[size] - 1:
                    end = b""
                stream.write(line.encode() + end)
    golden = directory / "log.expected"
    golden.write_bytes(reference(paths))
    return dict(size=size, records=SHARDS * ROWS[size], bytes=sum(p.stat().st_size for p in paths),
                files={p.name: digest(p) for p in paths}, golden=digest(golden))


def verify_blood():
    """Exercise the actual aggregation on every smoke shard without native linking."""
    with tempfile.TemporaryDirectory() as tmp:
        work = Path(tmp)
        shutil.copy(SRC / "workspace.blood", work)
        shutil.copytree(SRC / "logbench", work / "logbench")
        directory = work / "fixtures"
        generate(directory, "smoke")
        with (work / "logbench/main_tests.blood").open("w", encoding="utf-8") as test:
            print('namespace logbench', file=test)
            expected = (directory / "log.expected").read_text()
            for n in WORKERS:
                print(f'\ntest "smoke shards with {n} partitions" {{', file=test)
                print('    let parts: Vec<Map<str, Stats>> = []', file=test)
                for i in range(n):
                    print(f"    let m{i}: Map<str, Stats> = Map.new()", file=test)
                    for j in range(i, SHARDS, n):
                        data = (directory / f"{j}.ndjson").read_bytes().decode()
                        literal = json.dumps(data, ensure_ascii=False)
                        print(f"    consume(mut m{i}, {literal})?", file=test)
                    print(f"    parts.push(move m{i})", file=test)
                print(f"    assert merge(parts) == {json.dumps(expected)}\n}}", file=test)
        for command in (["check", "logbench"], ["lint", "logbench"],
                        ["test", "logbench", "--engine", "vm"],
                        ["build", "logbench.main", "--release", "--emit", "ir", "-o", "ir"]):
            subprocess.run(["blood", *command], cwd=work, check=True)


def binary(lang):
    return Path("bin").resolve() / (lang + "-log" + (".exe" if os.name == "nt" else ""))


def build(lang):
    dest = binary(lang)
    dest.parent.mkdir(exist_ok=True)
    if lang == "blood":
        subprocess.run(["blood", "build", "logbench.main", "--release", "-o", dest],
                       cwd=SRC, check=True)
    elif lang == "go":
        subprocess.run(["go", "build", "-o", dest, SRC / "main.go"], check=True)
    else:
        target = dest.parent / "log-target"
        subprocess.run(["cargo", "build", "--release", "--locked", "--target-dir", target],
                       cwd=SRC, check=True)
        shutil.copy2(target / "release" / dest.name, dest)


def schedule(samples, seed):
    rng = random.Random(seed)
    for phase, count in (("warmup", 1), ("sample", samples)):
        languages = orders(count * len(WORKERS), rng)
        for block in range(count):
            for workers in rng.sample(WORKERS, len(WORKERS)):
                for position, lang in enumerate(next(languages)):
                    yield dict(phase=phase, block=block, workers=workers,
                               position=position, language=lang)


def invoke(command, workers, directory, manifest, scratch, scored):
    output, metrics = scratch / "output", scratch / "metrics"
    output.unlink(missing_ok=True)
    metrics.unlink(missing_ok=True)
    args = [*command, str(directory), str(output), str(workers)]
    if scored:
        args = [TIME, "-f", "%M %U %S", "-o", str(metrics), "--", *args]
    env = dict(os.environ, BLOOD_THREADS=str(workers), GOMAXPROCS=str(workers), LC_ALL="C")
    for name, expected in manifest["files"].items():
        if digest(directory / name) != expected:
            raise ValueError(f"Changed input {name}")
    start = time.perf_counter_ns()
    subprocess.run(args, check=True, env=env)
    wall = time.perf_counter_ns() - start
    actual = digest(output)
    if actual != manifest["golden"]:
        raise ValueError(f"Golden mismatch for {args}: {actual}")
    row = dict(wall_ns=wall, sha256=actual, records_s=manifest["records"] * 1e9 / wall,
               mib_s=manifest["bytes"] * 1e9 / wall / 2**20)
    if scored:
        rss, user, system = metrics.read_text().split()
        if int(rss) <= 0:
            raise ValueError("missing peak RSS")
        row.update(rss_kib=int(rss), user_s=float(user), system_s=float(system))
    return row


def summarize(rows):
    result = {}
    for lang in LANGS:
        by_workers = result[lang] = {}
        for n in WORKERS:
            samples = [r for r in rows if r["phase"] == "sample"
                       and r["language"] == lang and r["workers"] == n]
            stats = {key: median(r[key] for r in samples)
                     for key in ("wall_ns", "records_s", "mib_s", "rss_kib")}
            by_workers[n] = stats
            stats["speedup"] = by_workers[1]["wall_ns"] / stats["wall_ns"]
    return result


def check_quota(root=Path("/sys/fs/cgroup"), membership=Path("/proc/self/cgroup")):
    """Check visible cgroup v2 ancestors as well as the process CPU mask."""
    if not membership.exists():
        return
    for line in membership.read_text().splitlines():
        if not line.startswith("0::"):
            continue
        group = root / line[3:].lstrip("/")
        if ".." in group.parts:
            group = root
        while True:
            limit = group / "cpu.max"
            if limit.is_file():
                quota, period = limit.read_text().split()
                if quota != "max" and int(quota) < max(WORKERS) * int(period):
                    raise ValueError(f"CPU quota below four CPUs in {limit}")
            if group == root:
                break
            group = group.parent


def affinity(cpus):
    if len(set(map(int, cpus.split(",")))) < max(WORKERS):
        raise ValueError("Select at least four distinct available CPUs")
    check_quota()
    return pin(cpus)


def run(args):
    selected = affinity(args.cpus)
    output = args.output.resolve()
    output.mkdir(parents=True, exist_ok=False)
    report = dict(complete=False, started=datetime.now(timezone.utc), options=vars(args),
                  host=platform.platform(), cpus=selected, binaries={})
    directory = output / "fixtures"
    rows = []
    try:
        save(output / "run.json", report)
        if "gnu time" not in subprocess.check_output([TIME, "--version"], text=True).lower():
            raise RuntimeError("Requires GNU time")
        for lang in LANGS:
            version = subprocess.check_output(VERSIONS[lang], text=True).strip()
            if lang == "blood" and version.split()[:2] != ["blood", "0.0.28"]:
                raise ValueError("Requires Blood 0.0.28")
            build(lang)
            report["binaries"][lang] = dict(version=version, path=binary(lang),
                                             sha256=digest(binary(lang)))
        manifest = report["fixtures"] = generate(directory, args.size)
        with tempfile.TemporaryDirectory() as tmp, (output / "raw.jsonl").open("x") as stream:
            for context in schedule(args.samples, args.seed):
                report["current"] = context
                save(output / "run.json", report)
                result = invoke([str(binary(context["language"]))], context["workers"],
                                directory, manifest, Path(tmp), True)
                rows.append({**context, **result})
                print(json.dumps(rows[-1]), file=stream, flush=True)
        report.pop("current")
        report["summary"] = summarize(rows)
        report["complete"] = True
    except BaseException as exc:
        report["error"] = repr(exc)
        raise
    finally:
        report["finished"] = datetime.now(timezone.utc)
        save(output / "run.json", report)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("verify-blood")
    fixture = sub.add_parser("fixture")
    fixture.add_argument("directory", type=Path)
    smoke = sub.add_parser("smoke")
    smoke.add_argument("languages", choices=LANGS, nargs="+")
    scored = sub.add_parser("run")
    scored.add_argument("--size", choices=("small", "large"), required=True)
    scored.add_argument("--samples", type=positive, default=9)
    scored.add_argument("--seed", type=int, default=42)
    scored.add_argument("--cpus", required=True)
    scored.add_argument("--output", required=True, type=Path)
    args = parser.parse_args()
    if args.command == "fixture":
        args.directory.mkdir(parents=True)
        save(args.directory / "manifest.json", generate(args.directory, "smoke"))
    elif args.command == "verify-blood":
        verify_blood()
    elif args.command == "smoke":
        with tempfile.TemporaryDirectory() as tmp:
            directory = Path(tmp) / "fixtures"
            manifest = generate(directory, "smoke")
            for lang in args.languages:
                build(lang)
                for n in WORKERS:
                    invoke([str(binary(lang))], n, directory, manifest, Path(tmp), False)
                    print(lang, n, "smoke passed")
    else:
        run(args)


if __name__ == "__main__":
    main()
