"""Shards of the test runner and the CI durations table that balances them."""
import importlib.util
import json
from pathlib import Path
import random
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]


def load(name):
    spec = importlib.util.spec_from_file_location(name, ROOT / "tools" / (name + ".py"))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


run_tests = load("run_tests")
update_test_durations = load("update_test_durations")


class ShardTests(unittest.TestCase):
    TESTS = [f"test_{module}.Cases.test_{index:03d}" for module in ("a", "b", "c") for index in range(60)]

    def table(self):
        # Most tests have a duration; some share one, and some have none.
        return {test_id: float(index % 13) + 0.5 for index, test_id in enumerate(self.TESTS) if index % 7}

    def test_every_test_runs_in_exactly_one_shard_whatever_the_order(self):
        table = self.table()
        for count in range(1, 13):
            with self.subTest(count=count):
                shards, _ = run_tests.assign_shards(self.TESTS, table, count)
                self.assertEqual(len(shards), count)
                flat = [test_id for shard in shards for test_id in shard]
                self.assertEqual(sorted(flat), sorted(self.TESTS))
                self.assertEqual(len(flat), len(set(flat)))
                # Shards of one run list the tests and read the table in their own order.
                tests, items = self.TESTS[:], list(table.items())
                random.Random(count).shuffle(tests)
                random.Random(-count).shuffle(items)
                self.assertEqual(run_tests.assign_shards(tests, dict(items), count)[0], shards)

    def test_longest_first_into_the_shard_with_the_least_time(self):
        table = {"m.C.a": 10.0, "m.C.b": 6.0, "m.C.c": 5.0, "m.C.d": 4.0, "m.C.e": 1.0, "m.C.f": 1.0}
        shards, _ = run_tests.assign_shards(list(table), table, 2)
        # a fills one shard; b and c the other (11); d joins a (14); e and f the shorter one.
        self.assertEqual(shards, [["m.C.a", "m.C.d"], ["m.C.b", "m.C.c", "m.C.e", "m.C.f"]])
        # Equal times go by id, and equal loads to the first shard.
        shards, _ = run_tests.assign_shards(["m.C.y", "m.C.x", "m.C.z"], {}, 2)
        self.assertEqual(shards, [["m.C.x", "m.C.z"], ["m.C.y"]])

    def test_a_test_without_a_duration_counts_as_its_module_median(self):
        table = {"m.C.a": 1.0, "m.C.b": 3.0, "m.C.c": 8.0, "n.C.a": 100.0}
        cost = run_tests.estimates(["m.C.new", "n.C.new", "o.C.new", "m.C.a"], table)
        self.assertEqual(cost, {"m.C.new": 3.0, "n.C.new": 100.0, "o.C.new": 5.5, "m.C.a": 1.0})
        self.assertEqual(run_tests.estimates(["x.C.a"], {}), {"x.C.a": 1.0})

    def test_unbalanced_shards_are_reported(self):
        # Even shares stay quiet; a test longer than its share sets the bound.
        cost = {f"m.C.t{index}": 10.0 for index in range(8)}
        self.assertIsNone(run_tests.balance_warning(run_tests.assign_shards(list(cost), cost, 2)[0], cost))
        cost["m.C.long"] = 60.0
        self.assertIsNone(run_tests.balance_warning(run_tests.assign_shards(list(cost), cost, 2)[0], cost))
        # A shard that must take more than 1.15 times its share is reported.
        cost = {"m.C.a": 10.0, "m.C.b": 10.0, "m.C.c": 10.0}
        shards = [["m.C.a", "m.C.b", "m.C.c"], []]
        message = run_tests.balance_warning(shards, cost, workers=1)
        self.assertIn("estimated at 30s", message)
        self.assertEqual(run_tests.makespan([5, 4, 3, 3], 2), 8)

    def test_the_shards_of_the_runner_cover_the_suites_once(self):
        def listed(*args):
            result = subprocess.run([sys.executable, str(ROOT / "tools/run_tests.py"), "--list", *args],
                                    capture_output=True, text=True, timeout=120, check=True)
            return result.stdout.splitlines()
        for profile, patterns in (("unit", []), ("busybox", ["-p", "test_backend.py", "-p", "test_core.py", "-p", "test_install.py"])):
            everything = listed(*patterns)
            self.assertTrue(everything)
            for count in (1, 6):
                with self.subTest(profile=profile, count=count):
                    shards = [listed(*patterns, "--profile", profile, "--shard", f"{index}/{count}") for index in range(1, count + 1)]
                    flat = [test_id for shard in shards for test_id in shard]
                    self.assertEqual(sorted(flat), sorted(everything))
                    self.assertEqual(len(flat), len(set(flat)))

    def test_an_unbalanced_split_warns_when_run_but_not_in_a_listing(self):
        # Nine tests of 10 s in two shards of four CPUs: one shard needs 20 s,
        # above 1.15 x max(10 s, 90 s / 8).
        with tempfile.TemporaryDirectory() as directory:
            tests = Path(directory) / "tests"
            tests.mkdir()
            (tests / "test_even.py").write_text("import unittest\nclass T(unittest.TestCase):\n" +
                                                "".join(f"    def test_{i}(self): pass\n" for i in range(9)))
            (tests / "durations.json").write_text(json.dumps({"unit": {f"test_even.T.test_{i}": 10.0 for i in range(9)}}))
            for env, prefix in (({}, "Warning: "), ({"GITHUB_ACTIONS": "true"}, "::warning title=Test shards::")):
                command = [sys.executable, str(ROOT / "tools/run_tests.py"), "-s", str(tests), "--durations", "", "--shard", "1/2"]
                # The runner's own GITHUB_ACTIONS must not decide the plain case.
                environment = {key: value for key, value in __import__("os").environ.items() if key != "GITHUB_ACTIONS"}
                environment.update(env)
                listing = subprocess.run(command + ["--list"], capture_output=True, text=True, timeout=60, check=True, env=environment)
                self.assertEqual(sorted(listing.stdout.split()), [f"test_even.T.test_{i}" for i in (0, 2, 4, 6, 8)])
                ran = subprocess.run(command, capture_output=True, text=True, timeout=60, check=True, env=environment)
                self.assertIn(prefix + "the slowest of 2 shards is estimated at 20s", ran.stdout)
                # Only the first shard reports it.
                second = subprocess.run(command[:-1] + ["2/2"], capture_output=True, text=True, timeout=60, check=True, env=environment)
                self.assertNotIn("slowest", second.stdout)

    def test_the_committed_table_is_well_formed(self):
        data = json.loads((ROOT / "tests/durations.json").read_text())
        self.assertEqual(sorted(data), ["busybox", "unit"])
        for profile, durations in data.items():
            self.assertTrue(durations, profile)
            for test_id, seconds in durations.items():
                self.assertRegex(test_id, r"^test_\w+\.\w+\.test_\w+$")
                self.assertIsInstance(seconds, (int, float))
                self.assertGreaterEqual(seconds, 0)
        # Only the shell-driven suites run under BusyBox.
        self.assertTrue(all(test_id.split(".", 1)[0] in ("test_backend", "test_core", "test_install") for test_id in data["busybox"]))


