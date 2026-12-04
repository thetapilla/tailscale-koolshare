#!/usr/bin/env python3
"""Build BusyBox 1.25.1 ash/applets and execute isolated backend fixtures."""
import argparse
import fcntl
import os
from pathlib import Path
import subprocess

from build_core import RECIPE, download

ROOT = Path(__file__).resolve().parents[1]
FIXTURE = ROOT / "build/busybox-1.25.1"
# Holds the recipe container the fixture was built in.
READY = FIXTURE / "fixture-v5.ready"
BUSYBOX_SHA256 = "27667e0f2328fdbd79cfd622e4453e5c57e58f781c5da97c9be337d93aa2a02e"
PROFILE_CHECK = r'''
assert_fixture_profile() {
    fixture_root=$1
    for option in ASH_CMDCMD FEATURE_SH_STANDALONE OD TIMEOUT MKFIFO MKTEMP; do
        grep -qx "# CONFIG_${option} is not set" "$fixture_root/.config" || {
            printf 'Unsupported fixture capability is enabled: %s\n' "$option" >&2
            exit 1
        }
    done
    PATH=/nonexistent "$fixture_root/busybox" ash -c '
        test "$((2 + 3))" = 5 || exit 1
        for name in command od timeout mkfifo mktemp; do
            "$name" --help >/dev/null 2>&1
            [ "$?" = 127 ] || exit 1
        done
    '
    for name in od timeout mkfifo mktemp; do
        applet_status=0
        "$fixture_root/busybox" "$name" --help >/dev/null 2>&1 || applet_status=$?
        [ "$applet_status" = 127 ] || {
            printf 'Unsupported fixture applet is available: %s\n' "$name" >&2
            exit 1
        }
    done
    printf 'match\n' | "$fixture_root/busybox" grep -Eq '^(match|other)$'
    [ "$("$fixture_root/busybox" awk 'BEGIN {print int(3.5), sqrt(4)}')" = "3 2" ]
}
'''


