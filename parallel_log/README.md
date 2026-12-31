# Parallel NDJSON logs

Run from the repository root with Python 3.11+. This standalone harness reuses
the main harness's affinity, language ordering, hashing and JSON helpers.
It leaves the other stages and their configuration unchanged.

## Setup and smoke checks

```sh
python -m unittest -v test_parallel_log
python parallel_log_bench.py fixture fixtures/log-example
python parallel_log_bench.py verify-blood
python parallel_log_bench.py smoke blood rust go
```

The fixture command creates a new directory with 256 records, the serial
Python reference output and a SHA-256 manifest. Smoke builds and checks
each selected language at 1, 2 and 4 workers in a temporary directory.
For an individual adapter use e.g. `python parallel_log_bench.py smoke go`.
The Python tests exercise the schedule and timing with synthetic data.
`verify-blood` runs check, lint, VM tests on embedded smoke data for each
partition count and release IR generation. It cannot verify native I/O or
thread scheduling.

Install Blood 0.0.28 with its matching share directory and put its bin
directory on PATH. Native linking requires Clang 16+ and platform SDKs.
Use a recent stable Rust with Cargo supporting lockfile v4 and Go 1.22+.
Cargo builds in release mode with the committed lockfile. Go uses its
standard optimized build. The harness places binaries in bin/.

## Input and result contract

Every native adapter takes `DIRECTORY OUTPUT WORKERS`. The harness sets
`BLOOD_THREADS` and `GOMAXPROCS` to WORKERS before launching each process.
The valid input is exactly 16 generated UTF-8 shards named 0.ndjson
through 15.ndjson. Seed 1729 and shard sizes are independent of the
schedule and worker count. Worker i processes shards i, i + WORKERS, ...
in order. Each worker reads a whole shard at a time and decodes every
record into a typed object with service and message strings plus unsigned
64-bit status and bytes. Libraries are std.json, serde_json and encoding/json.

Keep status 500 through 599 inclusive. Accumulate count and sum of bytes
per service in private maps. Join all workers, merge maps in worker order
and write one LF-terminated TSV row per retained service in ascending
ASCII service order, with service, count and sum and no header.
Inputs exercise 499/500/599/600, zero and above-32-bit values, keys
unique to each shard and shared across all shards, changing field order,
escaped text, Unicode, CRLF, LF and missing final newlines. Malformed
records, duplicate fields and blank lines are outside the input domain.

Blood uses PoolTasks with explicit parallel arms and checks its pool width.
Rust starts scoped OS threads before joining. Go starts goroutines and
waits on a WaitGroup with GOMAXPROCS set to the requested width. Worker
counts describe logical aggregation jobs. Runtime support threads may vary.

## Future measurements

Use a dedicated Linux x86-64 host with GNU time at /usr/bin/time and four
or more available CPUs. Choose distinct physical cores within the allowed
mask. Check host quota and contention first. The harness rejects fewer
than four distinct CPUs, unavailable CPUs and visible cgroup v2 quotas
below four CPUs. Every invocation inherits the same selected mask.

```sh
python parallel_log_bench.py run --size small --cpus 0,1,2,3 --samples 9 --output results/log-small
```

Choose a fresh output directory. Small has 100,000 records and large has
1,000,000. Generate once before timing and hash every shard immediately
before each launch to check and prime the same inputs. One warmup block
and each measured block cover all nine combinations, with shuffled worker
counts and balanced language positions. The default schedule seed is 42.

One monotonic wall window surrounds GNU time and the native process,
including launch, worker creation, reading, parsing, filtering, aggregation,
joining, merge, sorting, output and exit. Compare output SHA-256 against
the independent serial reduction after every launch, including warmups.
A failure aborts the run and leaves run.json incomplete.

raw.jsonl records verified invocations, including phase, order, workers,
language, output digest, wall ns, records/s, MiB/s of input, peak RSS in
KiB and user/system CPU seconds. CPU seconds divided by elapsed seconds
can help check native concurrency on sufficiently long samples. run.json
records host, affinity, versions, binary and fixture hashes and per-language
medians excluding warmups. Speedup divides the language's median one-worker
wall time by its median wall time at the selected count.
