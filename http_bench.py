"""HTTP/1.1 benchmark. Scoring requires Linux on both hosts and Vegeta 12.12.0
on the SSH client. Supply the server's direct HTTP origin or /lookup URL.
"""

import base64
from contextlib import contextmanager
import inspect
import ipaddress
import json
import math
from pathlib import Path
import platform
import random
import shlex
import socket
import subprocess
import sys
import time
from urllib.parse import urlsplit

from workload import HTTP_RECORDS


VERSION = "12.12.0"
BOOT_ID = Path("/proc/sys/kernel/random/boot_id")
ATTACK = ["vegeta", "attack", "-format=json", "-http2=false", "-keepalive=true",
          "-redirects=-1", "-timeout=2s", "-max-workers=4096", "-connections=4096"]


def _cases():
    for index in (0, 1, 137, 2048, len(HTTP_RECORDS) - 1):
        yield "/lookup", json.dumps({"id": index}), 200, HTTP_RECORDS[index]
    for body in ('{', '{}', '{"id":"1"}', '{"id":true}', '{"id":1.5}', '[]'):
        yield "/lookup", body, 400, {"error": "invalid request"}
    for index in (-1, len(HTTP_RECORDS)):
        yield "/lookup", json.dumps({"id": index}), 404, {"error": "not found"}
    yield "/other", '{"id":0}', 404, {"error": "not found"}


def _probe(host, port, cases):
    import http.client
    import json

    conn = http.client.HTTPConnection(host, port, timeout=3)
    try:
        conn.connect()
        original = conn.sock
        for route, body, status, expected in cases:
            conn.request("POST", route, body, {"Content-Type": "application/json"})
            response = conn.getresponse()
            data = response.read(4097)
            if (response.version != 11 or conn.sock is not original or response.will_close
                    or response.headers.get_content_type() != "application/json"
                    or response.status != status or len(data) > 4096
                    or json.dumps(json.loads(data), sort_keys=True) != json.dumps(expected, sort_keys=True)):
                raise RuntimeError(f"HTTP parity failed for {route} {body}: {response.status} {data[:180]!r}")
    finally:
        conn.close()


@contextmanager
def _server(command, host, port, log=None):
    address = "127.0.0.1" if host == "0.0.0.0" else "::1" if host == "::" else host
    if not 1 <= port <= 65535:
        raise ValueError("Specify a nonzero HTTP port")
    # Refuse an existing listener before spawning the benchmark process.
    family, kind, _, _, endpoint = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)[0]
    with socket.socket(family, kind) as check:
        if sys.platform == "linux":
            check.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        check.bind(endpoint)
    proc = subprocess.Popen([*command, host, str(port)], stdin=subprocess.DEVNULL,
                            stdout=log, stderr=log)
    try:
        deadline = time.monotonic() + 15
        while proc.poll() is None:
            try:
                _probe(address, port, _cases())
                break
            except ConnectionRefusedError:
                if time.monotonic() >= deadline:
                    raise TimeoutError(f"Server startup timed out: {command}")
                time.sleep(.05)
        if proc.poll() is not None:
            raise RuntimeError(f"Server exited with {proc.returncode}: {command}")
        yield proc
        if proc.poll() is not None:
            raise RuntimeError(f"Server exited during benchmark: {command}")
    finally:
        if proc.poll() is None:
            proc.terminate()
            try:
                proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait()


def smoke(command, host, port):
    with _server(command, host, port):
        pass