class DurationLogTests(unittest.TestCase):
    LOG = "\n".join([
        "Unit tests 2/6\tUnit tests\t2026-12-02T16:51:40.58Z test_a (test_backend.BackendTests.test_a) ... ok (3.94s)",
        "Unit tests 2/6\tUnit tests\t2026-12-02T16:51:41.00Z test_b (test_core.CoreTests.test_b) ... skipped 'root' (0.0s)",
        "Unit tests 2/6\tUnit tests\t2026-12-02T16:51:42.00Z test_c (test_core.CoreTests.test_c) ... FAIL (9.0s)",
        "plugin / BusyBox firmware compatibility 1/6\tUNKNOWN STEP\t2026-12-02T16:52:00.00Z test_a (test_backend.BackendTests.test_a) ... ok (12s)",
        "Helper, UI and shell syntax\tUI tests\t2026-12-02T16:52:00.00Z test_x (test_backend.BackendTests.test_x) ... ok (1.0s)",
        "BusyBox firmware compatibility 1/6\tUNKNOWN STEP\t2026-12-02T16:51:24.08Z (Reading database ... 5%",
    ])

    def test_a_run_log_gives_each_profile_its_durations(self):
        table, failed = update_test_durations.parse(self.LOG.splitlines())
        self.assertEqual(table, {"unit": {"test_backend.BackendTests.test_a": 3.9, "test_core.CoreTests.test_b": 0.0},
                                 "busybox": {"test_backend.BackendTests.test_a": 12.0}})
        self.assertEqual(failed, {"test_core.CoreTests.test_c"})

    def test_the_table_is_written_sorted_and_summarized(self):
        with tempfile.TemporaryDirectory() as directory:
            log, table = Path(directory) / "run.log", Path(directory) / "durations.json"
            log.write_text(self.LOG + "\n")
            table.write_text(json.dumps({"unit": {"test_backend.BackendTests.test_a": 5.0, "test_old.C.test_gone": 1.0}}))
            result = subprocess.run([sys.executable, str(ROOT / "tools/update_test_durations.py"), "--log", str(log), "--table", str(table)],
                                    capture_output=True, text=True, timeout=60, check=True)
            self.assertIn("unit: 2 tests, 4s in all (was 2, 6s); 1 added, 1 removed, 1 changed", result.stdout)
            self.assertIn("1 failed tests were left out", result.stderr)
            written = table.read_text()
            self.assertEqual(json.loads(written)["busybox"], {"test_backend.BackendTests.test_a": 12.0})
            self.assertEqual(written, json.dumps(json.loads(written), sort_keys=True, indent=1) + "\n")
            # A log without one of the profiles changes nothing.
            log.write_text(self.LOG.split("\nplugin / ")[0] + "\n")
            failed = subprocess.run([sys.executable, str(ROOT / "tools/update_test_durations.py"), "--log", str(log), "--table", str(table)],
                                    capture_output=True, text=True, timeout=60)
            self.assertNotEqual(failed.returncode, 0)
            self.assertIn("busybox", failed.stderr)
            self.assertEqual(table.read_text(), written)


if __name__ == "__main__":
    unittest.main()
