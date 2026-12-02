"""Run independent commands at the same time, prefixing each line of output."""
import concurrent.futures
import subprocess
import sys
import threading
import time

_output = threading.Lock()


def say(label, text):
    with _output:
        sys.stdout.write("".join(f"[{label}] {line}\n" for line in text.splitlines()))
        sys.stdout.flush()


def run_prefixed(label, argv, timeout=None, **kwargs):
    """Like subprocess.run(check=True, timeout=...), with stdout and stderr labelled line by line.

    The deadline applies to the process itself, as in subprocess.run: a command
    that closes its output early and keeps running is still killed on time.
    """
    deadline = None if timeout is None else time.monotonic() + timeout
    process = subprocess.Popen(argv, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
                               errors="replace", **kwargs)

    def pump():
        with process.stdout:
            for line in process.stdout:
                say(label, line.rstrip("\n"))

    reader = threading.Thread(target=pump, daemon=True)
    reader.start()
    try:
        code = process.wait(timeout)
    except BaseException:
        # Timed out or interrupted: stop the command, as subprocess.run does.
        process.kill()
        process.wait()
        reader.join(5)
        raise
    # Print what the command wrote before it exited. Output still held open
    # by something it started must not hold up the result past the deadline.
    reader.join(None if deadline is None else max(0, deadline - time.monotonic()))
    if code:
        raise subprocess.CalledProcessError(code, argv)


def run_all(jobs, workers=None):
    """Run (label, callable) pairs concurrently; report every failure, then raise."""
    failed = []
    with concurrent.futures.ThreadPoolExecutor(workers or len(jobs) or 1) as pool:
        futures = {pool.submit(job): label for label, job in jobs}
        for future in concurrent.futures.as_completed(futures):
            try:
                future.result()
            except Exception as error:
                failed.append(futures[future])
                say(futures[future], f"FAILED: {error}")
    if failed:
        raise SystemExit("failed: " + ", ".join(sorted(failed)))