def _remote():
    """Executed on the client via SSH. Keep disk and network export outside attack time."""
    import json
    import os
    from pathlib import Path
    import platform
    import re
    import subprocess
    import sys
    import tempfile
    import time

    args = json.load(sys.stdin)
    if sys.platform != "linux":
        raise RuntimeError("Linux load generator required")
    boot = Path("/proc/sys/kernel/random/boot_id").read_text().strip()
    if boot == args["server_boot"] or boot != args.get("client_boot", boot):
        raise RuntimeError("Use a separate, stable Linux load generator")
    for key in list(os.environ):
        if key.lower() in ("http_proxy", "https_proxy", "all_proxy"):
            del os.environ[key]
    version = subprocess.check_output(["vegeta", "-version"], text=True,
                                      stderr=subprocess.STDOUT, timeout=5)
    if not re.search(r"^Version:\s*v?" + re.escape(args["version"]) + r"\s*$", version, re.M):
        raise RuntimeError("Unexpected Vegeta build: " + version)
    if "attack" not in args:
        print(json.dumps(dict(boot=boot, host=platform.node(), kernel=platform.platform(),
                              cpus=os.cpu_count(), vegeta=version, python=platform.python_version())))
        return
    _probe(args["host"], args["port"], args["cases"])
    with tempfile.TemporaryDirectory() as folder:
        targets = args["targets"].encode()
        files = []
        # Start the measurement before processing or transferring warmup data.
        for phase in ("warmup", "trial"):
            raw = str(Path(folder) / phase)
            duration = args[phase]
            start = time.monotonic()
            subprocess.run(args["attack"] + [f"-duration={duration}s", "-output=" + raw],
                           input=targets, check=True, timeout=duration + 10)
            files.append((raw, time.monotonic() - start))
        for raw, elapsed in files:
            report = subprocess.check_output(["vegeta", "report", "-type=json", raw], timeout=60)
            print(json.dumps({"wall_seconds": elapsed, "vegeta": json.loads(report)}), flush=True)
            subprocess.run(["vegeta", "encode", "-to=json", raw], check=True, timeout=180)


def _ssh(destination, payload, stream, timeout):
    code = inspect.getsource(_probe) + "\n" + inspect.getsource(_remote) + "\n_remote()"
    subprocess.run(["ssh", "-T", "-oBatchMode=yes", "-oConnectTimeout=10",
                    "-oStrictHostKeyChecking=yes", "--", destination,
                    shlex.join(["python3", "-c", code])],
                   input=json.dumps(payload).encode(), stdout=stream, check=True, timeout=timeout)


def _targets(url, seed):
    ids = list(range(len(HTTP_RECORDS)))
    random.Random(seed).shuffle(ids)
    return "".join(json.dumps({
        "method": "POST", "url": url, "header": {"Content-Type": ["application/json"]},
        "body": base64.b64encode(f'{{"id":{index}}}'.encode()).decode()
    }) + "\n" for index in ids)


def _summarize(stream, rate, seconds):
    count = errors = timeouts = invalid = 0
    # Each phase begins with its report followed by exactly N JSON receipts.
    header = json.loads(stream.readline())
    report = header["vegeta"]
    for _ in range(report["requests"]):
        receipt = json.loads(stream.readline())
        count += 1
        error = (receipt.get("error") or "").lower()
        if error or receipt["code"] != 200:
            errors += 1
            timeouts += int("timeout" in error or "deadline exceeded" in error)
            continue
        try:
            record = json.loads(base64.b64decode(receipt["body"]))
            index = record["id"]
            if (type(index) is not int or not 0 <= index < len(HTTP_RECORDS)
                    or type(record["value"]) is not int or record != HTTP_RECORDS[index]):
                invalid += 1
        except (ValueError, TypeError, KeyError):
            invalid += 1
    if not count or count != report["requests"]:
        raise RuntimeError("Missing Vegeta receipts")
    # Vegeta duration spans first to last start. Include the last interval and
    # never inflate achieved rates for an early stop or a short sample.
    span = max(seconds, report["duration"] / 1e9 + 1 / rate)
    achieved = count / span
    completed = max(seconds, (report["duration"] + report["wait"]) / 1e9)
    met = achieved >= .99 * rate
    return dict(offered_rps=rate, achieved_rps=achieved, rate_met=met,
                successful_rps=(count - errors - invalid) / completed,
                requests=count, errors=errors + invalid, timeouts=timeouts,
                invalid_responses=invalid, valid=met and not (errors or invalid),
                p95_ms=report["latencies"]["95th"] / 1e6,
                p99_ms=report["latencies"]["99th"] / 1e6,
                wall_seconds=header["wall_seconds"])


