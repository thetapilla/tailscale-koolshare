#!/usr/bin/env python3
"""Refresh tests/durations.json from the test logs of a CI run.

tools/run_tests.py --shard balances CI's shards with this table. The log's
per-test lines give each test's time on CI's runners: the "Unit tests" jobs
fill the unit section, the "BusyBox firmware compatibility" jobs the busybox
section. Failed tests and tests the run left out are dropped. Review the
change with git diff and commit it.

    python3 tools/update_test_durations.py RUN_ID
    python3 tools/update_test_durations.py --log saved-run.log
"""
import argparse
import json
from pathlib import Path
import re
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[1]
TABLE = ROOT / "tests/durations.json"
JOBS = {"Unit tests": "unit", "BusyBox firmware compatibility": "busybox"}
# "JOB<TAB>STEP<TAB>TIMESTAMP name (id) ... outcome (12.3s)", as gh run view --log prints it.
LINE = re.compile(r"^(?P<job>[^\t]+)\t[^\t]*\t\S+ \w+ \((?P<id>[\w.]+)\) \.\.\. (?P<outcome>.+?) \((?P<seconds>\d+(?:\.\d+)?)s\)\s*$")


def job_profile(job):
    """The table section of a job name, such as "plugin / Unit tests 3/6"."""
    name = re.sub(r" \d+/\d+$", "", job.rsplit(" / ", 1)[-1].strip())
    return JOBS.get(name)


def parse(lines):
    """The durations in a run's log by profile, and the ids of failed tests."""
    table, failed = {profile: {} for profile in JOBS.values()}, set()
    for line in lines:
        match = LINE.match(line.rstrip("\n"))
        if not match or not (profile := job_profile(match["job"])):
            continue
        if match["outcome"] == "ok" or match["outcome"].startswith("skipped"):
            table[profile][match["id"]] = round(float(match["seconds"]), 1)
        else:
            failed.add(match["id"])
    return table, failed


def summary(old, new):
    lines = []
    for profile in JOBS.values():
        before, after = old.get(profile, {}), new[profile]
        changed = sum(1 for test_id in after if test_id in before and before[test_id] != after[test_id])
        lines.append(f"{profile}: {len(after)} tests, {sum(after.values()):.0f}s in all (was {len(before)}, "
                     f"{sum(before.values()):.0f}s); {len(after.keys() - before.keys())} added, "
                     f"{len(before.keys() - after.keys())} removed, {changed} changed")
    return lines


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    source = parser.add_mutually_exclusive_group(required=True)
    source.add_argument("run", nargs="?", help="GitHub Actions run id of the plugin checks")
    source.add_argument("--log", type=Path, help="a log saved with gh run view RUN_ID --log")
    parser.add_argument("--table", type=Path, default=TABLE, help="table to write (default tests/durations.json)")
    args = parser.parse_args()
    if args.log:
        text = args.log.read_text(encoding="utf-8", errors="replace")
    else:
        text = subprocess.run(["gh", "run", "view", args.run, "--log"], check=True, capture_output=True,
                              text=True, encoding="utf-8", errors="replace").stdout
    table, failed = parse(text.splitlines())
    if not all(table.values()):
        missing = [profile for profile, durations in table.items() if not durations]
        raise SystemExit("The log has no test durations for: " + ", ".join(missing))
    try:
        old = json.loads(args.table.read_text())
    except (OSError, ValueError):
        old = {}
    args.table.write_text(json.dumps(table, sort_keys=True, indent=1) + "\n")
    for line in summary(old, table):
        print(line)
    if failed:
        print(f"{len(failed)} failed tests were left out; their shards count them as their module's median.",
              file=sys.stderr)


if __name__ == "__main__":
    main()
