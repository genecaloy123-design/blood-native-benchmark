# Blood, Rust and Go workload benchmarks

Run from this directory with Python 3.11 or newer. The harness uses only the
Python standard library. To check the harness on Windows or Linux, run

```sh
python bench.py smoke
```

This generates temporary fixtures, launches the Python reference CSV and
graph programs, checks both outputs and the graph timer, and probes a local
HTTP server on an ephemeral loopback port. The server and files are cleaned
up automatically. This check exercises no native adapters and produces no scores.

## Run on Linux x86-64

Use an idle Linux x86-64 host with Python 3.11+ on PATH as `python`, a mounted
`/proc`, and GNU time at `/usr/bin/time` for CSV. Review the config before
running it because it executes local programs. All stages build all three
adapters by default.

* [Blood 0.0.28](adapters/blood/README.md) requires its matching share
  directory, Clang 16+ and a platform SDK. The release builder downloads
  and checks the SHA-256 of the matching source archive. For offline builds
  set `BLOOD_ARCHIVE` to the same tarball. If you set `BLOOD`, use that
  compiler path in the TOML version command too.
* Use Rust with Cargo supporting lockfile format 4 and the locked crates.
  The release build uses `--locked` and needs registry access or cached
  dependencies. Keep `rustc -Vv` on the same toolchain as Cargo.
* Use Go 1.22 or newer. The builder uses `go build -trimpath` with the
  standard library. Ensure `go version` reports the toolchain used to build.

```sh
cp adapters.example.toml adapters.toml
python -c 'import os; print(sorted(os.sched_getaffinity(0)))'
python bench.py run --cpus 2,3 --stages csv graph --sizes small large
```

Choose logical CPUs from the printed set. The harness pins itself before
building and launching children so every adapter inherits the same mask.
Keep CPU allocation, frequency policy, compiler options and background load
fixed across runs. Pinning alone does not reserve the cores. Use
`--stages csv` or `--stages graph` for a single workload. To check native
integration quickly, add `--sizes smoke --warmups 1 --samples 2`. Treat this
short run as a diagnostic only.

Each TOML section (`[blood]`, `[rust]`, `[go]`) specifies an optional ordered
list of build commands and one version command. Each command is a string
array, executed directly from the repository root without shell expansion.
Set each selected workload key to the native executable followed by any fixed
arguments, including its subcommand. The harness hashes the executable at
argv[0], so avoid wrapper scripts. To use prebuilt binaries omit the build
key and supply a version command that identifies the toolchain used.
Select a different file with `--config PATH`.

## Exploratory GitHub Actions run