def _rss(pid):
    for line in Path(f"/proc/{pid}/status").read_text().splitlines():
        if line.startswith("VmHWM:"):
            return int(line.split()[1])
    raise RuntimeError("Missing server VmHWM")


def _save(path, data):
    path.write_text(json.dumps(data, indent=2, default=str) + "\n", encoding="utf-8")


def run(commands, *, output, bind, port, server_url, client_ssh, rates, trials,
        seconds, warmup_seconds, seed):
    """Run a fresh server per language, rate and replicate, retaining all trials."""
    if sys.platform != "linux" or not client_ssh or not server_url:
        raise ValueError("HTTP scoring requires Linux, --client-ssh and --server-url")
    url = urlsplit(server_url)
    if (url.scheme != "http" or not url.hostname or url.username is not None
            or (url.port or 80) != port or url.path not in ("", "/", "/lookup")
            or url.query or url.fragment):
        raise ValueError("Expected direct http://server:port[/lookup]")
    # Pin the destination to a local interface, avoiding split DNS on the client.
    family, kind, _, _, addr = socket.getaddrinfo(url.hostname, 0, type=socket.SOCK_STREAM)[0]
    ip = ipaddress.ip_address(addr[0])
    if ip.is_loopback or ip.is_unspecified or ip.is_multicast:
        raise ValueError("Server URL must address the server from the client")
    with socket.socket(family, kind) as check:
        check.bind(addr)
    authority = f"[{ip}]" if ip.version == 6 else str(ip)
    rates = list(rates)
    if (not commands or not rates or type(trials) is not int or trials < 1
            or any(type(r) is not int or r <= 0 for r in rates)
            or any(not math.isfinite(d) or d <= 0 for d in (seconds, warmup_seconds))):
        raise ValueError("Expected positive rates, trial count and durations")
    output.mkdir(parents=True, exist_ok=True)
    base = dict(version=VERSION, server_boot=BOOT_ID.read_text().strip())
    with (output / "client.json").open("xb") as stream:
        _ssh(client_ssh, base, stream, 30)
    client = json.loads((output / "client.json").read_bytes())
    targets = _targets(f"http://{authority}:{port}/lookup", seed)
    (output / "targets.jsonl").write_bytes(targets.encode())
    base.update(client_boot=client["boot"], targets=targets, host=str(ip), port=port,
                cases=list(_cases()), warmup=warmup_seconds, trial=seconds)
    rng = random.Random(seed)
    order = []
    for trial in range(1, trials + 1):
        for rate in rng.sample(rates, len(rates)):
            for language in rng.sample(list(commands), len(commands)):
                order.append((trial, rate, language))
    result = dict(client=client, server=dict(host=platform.node(), kernel=platform.platform(),
                  python=platform.python_version(), commands=commands, bind=bind, port=port),
                  server_url=server_url, seed=seed, order=order, attack=ATTACK,
                  seconds=seconds, warmup_seconds=warmup_seconds, rate_tolerance=.01,
                  trials=[])
    _save(output / "summary.json", result)
    for number, (trial, rate, language) in enumerate(order, 1):
        prefix = f"{number:04d}"
        row = dict(trial=trial, language=language)
        with (output / f"{prefix}.log").open("xb") as log, _server(
                commands[language], bind, port, log) as server:
            path = output / f"{prefix}.jsonl"
            payload = dict(base, attack=[*ATTACK, f"-rate={rate}/s"])
            with path.open("xb") as stream:
                _ssh(client_ssh, payload, stream, seconds + warmup_seconds + 600)
            row["server_peak_rss_kib"] = _rss(server.pid)
        with path.open("rb") as stream:
            row["artifact"] = path.name
            row["warmup"] = _summarize(stream, rate, warmup_seconds)
            row.update(_summarize(stream, rate, seconds))
            if stream.read(1):
                raise RuntimeError(f"Unexpected extra receipts in {path}")
        result["trials"].append(row)
        _save(output / "summary.json", result)
    return result
