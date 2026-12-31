"""Deterministic inputs and the reference implementation for smoke checks."""

import argparse
from collections import defaultdict, deque
import csv
import hashlib
import heapq
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
import random
import time


SIZES = {
    "smoke": (200, 40, 8, 4, 3),
    "small": (100_000, 2_000, 64, 8, 8),
    "large": (1_000_000, 50_000, 256, 8, 16),
}
HTTP_RECORDS = tuple({"id": index, "name": f"record-{index}", "value": index * 17 % 1009}
                     for index in range(4096))


def digest(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def csv_result(totals):
    return "".join(f"{group}\t{totals[group]}\n" for group in sorted(totals)).encode()


def graph_result(distances):
    return "".join(" ".join(map(str, row)) + "\n" for row in distances).encode()


def reference_distances(edges, source):
    """Relax edges until the queue is empty, independently of Dijkstra's heap."""
    distances = [-1] * len(edges)
    distances[source] = 0
    pending = deque([source])
    queued = {source}
    while pending:
        vertex = pending.popleft()
        queued.remove(vertex)
        for target, weight in edges[vertex]:
            candidate = distances[vertex] + weight
            if distances[target] == -1 or candidate < distances[target]:
                distances[target] = candidate
                if target not in queued:
                    pending.append(target)
                    queued.add(target)
    return distances


def generate(directory, size):
    rows, vertices, groups, fanout, queries = SIZES[size]
    directory.mkdir(parents=True, exist_ok=True)
    rng = random.Random(417823)
    totals = defaultdict(int)
    csv_path = directory / "input.csv"
    with csv_path.open("w", encoding="ascii", newline="") as stream:
        writer = csv.writer(stream)
        writer.writerow(("group", "amount", "description"))
        for index in range(rows):
            group = f"group-{rng.randrange(groups):04d}"
            if index % 11 == 0:
                group += ', "quoted"'
            amount = rng.randrange(-9999, 10000)
            description = ("", 'note, with "quotes"', "a\r\nmultiline note")[index % 3]
            writer.writerow((group, amount, description))
            totals[group] += amount
    csv_expected = directory / "csv.expected"
    csv_expected.write_bytes(csv_result(totals))

    active_vertices = vertices - 2
    edges = [[((vertex + 1) % active_vertices, 1)] + [
        (rng.randrange(active_vertices), rng.randrange(1, 101))
        for _ in range(fanout - 1)
    ] for vertex in range(active_vertices)] + [[], []]
    sources = [*rng.sample(range(active_vertices), queries - 1), vertices - 1]
    graph_path = directory / "graph.txt"
    with graph_path.open("w", encoding="ascii", newline="\n") as stream:
        stream.write(f"{vertices} {active_vertices * fanout} {queries}\n")
        for vertex, neighbors in enumerate(edges):
            for target, weight in neighbors:
                stream.write(f"{vertex} {target} {weight}\n")
        stream.write(" ".join(map(str, sources)) + "\n")
    graph_expected = directory / "graph.expected"
    graph_expected.write_bytes(graph_result(reference_distances(edges, src) for src in sources))
    files = (csv_path, csv_expected, graph_path, graph_expected)
    manifest = {"size": size, "csv_rows": rows, "vertices": vertices, "queries": queries,
                "files": {path.name: {"sha256": digest(path), "bytes": path.stat().st_size}
                          for path in files}}
    (directory / "manifest.json").write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")
    return manifest


def reference_csv(path, output):
    totals = defaultdict(int)
    with path.open(encoding="ascii", newline="") as stream:
        for row in csv.DictReader(stream):
            totals[row["group"]] += int(row["amount"])
    output.write_bytes(csv_result(totals))


def shortest_paths(offsets, targets, weights, source):
    distances = [-1] * (len(offsets) - 1)
    distances[source] = 0
    heap = [(0, source)]
    while heap:
        distance, vertex = heapq.heappop(heap)
        if distance != distances[vertex]:
            continue
        for index in range(offsets[vertex], offsets[vertex + 1]):
            target = targets[index]
            candidate = distance + weights[index]
            if distances[target] == -1 or candidate < distances[target]:
                distances[target] = candidate
                heapq.heappush(heap, (candidate, target))
    return distances


def reference_graph(path, output, timing):
    with path.open(encoding="ascii") as stream:
        vertices, edge_count, _ = map(int, stream.readline().split())
        offsets = [0] * (vertices + 1)
        targets, weights = [], []
        for _ in range(edge_count):
            vertex, target, weight = map(int, stream.readline().split())
            offsets[vertex + 1] += 1
            targets.append(target)
            weights.append(weight)
        sources = list(map(int, stream.readline().split()))
    for vertex in range(vertices):
        offsets[vertex + 1] += offsets[vertex]
    started = time.perf_counter_ns()
    results = [shortest_paths(offsets, targets, weights, source) for source in sources]
    elapsed = time.perf_counter_ns() - started
    output.write_bytes(graph_result(results))
    timing.write_text(str(elapsed), encoding="ascii")


class LookupHandler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def do_POST(self):
        try:
            length = int(self.headers.get("Content-Length", 0))
            request = json.loads(self.rfile.read(length))
        except (ValueError, TypeError):
            request = None
        index = request.get("id") if isinstance(request, dict) else None
        status, response = 400, {"error": "invalid request"}
        if self.path != "/lookup":
            status, response = 404, {"error": "not found"}
        elif type(index) is int:
            if 0 <= index < len(HTTP_RECORDS):
                status, response = 200, HTTP_RECORDS[index]
            else:
                status, response = 404, {"error": "not found"}
        body = json.dumps(response, separators=(",", ":")).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *_args):
        pass


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    subcommands = parser.add_subparsers(dest="workload", required=True)
    for workload in ("csv", "graph"):
        command = subcommands.add_parser(workload)
        command.add_argument("input", type=Path)
        command.add_argument("output", type=Path)
        if workload == "graph":
            command.add_argument("timing", type=Path)
    http = subcommands.add_parser("http")
    http.add_argument("bind")
    http.add_argument("port", type=int)
    args = parser.parse_args()
    if args.workload == "csv":
        reference_csv(args.input, args.output)
    elif args.workload == "graph":
        reference_graph(args.input, args.output, args.timing)
    else:
        with ThreadingHTTPServer((args.bind, args.port), LookupHandler) as server:
            server.serve_forever()


if __name__ == "__main__":
    main()
