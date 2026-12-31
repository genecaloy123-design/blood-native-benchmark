# Blood adapter

Use [Blood 0.0.28](https://github.com/anomalyco/blood/releases/tag/v0.0.28)
with its matching share directory. Put the release bin directory on PATH.
The native backend needs Clang 16+ and a platform SDK. Windows x64 also
needs the MSVC libraries and Windows SDK. Set BLOOD_CC to the Clang path
if needed. The build script requires Python 3.11+.

From the repository root run

    python adapters/blood/build.py --verify
    python adapters/blood/build.py

The first command checks and lints the adapter, runs Blood VM tests including
the generated smoke data, then emits release LLVM IR in a temporary workspace.
It needs no Clang. It does not exercise the executable, filesystem calls,
clock, socket listener or HTTP framing. The second command builds the native
release executable at bin/blood-bench (bin/blood-bench.exe on Windows).

The build accepts BLOOD as a compiler path override. For harness version
reporting keep the same blood executable on PATH. The build downloads the
[matching source archive](https://codeload.github.com/anomalyco/blood/tar.gz/refs/tags/v0.0.28)
and checks its SHA-256 before staging the first-party packages. To work
offline set BLOOD_ARCHIVE to a local copy of that tar.gz. No Git installation
or global package installation is required.

The CLI follows workload.py. CSV uses the first-party RFC 4180 cursor and
assumes the generated header and column order. Graph input assumes sorted
source vertices and nonnegative weights. The binary heap uses two children
because the release's std.BinaryHeap uses four. The timer covers allocation,
initialization and search for all queries. Encoding and both writes follow
the timer. HTTP accepts a numeric IPv4 bind address, preloads 4096 records
once, and uses the first-party http.App server and std.json with signed
64-bit request IDs. The server is for isolated benchmark traffic only.

Upstream references include the [Blood skill](https://github.com/anomalyco/blood/blob/v0.0.28/skills/blood/SKILL.md),
[CSV cursor](https://github.com/anomalyco/blood/tree/v0.0.28/pkg/csv),
[HTTP server](https://github.com/anomalyco/blood/tree/v0.0.28/pkg/http)
and [heap implementation](https://github.com/anomalyco/blood/blob/v0.0.28/std/heap/binary_heap.blood).
