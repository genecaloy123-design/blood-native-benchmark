"""Smoke-only tests. No native compiler or scored run required."""

from collections import Counter
import itertools
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

import parallel_log_bench as logs


class ParallelLogTests(unittest.TestCase):
    def test_fixture(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            first = logs.generate(root / "a", "smoke")
            self.assertEqual(first, logs.generate(root / "b", "smoke"))
            self.assertEqual(len(first["files"]), 16)
            self.assertEqual(first["records"], 256)
            self.assertEqual(first["golden"],
                             "e9caa99e6d1e65644c62ec0651b7354ecadb25dd0d566a9e79774222503279d0")
            golden = (root / "a/log.expected").read_bytes()
            self.assertIn(b"shared\t32\t68719476856\n", golden)
            self.assertNotIn(b"excluded", golden)
            for i in range(16):
                self.assertIn(f"edge-{i}\t1\t{i}\n".encode(), golden)

    def test_invoke(self):
        script = """
import os, pathlib, sys
directory, output, n = sys.argv[1:]
assert os.environ["BLOOD_THREADS"] == os.environ["GOMAXPROCS"] == n
pathlib.Path(output).write_bytes((pathlib.Path(directory) / 'log.expected').read_bytes())
"""
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            data = root / "data"
            manifest = logs.generate(data, "smoke")
            for n in logs.WORKERS:
                result = logs.invoke([sys.executable, "-c", script], n, data, manifest, root, False)
                self.assertEqual(result["sha256"], manifest["golden"])
            (data / "log.expected").write_bytes(b"wrong")
            with self.assertRaisesRegex(ValueError, "Golden mismatch"):
                logs.invoke([sys.executable, "-c", script], 2, data, manifest, root, False)
            (data / "0.ndjson").write_bytes(b"")
            with self.assertRaisesRegex(ValueError, "Changed input"):
                logs.invoke([], 4, data, manifest, root, False)

    def test_schedule_and_summary(self):
        rows = list(logs.schedule(3, 17))
        self.assertEqual(rows, list(logs.schedule(3, 17)))
        expected = Counter(itertools.product(logs.LANGS, logs.WORKERS))
        self.assertEqual(len(rows), 36)
        for start in range(0, 36, 9):
            block = rows[start:start+9]
            self.assertEqual(Counter((r["language"], r["workers"]) for r in block), expected)
            self.assertEqual(Counter((r["language"], r["position"]) for r in block),
                             Counter(itertools.product(logs.LANGS, range(3))))
        for row in rows:
            n = row["workers"]
            factor = 999 if row["phase"] == "warmup" else row["block"] + 1
            row.update(wall_ns=100 * factor / n, records_s=n / factor,
                       mib_s=n / factor, rss_kib=5 * factor)
        for stats in logs.summarize(rows).values():
            for n in logs.WORKERS:
                self.assertEqual(stats[n]["speedup"], n)
                self.assertEqual(stats[n]["rss_kib"], 10)
                self.assertEqual(stats[n]["records_s"], n / 2)

    def test_timing_receipt(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            data = root / "data"
            manifest = logs.generate(data, "smoke")

            def fake_time(args, check, env):
                self.assertTrue(check)
                self.assertEqual(args[:4], [logs.TIME, "-f", "%M %U %S", "-o"])
                self.assertEqual(args[5:8], ["--", "adapter", str(data)])
                self.assertEqual(args[-1], env["GOMAXPROCS"])
                Path(args[4]).write_text("2048 0.75 0.25\n")
                Path(args[8]).write_bytes((data / "log.expected").read_bytes())

            with patch.object(logs.subprocess, "run", fake_time), patch.object(
                    logs.time, "perf_counter_ns", side_effect=[0, 500_000_000]):
                row = logs.invoke(["adapter"], 4, data, manifest, root, True)
            self.assertEqual(row["rss_kib"], 2048)
            self.assertEqual(row["records_s"], 512)
            self.assertEqual(row["user_s"] + row["system_s"], 1)

    def test_affinity(self):
        with patch.object(logs, "check_quota"), patch.object(
                logs, "pin", return_value=[2, 3, 6, 7]) as pin:
            with self.assertRaises(ValueError):
                logs.affinity("2,3,6,6")
            pin.assert_not_called()
            self.assertEqual(logs.affinity("2,3,6,7"), [2, 3, 6, 7])
            pin.assert_called_once_with("2,3,6,7")

    def test_quota(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            membership = root / "membership"
            membership.write_text("0::/parent/child\n")
            (root / "parent/child").mkdir(parents=True)
            (root / "parent/child/cpu.max").write_text("max 100000")
            (root / "parent/cpu.max").write_text("300000 100000")
            with self.assertRaisesRegex(ValueError, "quota"):
                logs.check_quota(root, membership)
            (root / "parent/cpu.max").write_text("400000 100000")
            logs.check_quota(root, membership)


if __name__ == "__main__":
    unittest.main()
