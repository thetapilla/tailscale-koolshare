#!/usr/bin/env python3
"""Run the unittest suites in parallel worker processes, one test per task.

The shell-driven suites spend nearly all of their time starting short-lived
processes, so the tests run in separate worker processes rather than threads:
each test keeps its own module state, mocks and environment. Tests start
longest first, using the durations recorded by earlier runs when available.
"""
import argparse
import concurrent.futures
import concurrent.futures.process
import fcntl
import json
import multiprocessing
import os
from pathlib import Path
import sys
import tempfile
import time
import unittest

ROOT = Path(__file__).resolve().parents[1]
TESTS = ROOT / "tests"
# Without recorded durations, start the shell-driven suites first.
HEAVY = {"test_backend": 0, "test_install": 1, "test_core": 2}


def discover(start, patterns, targets):
    """Return the ids of the tests to run in workers, and the placeholders to run here.

    unittest stands in for a module that fails to import, or that skips itself,
    with a test it builds at load time; a worker cannot load those by name.
    """
    loader = unittest.TestLoader()
    found, local = [], []

    def walk(suite):
        for item in suite:
            if isinstance(item, unittest.TestSuite):
                walk(item)
            elif type(item).__module__ == unittest.loader.__name__:
                local.append(item)
            else:
                found.append(item.id())

    if str(start) not in sys.path:
        sys.path.insert(0, str(start))
    if targets:
        walk(loader.loadTestsFromNames(targets))
    else:
        for pattern in patterns:
            walk(loader.discover(str(start), pattern=pattern, top_level_dir=str(start)))
    return sorted(set(found)), local


class Collector(unittest.TestResult):
    def outcome(self):
        if self.errors:
            return "ERROR"
        if self.failures:
            return "FAIL"
        if self.unexpectedSuccesses:
            return "unexpected success"
        if self.skipped:
            return f"skipped {self.skipped[0][1]!r}"
        if self.expectedFailures:
            return "expected failure"
        return "ok"


def init_worker(start):
    sys.path.insert(0, start)


def summarize(test_id, result, elapsed):
    return {"id": test_id, "elapsed": elapsed, "outcome": result.outcome(),
            "errors": [(str(test), text) for test, text in result.errors],
            "failures": [(str(test), text) for test, text in result.failures],
            "unexpected": [str(test) for test in result.unexpectedSuccesses],
            "skipped": len(result.skipped), "expected": len(result.expectedFailures)}


def run_one(test_id):
    result = Collector()
    result.buffer = True
    began = time.monotonic()
    unittest.TestLoader().loadTestsFromName(test_id).run(result)
    return summarize(test_id, result, time.monotonic() - began)


def error_result(test_id, message):
    return {"id": test_id, "elapsed": 0.0, "outcome": "ERROR", "errors": [(describe(test_id), message + "\n")],
            "failures": [], "unexpected": [], "skipped": 0, "expected": 0}


def run_alone_child(test_id, start, connection):
    init_worker(start)
    connection.send(run_one(test_id))
    connection.close()


def run_alone(test_id, start, context):
    """Run one test in a process of its own, so that a test which ends its process is named."""
    receiver, sender = context.Pipe(duplex=False)
    process = context.Process(target=run_alone_child, args=(test_id, start, sender))
    process.start()
    sender.close()
    try:
        result = receiver.recv()
    except EOFError:
        result = None
    process.join()
    if result is None:
        return error_result(test_id, f"the test process exited with code {process.exitcode} before the test finished")
    return result


def describe(test_id):
    module, cls, name = test_id.rsplit(".", 2)
    return f"{name} ({test_id})"


def order(tests, durations):
    def key(test_id):
        module = test_id.split(".", 1)[0]
        known = durations.get(test_id)
        return (known is None, -(known or 0), HEAVY.get(module, len(HEAVY)), test_id)
    return sorted(tests, key=key)


def load_durations(path):
    try:
        data = json.loads(path.read_text())
    except (OSError, ValueError):
        return {}
    return {k: v for k, v in data.items() if isinstance(k, str) and isinstance(v, (int, float))} if isinstance(data, dict) else {}