Launch the [workflow](.github/workflows/native-benchmark.yml) from
**Actions → Exploratory native CSV and graph → Run workflow**.
Each attempt needs a fresh dispatch. The job skips private repositories and fixes
the [free standard public runner](https://docs.github.com/en/actions/reference/runners/github-hosted-runners)
to `ubuntu-24.04` (4 x64 CPUs, 16 GB RAM, 14 GB SSD). Keep this label to avoid paid runners.

One VM runs Python smoke, builds all three native adapters, checks CSV and graph
on smoke fixtures, then samples small fixtures (one warmup and three samples per size).
These shared-host timings are exploratory only. The workflow skips all HTTP tests.
Download the one-day `exploratory-csv-graph-*` artifact for logs and available
receipts, including partial results on failure. Check `exploratory/run.json` for
`"complete": true`. Use a controlled host for scores.

## Fixtures and adapter contracts

`python bench.py fixtures --sizes smoke small large` writes inspectable
fixtures to `fixtures/<size>/`. Use `--output DIR` to change that parent.
CSV and graph runs generate their own copies in the results directory.
`workload.py` fixes the generator seed at 417823 independently of run order.

| Size | CSV data rows | Graph vertices | Outgoing edges per active vertex | Sources |
| --- | ---: | ---: | ---: | ---: |
| smoke | 200 | 40 | 4 | 3 |
| small | 100,000 | 2,000 | 8 | 8 |
| large | 1,000,000 | 50,000 | 8 | 16 |

The following arguments are appended to the configured command. Exit zero
on success. Every CSV and graph invocation, including warmups, must write a
fresh output matching the golden SHA-256 exactly.

* **CSV** takes `INPUT OUTPUT`. Parse the ASCII CSV header
  `group,amount,description` and data with CRLF, escaped quotes, embedded
  commas and multiline fields. Sum signed integer amounts by decoded group.
  Write sorted group names, a tab, the decimal sum and LF per group.
  The golden totals come directly from generation. Monotonic wall time
  includes GNU time launch, process startup, parsing, aggregation, sorting,
  writing and exit. GNU time reports maximum resident set size in KiB.
  Validation runs after timing. Filesystem caches are left warm.
* **Graph** takes `INPUT OUTPUT TIMING`. Read the vertex, directed edge and
  query counts, then source/target/positive-weight triples grouped by source
  and a final line of source IDs. Two vertices are isolated. Build compressed
  sparse row (CSR) arrays in input order before timing. Match the reference
  Dijkstra implementation with a binary min-heap ordered by distance and
  vertex, strict improvements and stale-entry skipping. Time the entire
  batch, including per-query initialization and retaining results, using a
  monotonic clock. Write one positive decimal nanosecond count to TIMING.
  Exclude parsing, CSR construction and serialization. Write each distance
  vector in vertex order as space-separated integers with LF, using -1 for
  unreachable vertices. On x86-64 the three native adapters use separate
  64-bit offset, target and weight arrays. Blood uses signed distances with
  -1 for unreachable vertices. Rust and Go use unsigned distances with the
  maximum value as the sentinel, converted to -1 on output. The generated
  paths fit both representations. Independent queue-based relaxation supplies the
  golden distances. Only the preloaded batch time enters graph comparisons.
* **HTTP** takes `BIND PORT`. Serve persistent HTTP/1.1 JSON POST requests at
  `/lookup`. Integer IDs 0 through 4095 return status 200 with fields `id`,
  `name` (`record-<id>`) and `value` (17 times the ID modulo 1009). Invalid
  JSON, missing IDs and non-integer IDs return 400 with
  `{"error":"invalid request"}`. Out-of-range IDs and other paths return
  404 with `{"error":"not found"}`. Use signed 64-bit integer IDs for
  cross-adapter tests. Blood decodes the request ID as an i64.

## HTTP load test

Run the command on the benchmark server. Use a separate Linux load generator
with `python3` and Vegeta 12.12.0 on the noninteractive SSH PATH and
sufficient temporary disk. Configure noninteractive SSH and a verified
known-host entry in advance. Use a private test network and a numeric IPv4
address assigned to the server and reachable from the client. Use the same
port for the listener and URL. Replace the example addresses and select
offered requests per second explicitly.

```sh
python bench.py run --cpus 2,3 --stages http \
  --bind 192.0.2.10 --port 8080 --server-url http://192.0.2.10:8080 \
  --client-ssh bench@192.0.2.20 --rates 500 1000 2000
```

The harness checks distinct Linux boot IDs, randomizes rate and adapter order,
and launches a fresh foreground server for each trial. Local and remote
parity checks cover successful and invalid requests on persistent connections.
Each rate and language gets five trials, each with a 10-second warmup and
60-second measurement. Override with `--trials`, `--warmup-seconds` and
`--seconds`. The client cycles through seeded targets using HTTP/1.1
keep-alive and a two-second timeout. Server shutdown runs on normal exit,
failure or interruption, escalating to a kill if needed. Client temporary
files are removed on normal cleanup.

Inspect `http/summary.json`, the target list, client details, server logs and
one JSONL file per trial. Each file contains a warmup report and its receipts,
then the measurement report and its receipts. The two Vegeta processes run
back to back before receipt export. Latency percentiles come from Vegeta.
Achieved rate uses request starts over the larger of the requested duration
and the first-to-last start span plus one offered interval. Successful rate
counts valid completions over at least the requested duration, including
any extra time until the last response. Server peak RSS includes warmup.
Compare achieved and successful requests per second,
p95/p99 latency, errors, timeouts and peak server RSS at equal offered rates.
Flag trials below 99% of offered rate or with errors or invalid responses.
A completed run can contain invalid trials. Inspect warmup validity separately.
Parity probes match specific requests and replies. During load, the validator
checks each record against its returned ID without matching it to a request.
Check client saturation and network limits before interpreting throughput.
Allow disk space for every
request and response receipt.

## Interpreting the results

Each run creates a new UTC-named directory under `results/`, or a fresh
directory specified by `--output PATH`. The harness records host and CPU
details, affinity, config, build and version output, binary hashes, fixture
manifests, settings and summaries in `run.json` and adjacent files.
`raw.jsonl` receives one row per validated CSV or graph invocation, with
zero-based block and execution position. Preserve the entire directory.
If interrupted, treat a missing or false `complete` flag as incomplete.
Start another run in a new directory.

For each size and workload the defaults are five warmup blocks followed by
20 measured blocks (`--warmups`, `--samples`). Each block runs each language
once, sequentially. Randomized rotations balance position every three blocks
and cover all six orders every six blocks. The default `--seed` is 417823.
Only measured blocks enter the summaries.

For each metric the reported ratios divide the Blood median by the Rust or
Go median. A time ratio of 1.2 means Blood took 20% longer. For RSS it means
20% higher peak memory. The 95% percentile intervals use 10,000 paired
bootstrap draws, resampling whole blocks independently with replacement
and recomputing the ratio of medians. This assumes independent, identically
distributed blocks. Thermal drift or serial correlation can make these
intervals too narrow. Repeat on controlled hosts before generalizing.
HTTP reports individual trials separately.
