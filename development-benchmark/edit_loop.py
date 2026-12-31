"""Matched, exploratory warm edit feedback on one Linux host."""
import hashlib
import json
import os
from pathlib import Path
import random
import re
import statistics
import subprocess
import tempfile
import time

N = 16
PAIRS = 12
SEED = 417823
LANGS = ("blood", "rust")
OUT = Path("receipts")
BASE = sum(5 * i + 1 for i in range(1, N + 1))


def generate(root, lang):
    blood = lang == "blood"
    src = root / ("app" if blood else "src")
    src.mkdir()
    if blood:
        (root / "workspace.blood").write_text('Workspace { members: ["app"] }\n')
        (src / "package.blood").write_text('Package { name: "app", entry: "app.main" }\n')
    else:
        (root / "Cargo.toml").write_text('[package]\nname="app"\nversion="0.1.0"\nedition="2021"\n')
    calls = []
    for i in range(1, N + 1):
        calls.append(f'm{i}{"." if blood else "::"}value(5)')
        body = f'fn leaf(x: i64) -> i64 {{ x * {i} + 1 }}\npub fn value(x: i64) -> i64 {{ leaf(x) }}\n'
        checks = [f"value(5) == {5*i+1} || value(5) == {5*i+2}",
                  f"value(5) - value(2) == {3*i}"]
        if blood:
            text = f'namespace app.m{i}\npriv {body}test "feedback{i}" {{\n'
            text += "".join(f"    assert {c}\n" for c in checks) + "}\n"
            (src / f"m{i}.blood").write_text(text)
        else:
            text = body + "#[test]\nfn feedback() {\n"
            text += "".join(f"    assert!({c});\n" for c in checks) + "}\n"
            (src / f"m{i}.rs").write_text(text)
    expr = " + ".join(calls)
    if blood:
        (src / "main.blood").write_text('namespace app\npub fn main() needs { std.sys.Stdio } fails { std.sys.IoError } {\n'
                                       f'    let total = {expr}\n    std.sys.Stdio.write_out("$total\\n")?\n}}\n')
        return src / "m1.blood"
    mods = "".join(f"mod m{i};\n" for i in range(1, N+1))
    (src / "main.rs").write_text(mods + 'fn main() { println!("{}", ' + expr + '); }\n')
    return src / "m1.rs"


def trial(lang, task, pair, position):
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp) / "workspace"
        root.mkdir()
        leaf = generate(root, lang)
        env = dict(os.environ, XDG_CACHE_HOME=str(Path(tmp) / "cache"),
                   CARGO_TARGET_DIR=str(root / "target"), CARGO_INCREMENTAL="1")
        db = ["--db", str(Path(tmp) / "store")]
        blood = lang == "blood"
        cmd = ["blood", task, *db] if blood else ["cargo", task, "--offline"]
        if blood and task == "test":
            cmd += ["--engine", "native"]
        ctx = dict(language=lang, task=task, pair=pair, position=position)

        def invoke(phase, args, fail=False):
            start = time.perf_counter_ns()
            p = subprocess.run(args, cwd=root, env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
            elapsed = time.perf_counter_ns() - start
            stdout, stderr = (s.decode(errors="replace") for s in (p.stdout, p.stderr))
            row = dict(**ctx, phase=phase, argv=args, wall_ns=elapsed, returncode=p.returncode,
                       stdout=stdout, stderr=stderr, leaf_sha256=hashlib.sha256(leaf.read_bytes()).hexdigest())
            with (OUT / "commands.jsonl").open("a") as stream:
                print(json.dumps(row), file=stream)
            if bool(p.returncode) != fail:
                raise RuntimeError((ctx, phase, stdout, stderr))
            return row

        def gate(expected):
            if blood:
                invoke("build", ["blood", "build", "app.main", *db, "-o", str(root / "native")])
                exe = root / "native"
            else:
                invoke("build", ["cargo", "build", "--offline"])
                exe = root / "target/debug/app"
            result = invoke("output", [str(exe)])["stdout"].strip()
            if result != str(expected):
                raise ValueError((ctx, result, expected))

        if task == "baseline":
            gate(BASE)
            return
        original = leaf.read_text()
        for phase in ("prime", "edit"):
            if phase == "edit":
                leaf.write_text(original.replace("+ 1 }", "+ 2 }", 1))
            row = invoke(phase, cmd)
            log = row["stdout"] + row["stderr"]
            if task == "test":
                pattern = r"executed=(\d+) passed=(\d+)" if blood else r"test result: ok. (\d+) passed"
                counts = re.search(pattern, log)
                if not counts or not int(counts[1]) or (not blood or phase == "prime") and int(counts[1]) != N:
                    raise ValueError(log)
                row["executed"] = int(counts[1])
            elif not blood and "Checking app " not in log:
                raise ValueError(log)
        gate(BASE + 1)
        if pair == 0 and task == "test":
            leaf.write_text(original.replace("+ 1 }", "+ 9 }", 1))
            bad = invoke("negative_control", cmd, fail=True)
            log = bad["stdout"] + bad["stderr"]
            if ("feedback1" if blood else "m1::feedback") not in log:
                raise ValueError(log)
        sample = {k: v for k, v in row.items() if k not in ("stdout", "stderr", "argv")}
        with (OUT / "samples.jsonl").open("a") as stream:
            print(json.dumps(sample), file=stream)
        return sample


def main():
    OUT.mkdir(exist_ok=True)
    if (OUT / "commands.jsonl").exists():
        raise FileExistsError("Use fresh receipts")
    for lang in LANGS:
        trial(lang, "baseline", -1, 0)
    rng = random.Random(SEED)
    schedule = []
    for task in ("check", "test"):
        schedule += [(task, order) for order in [LANGS, LANGS[::-1]] * (PAIRS // 2)]
    rng.shuffle(schedule)
    samples = []
    for pair, (task, langs) in enumerate(schedule):
        print(pair, task, langs, flush=True)
        for position, lang in enumerate(langs):
            samples.append(trial(lang, task, pair, position))
    medians = {task: {lang: statistics.median(r["wall_ns"] for r in samples
               if r["language"] == lang and r["task"] == task) for lang in LANGS} for task in ("check", "test")}
    report = dict(complete=True, exploratory=True, commit=os.environ.get("GITHUB_SHA"),
                  seed=SEED, modules=N, pairs_per_task=PAIRS, baseline=BASE, edited=BASE+1, median_ns=medians)
    (OUT / "run.json").write_text(json.dumps(report, indent=2) + "\n")
    print(report)


if __name__ == "__main__":
    main()