def save_durations(path, results):
    path.parent.mkdir(parents=True, exist_ok=True)
    # Runs of other shards may share the file: merge into what is there now.
    with open(path.with_name(path.name + ".lock"), "a") as mutex:
        fcntl.flock(mutex, fcntl.LOCK_EX)
        durations = load_durations(path)
        durations.update((r["id"], round(r["elapsed"], 3)) for r in results)
        descriptor, temporary = tempfile.mkstemp(dir=path.parent, prefix=path.name + ".", suffix=".new")
        try:
            with os.fdopen(descriptor, "w") as output:
                output.write(json.dumps(durations, sort_keys=True, indent=1) + "\n")
            os.replace(temporary, path)
        except BaseException:
            Path(temporary).unlink(missing_ok=True)
            raise


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("targets", nargs="*", help="test modules, classes or methods; default: discover every suite")
    parser.add_argument("-p", "--pattern", action="append", help="discovery pattern, repeatable (default test_*.py)")
    parser.add_argument("-s", "--start", type=Path, default=TESTS, help="test directory (default tests/)")
    parser.add_argument("-j", "--jobs", type=int, default=os.cpu_count() or 1, help="worker processes (default: every CPU)")
    parser.add_argument("--shard", help="K/N: run only the K-th of N interleaved slices of the sorted test list")
    parser.add_argument("--durations", default=str(ROOT / ".cache/test-durations.json"),
                        help="file of recorded test durations used to start long tests first; empty to disable")
    parser.add_argument("-q", "--quiet", action="store_true", help="print only failures and the summary")
    args = parser.parse_args()
    if args.jobs < 1:
        parser.error("--jobs must be at least 1")
    start = args.start.resolve()
    tests, local = discover(start, args.pattern or ["test_*.py"], args.targets)
    if args.shard:
        try:
            index, count = (int(part) for part in args.shard.split("/"))
        except ValueError:
            parser.error("--shard must look like K/N")
        if not 1 <= index <= count:
            parser.error("--shard K/N needs 1 <= K <= N")
        tests = tests[index - 1::count]
    if not tests and not local:
        print("No tests found", file=sys.stderr)
        return 1
    durations_path = Path(args.durations) if args.durations else None
    durations = load_durations(durations_path) if durations_path else {}
    began = time.monotonic()
    results, details = [], []

    def report(result):
        results.append(result)
        if not args.quiet or result["outcome"] in ("ERROR", "FAIL", "unexpected success"):
            print(f"{describe(result['id'])} ... {result['outcome']} ({result['elapsed']:.1f}s)", flush=True)

    for item in local:
        collector = Collector()
        item.run(collector)
        report(summarize(item.id(), collector, 0.0))
    jobs = min(args.jobs, len(tests)) or 1
    context = multiprocessing.get_context("spawn")
    unfinished = []
    with concurrent.futures.ProcessPoolExecutor(jobs, mp_context=context, initializer=init_worker,
                                                initargs=(str(start),)) as pool:
        futures = {pool.submit(run_one, test_id): test_id for test_id in order(tests, durations)}
        try:
            for future in concurrent.futures.as_completed(futures):
                try:
                    report(future.result())
                except concurrent.futures.process.BrokenProcessPool:
                    # A worker process ended; every test still queued fails with it.
                    unfinished.append(futures[future])
                except Exception as error:
                    report(error_result(futures[future], f"worker failed: {error!r}"))
        except KeyboardInterrupt:
            pool.shutdown(wait=False, cancel_futures=True)
            raise
    if unfinished:
        print(f"A worker process exited during the run; running the {len(unfinished)} unfinished tests again, "
              "each in a process of its own", flush=True)
        with concurrent.futures.ThreadPoolExecutor(jobs) as threads:
            alone = [threads.submit(run_alone, test_id, str(start), context) for test_id in order(unfinished, durations)]
            for future in concurrent.futures.as_completed(alone):
                report(future.result())
    elapsed = time.monotonic() - began
    for result in sorted(results, key=lambda r: r["id"]):
        details += [("ERROR", name, text) for name, text in result["errors"]]
        details += [("FAIL", name, text) for name, text in result["failures"]]
    for kind, name, text in details:
        print("=" * 70)
        print(f"{kind}: {name}")
        print("-" * 70)
        print(text)
    if durations_path:
        try:
            save_durations(durations_path, [r for r in results if r["outcome"] != "ERROR" and r["elapsed"]])
        except OSError as error:
            print(f"Test durations not recorded: {error}", file=sys.stderr)
    slowest = sorted(results, key=lambda r: -r["elapsed"])[:10]
    print("-" * 70)
    print("Slowest tests: " + ", ".join(f"{r['id'].rsplit('.', 1)[1]} {r['elapsed']:.1f}s" for r in slowest))
    failures = sum(len(r["failures"]) for r in results)
    errors = sum(len(r["errors"]) for r in results)
    unexpected = sum(len(r["unexpected"]) for r in results)
    skipped = sum(r["skipped"] for r in results)
    expected = sum(r["expected"] for r in results)
    print(f"Ran {len(results)} tests in {elapsed:.3f}s with {jobs} workers")
    counts = [f"{name}={value}" for name, value in (("failures", failures), ("errors", errors), ("skipped", skipped),
                                                     ("expected failures", expected), ("unexpected successes", unexpected)) if value]
    if failures or errors or unexpected:
        print("\nFAILED (" + ", ".join(counts) + ")")
        return 1
    print("\nOK" + (" (" + ", ".join(counts) + ")" if counts else ""))
    return 0


if __name__ == "__main__":
    sys.exit(main())
