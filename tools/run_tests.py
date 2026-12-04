#!/usr/bin/env python3
"""Run the unittest suites in parallel worker processes, one test per task.

The shell-driven suites spend nearly all of their time starting short-lived
processes, so the tests run in separate worker processes rather than threads:
each test keeps its own module state, mocks and environment. Tests start
longest first, using the durations recorded by earlier runs when available.

--shard K/N splits the tests by the CI durations committed in
tests/durations.json, so every shard of one CI run gets the same split: each
test, longest first, joins the shard with the least time so far. A test the
table lacks counts as the median of its module. Refresh the table from a CI
run with tools/update_test_durations.py.
"""
import argparse
import concurrent.futures
import concurrent.futures.process
import fcntl
import json
import multiprocessing
import os
from pathlib import Path
import statistics
import sys
import tempfile
import time
import unittest

ROOT = Path(__file__).resolve().parents[1]
TESTS = ROOT / "tests"
# CI durations by profile: "unit" for the host's suites, "busybox" for the
# backend suites under the firmware's shell.
TABLE = TESTS / "durations.json"
# The CPUs of GitHub's standard Linux runners, x64 and arm64: a shard runs
# this many tests at once.
RUNNER_CPUS = 4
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


def load_table(path, profile):
    """The CI durations PATH records for PROFILE, by test id."""
    try:
        data = json.loads(path.read_text())
    except (OSError, ValueError):
        return {}
    section = data.get(profile) if isinstance(data, dict) else None
    if not isinstance(section, dict):
        return {}
    return {k: float(v) for k, v in section.items()
            if isinstance(k, str) and isinstance(v, (int, float)) and not isinstance(v, bool) and v >= 0}


def estimates(tests, table):
    """Each test's duration in TABLE. A test without one counts as the median
    of its module's, else of all, else one second."""
    modules = {}
    for test_id, seconds in table.items():
        modules.setdefault(test_id.split(".", 1)[0], []).append(seconds)
    overall = statistics.median(table.values()) if table else 1.0
    medians = {module: statistics.median(values) for module, values in modules.items()}
    return {test_id: table[test_id] if test_id in table else medians.get(test_id.split(".", 1)[0], overall)
            for test_id in tests}


def assign_shards(tests, table, count):
    """Split TESTS into COUNT shards, longest processing time first: each test,
    longest first and equal ones by id, joins the shard with the least time so
    far, the first of equal ones. The split depends only on the tests and the
    table, never on their order or on this machine."""
    cost = estimates(tests, table)
    shards, loads = [[] for _ in range(count)], [0.0] * count
    for test_id in sorted(set(tests), key=lambda test_id: (-cost[test_id], test_id)):
        index = min(range(count), key=lambda shard: (loads[shard], shard))
        shards[index].append(test_id)
        loads[index] += cost[test_id]
    return shards, cost


def makespan(durations, workers):
    """The time WORKERS processes take for DURATIONS, longest first."""
    finish = [0.0] * workers
    for seconds in sorted(durations, reverse=True):
        index = min(range(workers), key=lambda worker: (finish[worker], worker))
        finish[index] += seconds
    return max(finish)


def balance_warning(shards, cost, workers=RUNNER_CPUS):
    """A message when the slowest shard is estimated above 1.15 times the
    longer of the longest test and an even share of the total; else None."""
    total = sum(cost.values())
    longest = max(cost.values(), default=0.0)
    bound = 1.15 * max(longest, total / (len(shards) * workers))
    slowest = max(makespan([cost[test_id] for test_id in shard], workers) for shard in shards)
    if slowest <= bound:
        return None
    return (f"the slowest of {len(shards)} shards is estimated at {slowest:.0f}s, above 1.15 x max(longest test "
            f"{longest:.0f}s, total {total:.0f}s / ({len(shards)} shards x {workers} CPUs)) = {bound:.0f}s. "
            "Refresh tests/durations.json from a recent run with tools/update_test_durations.py, or change the shard count.")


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
    parser.add_argument("--shard", help="K/N: run only the K-th of N shards, balanced by tests/durations.json")
    parser.add_argument("--profile", choices=("unit", "busybox"), default="unit",
                        help="section of tests/durations.json that balances --shard (default unit)")
    parser.add_argument("--list", action="store_true", help="print the ids of the selected tests and stop")
    parser.add_argument("--durations", default=str(ROOT / ".cache/test-durations.json"),
                        help="file of recorded test durations used to start long tests first; empty to disable")
    parser.add_argument("-q", "--quiet", action="store_true", help="print only failures and the summary")
    args = parser.parse_args()
    if args.jobs < 1:
        parser.error("--jobs must be at least 1")
    start = args.start.resolve()
    tests, local = discover(start, args.pattern or ["test_*.py"], args.targets)
    # The table beside the tests: tests/durations.json by default.
    table = load_table(start / TABLE.name, args.profile)
    if args.shard:
        try:
            index, count = (int(part) for part in args.shard.split("/"))
        except ValueError:
            parser.error("--shard must look like K/N")
        if not 1 <= index <= count:
            parser.error("--shard K/N needs 1 <= K <= N")
        shards, cost = assign_shards(tests, table, count)
        # Every shard computes the same split; the first one reports it. A
        # listing prints test ids only.
        if index == 1 and not args.list and (warning := balance_warning(shards, cost)):
            prefix = "::warning title=Test shards::" if os.environ.get("GITHUB_ACTIONS") == "true" else "Warning: "
            print(prefix + warning, flush=True)
        tests = sorted(shards[index - 1])
    if args.list:
        print("\n".join(tests))
        return 0
    if not tests and not local:
        print("No tests found", file=sys.stderr)
        return 1
    durations_path = Path(args.durations) if args.durations else None
    # This machine's own durations order the tests best; CI has only the table.
    durations = {**table, **(load_durations(durations_path) if durations_path else {})}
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
