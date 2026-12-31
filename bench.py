"""Run matched Blood, Rust and Go benchmarks from the repository root."""

import argparse
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import platform
import random
import shutil
import socket
import statistics
import subprocess
import sys
import tempfile
import time
import tomllib

import workload


LANGS = ("blood", "rust", "go")
STAGES = ("csv", "graph", "http")
TIME = "/usr/bin/time"


def save(path, data):
    temporary = path.with_suffix(".tmp")
    temporary.write_text(json.dumps(data, indent=2, allow_nan=False, default=str) + "\n",
                         encoding="utf-8")
    temporary.replace(path)


def argv(value):
    if not isinstance(value, list) or not value or not all(
            isinstance(arg, str) and arg for arg in value):
        raise ValueError(f"Expected nonempty string argv array, got {value!r}")
    return value


def configuration(path, stages):
    with path.open("rb") as stream:
        config = tomllib.load(stream)
    for lang in LANGS:
        adapter = config.get(lang)
        if not isinstance(adapter, dict) or not isinstance(adapter.get("build", []), list):
            raise ValueError(f"Expected [{lang}] with optional build array")
        for key in (*stages, "version"):
            if key not in adapter:
                raise ValueError(f"Missing {lang}.{key}")
            argv(adapter[key])
        for command in adapter.get("build", []):
            argv(command)
    return config


def pin(cpus):
    if sys.platform != "linux" or platform.machine().lower() not in ("x86_64", "amd64"):
        raise RuntimeError("Scored runs require Linux x86-64. Use smoke on other hosts.")
    selected = {int(cpu) for cpu in cpus.split(",")}
    if not selected <= os.sched_getaffinity(0):
        raise ValueError(f"CPUs must belong to {sorted(os.sched_getaffinity(0))}")
    os.sched_setaffinity(0, selected)
    if os.sched_getaffinity(0) != selected:
        raise RuntimeError("Unable to set requested CPU affinity")
    return sorted(selected)


def measure(command, stage, directory, scratch, scored):
    source = directory / ("input.csv" if stage == "csv" else "graph.txt")
    output, timing, rss = (scratch / name for name in ("output", "ns", "rss"))
    for path in (output, timing, rss):
        path.unlink(missing_ok=True)
    args = [*command, str(source), str(output)]
    if stage == "graph":
        args.append(str(timing))
    elif scored:
        args = [TIME, "-f", "%M", "-o", str(rss), "--", *args]
    start = time.perf_counter_ns()
    subprocess.run(args, check=True)
    wall = time.perf_counter_ns() - start
    result = {"wall_ns": wall, "sha256": workload.digest(output)}
    if stage == "graph" or scored:
        path = timing if stage == "graph" else rss
        value = path.read_text(encoding="ascii").strip()
        if not value.isdecimal() or int(value) <= 0:
            raise ValueError(f"Invalid measurement in {path}: {value!r}")
        result["graph_ns" if stage == "graph" else "rss_kib"] = int(value)
    return result


def checked(command, stage, directory, scratch, manifest, scored=True):
    result = measure(command, stage, directory, scratch, scored)
    if result["sha256"] != manifest["files"][stage + ".expected"]["sha256"]:
        raise ValueError(f"Golden mismatch for {command} on {directory}")
    return result


def smoke():
    import http_bench

    with tempfile.TemporaryDirectory() as temp:
        directory = Path(temp)
        manifest = workload.generate(directory, "smoke")
        for stage in STAGES:
            command = [sys.executable, str(Path(workload.__file__).resolve()), stage]
            if stage == "http":
                host = "127.0.0.1"
                with socket.socket() as sock:
                    sock.bind((host, 0))
                    port = sock.getsockname()[1]
                http_bench.smoke(command, host, port)
            else:
                checked(command, stage, directory, directory, manifest, False)
            print(stage, "reference smoke passed")


def orders(count, rng):
    # Each triple balances positions. Each pair of triples covers all six orders.
    while count:
        first = rng.sample(LANGS, len(LANGS))
        for sequence in (first, first[::-1]):
            for i in rng.sample(range(3), 3):
                yield sequence[i:] + sequence[:i]
                count -= 1
                if not count:
                    return


def summarize(blocks, metric, seed):
    rng = random.Random(seed)
    values = {lang: [block[lang][metric] for block in blocks] for lang in LANGS}
    medians = {lang: statistics.median(series) for lang, series in values.items()}
    draws = {lang: [] for lang in LANGS[1:]}
    for _ in range(10000):
        indices = rng.choices(range(len(blocks)), k=len(blocks))
        sample = {lang: statistics.median(series[i] for i in indices)
                  for lang, series in values.items()}
        for lang in draws:
            draws[lang].append(sample["blood"] / sample[lang])
    ratios = {}
    for lang, distribution in draws.items():
        distribution.sort()
        ratios["blood/" + lang] = {"ratio": medians["blood"] / medians[lang],
                                   "ci95": [distribution[249], distribution[9749]]}
    return {"medians": medians, "ratios": ratios}


