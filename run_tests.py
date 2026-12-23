#!/usr/bin/env python3
"""Run every test in test_speedtest.py, one test class per process, several at a time.

Usage: python3 run_tests.py [-j N]      Same tests as "python3 -m unittest test_speedtest", only faster."""

import argparse
import concurrent.futures
import os
import re
import subprocess
import sys
import time
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))


def run_class(name):
    t = time.monotonic()
    p = subprocess.run([sys.executable, "-m", "unittest", f"test_speedtest.{name}"], cwd=HERE, stdin=subprocess.DEVNULL,
                       stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
    out = p.stdout.decode("utf-8", errors="replace")
    m = re.search(r"^Ran (\d+) tests?", out, re.MULTILINE)
    return name, p.returncode, int(m.group(1)) if m else 0, time.monotonic() - t, out


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("-j", type=int, default=max(2, (os.cpu_count() or 4) // 2), help="processes at a time")
    jobs = max(1, ap.parse_args().j)
    sys.path.insert(0, HERE)
    import test_speedtest
    counts = {n: c.countTestCases() for n, c in (
        (n, unittest.defaultTestLoader.loadTestsFromTestCase(o)) for n, o in vars(test_speedtest).items()
        if isinstance(o, type) and issubclass(o, unittest.TestCase)) if c.countTestCases()}
    start, ran, bad, times = time.monotonic(), 0, [], []
    with concurrent.futures.ThreadPoolExecutor(jobs) as ex:
        for fut in concurrent.futures.as_completed([ex.submit(run_class, n) for n in counts]):
            name, code, n, secs, out = fut.result()
            ran += n
            times.append((secs, name))
            if code or n != counts[name]:
                bad.append(name)
                print(f"\n===== FAILED: {name} =====\n{out}")
    print("Slowest: " + ", ".join(f"{n} {s:.1f}s" for s, n in sorted(times, reverse=True)[:5]))
    print(f"Ran {ran}/{sum(counts.values())} tests in {time.monotonic() - start:.1f}s: " + (f"FAILED {bad}" if bad else "OK"))
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