def fixture_ready():
    """The fixture is complete and was built in the current recipe container."""
    try:
        return READY.read_text().strip() == RECIPE["container"] and os.readlink(FIXTURE / "sh") == "busybox"
    except OSError:
        return False


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--suite", choices=("all", "backend", "core", "install"), default="all")
    parser.add_argument("--shard", help="K/N: run only this slice of the selected tests (see tools/run_tests.py)")
    parser.add_argument("-j", "--jobs", type=int, help="test worker processes (default: every CPU the container sees)")
    parser.add_argument("--build-only", action="store_true", help="build the BusyBox fixture and stop")
    args = parser.parse_args()
    (ROOT / "build").mkdir(parents=True, exist_ok=True)
    build_script = PROFILE_CHECK + r'''
set -eu
# Start from a clean tree, so objects from an earlier or interrupted build
# are never linked in.
rm -rf /out/busybox-1.25.1
apt-get update -qq
apt-get install -y --no-install-recommends gcc make libc6-dev bzip2
mkdir -p /out/busybox-1.25.1
tar -xjf /cache/downloads/busybox-1.25.1.tar.bz2 -C /out/busybox-1.25.1 --strip-components=1
cd /out/busybox-1.25.1
# glibc 2.31 removed stime. Adapt only the fixture's date-setting syscall;
# its parser, formatting and all plugin-facing commands remain unchanged.
python3 - <<'PY'
from pathlib import Path
date_source = Path("coreutils/date.c")
source = date_source.read_text()
old = "stime(&ts.tv_sec)"
new = "clock_settime(CLOCK_REALTIME, &(struct timespec){ .tv_sec = ts.tv_sec, .tv_nsec = 0 })"
if source.count(old) != 1:
    raise SystemExit("BusyBox date compatibility patch no longer matches the pinned source")
date_source.write_text(source.replace(old, new))
PY
make allnoconfig
for option in ASH ASH_JOB_CONTROL ASH_ALIAS ASH_GETOPTS ASH_BUILTIN_ECHO ASH_BUILTIN_PRINTF ASH_BUILTIN_TEST SH_MATH_SUPPORT SH_MATH_SUPPORT_64 FEATURE_SH_IS_ASH AWK FEATURE_AWK_LIBM CAT CHMOD CP DATE DF DIRNAME FIND FEATURE_FIND_TYPE GREP FEATURE_GREP_EGREP_ALIAS FEATURE_GREP_FGREP_ALIAS LN LS FEATURE_LS_TIMESTAMPS FEATURE_LS_SORTFILES MKDIR MV READLINK RM RMDIR SED SHA256SUM FEATURE_MD5_SHA1_SUM_CHECK SLEEP SYNC TAIL FEATURE_FANCY_TAIL TR UNAME WC WHICH; do
    sed -i "s/# CONFIG_${option} is not set/CONFIG_${option}=y/" .config
done
sed -i 's/CONFIG_FEATURE_SH_IS_NONE=y/# CONFIG_FEATURE_SH_IS_NONE is not set/' .config
yes '' | make oldconfig
make -j"$(nproc)" busybox
assert_fixture_profile /out/busybox-1.25.1
ln -s busybox sh
printf '%s\n' "$FIXTURE_IMAGE" > fixture-v5.ready
'''
    test_script = PROFILE_CHECK + r'''
set -eu
assert_fixture_profile /out/busybox-1.25.1
printf 'Testing BusyBox 1.25.1 ash and utilities with isolated fixture PATHs\n'
find /repo/plugin -type f \( -path '*/scripts/*' -o -name '*.sh' \) -exec sh -c 'for file do /out/busybox-1.25.1/sh -n "$file" || exit 1; done' sh {} +
cd /repo
export TSKS_TEST_SHELL=/out/busybox-1.25.1/sh TSKS_TEST_BUSYBOX=/out/busybox-1.25.1/busybox
exec "$@"
'''
    (ROOT / ".cache").mkdir(exist_ok=True)
    mounts = [
                    "--mount", f"type=bind,src={ROOT / 'VERSION'},dst=/repo/VERSION,readonly",
                    "--mount", f"type=bind,src={ROOT / 'plugin'},dst=/repo/plugin,readonly",
                    "--mount", f"type=bind,src={ROOT / 'tests'},dst=/repo/tests,readonly",
                    "--mount", f"type=bind,src={ROOT / 'tools/run_tests.py'},dst=/repo/tools/run_tests.py,readonly",
                    "--mount", f"type=bind,src={ROOT / '.cache'},dst=/cache,readonly",
                    "--mount", f"type=bind,src={ROOT / 'build'},dst=/out"]
    # Runs started at the same time (such as several shards) build the fixture
    # once and then test side by side. A run holds the shared use lock while it
    # tests, so a rebuild waits until nobody is testing with the fixture.
    building = (ROOT / "build/.busybox-fixture-build.lock").open("a")
    using = (ROOT / "build/.busybox-fixture.lock").open("a")
    fcntl.flock(building, fcntl.LOCK_EX)
    if not fixture_ready():
        fcntl.flock(using, fcntl.LOCK_EX)
        # Only a fresh build needs the source; a restored fixture never downloads.
        archive = ROOT / ".cache/downloads/busybox-1.25.1.tar.bz2"
        download("https://busybox.net/downloads/busybox-1.25.1.tar.bz2", archive, BUSYBOX_SHA256)
        subprocess.run(["docker", "run", "--rm", "--security-opt=no-new-privileges", *mounts,
                        "-e", "FIXTURE_IMAGE=" + RECIPE["container"],
                        RECIPE["container"], "sh", "-c", build_script], check=True)
        if not fixture_ready():
            raise SystemExit("BusyBox fixture build did not complete")
    fcntl.flock(using, fcntl.LOCK_SH)
    fcntl.flock(building, fcntl.LOCK_UN)
    if args.build_only:
        return
    suites = ("backend", "core", "install") if args.suite == "all" else (args.suite,)
    # The suites run in parallel worker processes across every CPU the
    # container sees; see tools/run_tests.py.
    runner = ["python3", "/repo/tools/run_tests.py", "-s", "/repo/tests", "--durations", "/out/test-durations-busybox.json"]
    for suite in suites:
        runner += ["-p", "test_" + suite + ".py"]
    if args.shard:
        runner += ["--shard", args.shard, "--profile", "busybox"]
    if args.jobs:
        runner += ["-j", str(args.jobs)]
    subprocess.run(["docker", "run", "--rm", "--network=none", "--cap-drop=ALL", "--security-opt=no-new-privileges", *mounts,
                    RECIPE["container"], "sh", "-c", test_script, "sh", *runner], check=True)


if __name__ == "__main__":
    main()