def benchmark(args, config, report, record):
    rng = random.Random(args.seed)
    with tempfile.TemporaryDirectory() as temp:
        for size in args.sizes:
            directory = args.output / "fixtures" / size
            manifest = workload.generate(directory, size)
            report["fixtures"][size] = manifest
            record()
            for stage in ("csv", "graph"):
                if stage not in args.stages:
                    continue
                blocks = []
                for phase, count in (("warmup", args.warmups), ("sample", args.samples)):
                    for index, order in enumerate(orders(count, rng)):
                        block = {}
                        for position, lang in enumerate(order):
                            context = dict(size=size, stage=stage, phase=phase, block=index,
                                           position=position, language=lang)
                            report["current"] = context
                            result = checked(config[lang][stage], stage, directory,
                                             Path(temp), manifest)
                            record({**context, **result})
                            block[lang] = result
                        if phase == "sample":
                            blocks.append(block)
                metrics = ("wall_ns", "rss_kib") if stage == "csv" else ("graph_ns",)
                report["summary"][f"{stage}/{size}"] = {
                    metric: summarize(blocks, metric, args.seed) for metric in metrics}
                report.pop("current")
                record()
                print(stage, size, "complete", flush=True)


def run(args):
    output = args.output.resolve()
    args.output = output
    affinity = pin(args.cpus)
    config = configuration(args.config, args.stages)
    output.mkdir(parents=True, exist_ok=False)
    print(output, flush=True)
    report = dict(complete=False, started=datetime.now(timezone.utc), options=vars(args),
                  host=dict(platform=platform.platform(), node=platform.node(),
                            machine=platform.machine(), python=sys.version, cpus=affinity,
                            cpu_count=os.cpu_count()),
                  config=config, builds=[], binaries={}, fixtures={}, summary={})

    def record(row=None):
        if row is None:
            save(output / "run.json", report)
        else:
            with (output / "raw.jsonl").open("a", encoding="utf-8") as stream:
                print(json.dumps(row), file=stream)

    def execute(command):
        entry = {"argv": command}
        report["builds"].append(entry)
        record()
        process = subprocess.run(command, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                 encoding="utf-8", errors="replace")
        entry.update(returncode=process.returncode, output=process.stdout)
        record()
        if process.returncode:
            raise RuntimeError(f"{command} failed: {process.stdout[-1000:]}")
        return process.stdout

    try:
        record()
        for name in ("cpuinfo", "meminfo"):
            shutil.copyfile(Path("/proc") / name, output / name)
        if "csv" in args.stages and "gnu time" not in execute([TIME, "--version"]).lower():
            raise RuntimeError("CSV requires GNU time at /usr/bin/time")
        for lang in LANGS:
            for command in config[lang].get("build", []):
                execute(command)
            execute(config[lang]["version"])
        for lang in LANGS:
            for stage in args.stages:
                program = config[lang][stage][0]
                executable = shutil.which(program)
                if not executable:
                    raise FileNotFoundError(program)
                path = Path(executable).resolve()
                report["binaries"][f"{lang}/{stage}"] = dict(path=path, sha256=workload.digest(path))
        record()
        if set(args.stages) & {"csv", "graph"}:
            benchmark(args, config, report, record)
        if "http" in args.stages:
            import http_bench

            report["current"] = {"stage": "http"}
            record()
            directory = output / "http"
            directory.mkdir()
            report["http"] = http_bench.run(
                {lang: config[lang]["http"] for lang in LANGS},
                output=directory, bind=args.bind, port=args.port, server_url=args.server_url,
                client_ssh=args.client_ssh, rates=args.rates, trials=args.trials,
                seconds=args.seconds, warmup_seconds=args.warmup_seconds, seed=args.seed)
            report.pop("current")
        report["complete"] = True
    except BaseException as error:
        report["error"] = repr(error)
        raise
    finally:
        report["finished"] = datetime.now(timezone.utc)
        record()


def positive(value):
    number = int(value)
    if number < 1:
        raise argparse.ArgumentTypeError("expected a positive integer")
    return number


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="action", required=True)
    commands.add_parser("smoke")
    fixtures = commands.add_parser("fixtures")
    fixtures.add_argument("--output", type=Path, default=Path("fixtures"))
    fixtures.add_argument("--sizes", nargs="+", choices=workload.SIZES, default=["small", "large"])
    score = commands.add_parser("run")
    score.add_argument("--config", type=Path, default=Path("adapters.toml"))
    score.add_argument("--output", type=Path, default=Path("results") / datetime.now(
        timezone.utc).strftime("%Y%m%dT%H%M%S.%fZ"))
    score.add_argument("--cpus", required=True, help="comma-separated logical CPU IDs")
    score.add_argument("--stages", nargs="+", choices=STAGES, default=["csv", "graph"])
    score.add_argument("--sizes", nargs="+", choices=workload.SIZES, default=["small", "large"])
    score.add_argument("--seed", type=int, default=417823)
    score.add_argument("--warmups", type=positive, default=5)
    score.add_argument("--samples", type=positive, default=20)
    score.add_argument("--bind", default="0.0.0.0")
    score.add_argument("--port", type=positive, default=8080)
    score.add_argument("--server-url")
    score.add_argument("--client-ssh")
    score.add_argument("--rates", type=positive, nargs="+")
    score.add_argument("--trials", type=positive, default=5)
    score.add_argument("--seconds", type=positive, default=60)
    score.add_argument("--warmup-seconds", type=positive, default=10)
    args = parser.parse_args()
    if args.action == "smoke":
        smoke()
    elif args.action == "fixtures":
        for size in args.sizes:
            workload.generate(args.output / size, size)
    else:
        if "http" in args.stages and not (args.client_ssh and args.server_url and args.rates):
            parser.error("HTTP requires --client-ssh, --server-url and --rates")
        for items in (args.stages, args.sizes, args.rates or []):
            if len(set(items)) != len(items):
                parser.error("Duplicate stages, sizes or rates")
        run(args)


if __name__ == "__main__":
    main()
