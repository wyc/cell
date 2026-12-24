"""Live checks for a newly-created offline pilot. No inference or provider key."""

import os
import re
import secrets
import selectors
import subprocess
import sys
import time


def startup_timing(errors):
    """Only copy numeric durations and known verification paths into reports."""
    timing = {}
    phases = re.search(
        rb"^Boot and SSH (\d{1,4}\.\d)s, isolation checks and tools (\d{1,4}\.\d)s\.$",
        errors,
        re.M,
    )
    if phases:
        timing["boot_ssh_ms"] = round(float(phases[1]) * 1000)
        timing["checks_tools_ms"] = round(float(phases[2]) * 1000)
    tools = re.search(
        rb"^Workbench setup after SSH took (\d{1,4}\.\d)s\.$", errors, re.M
    )
    if tools:
        timing["workbench_ms"] = round(float(tools[1]) * 1000)
        if b"Workbench tree verified during this boot." in errors:
            timing["verification"] = "boot"
        elif b"Installing the native Workbench" in errors:
            timing["verification"] = "install"
        else:
            timing["verification"] = "after_ssh"
    return timing


def measure(
    argv,
    expected,
    *,
    data=b"",
    status=0,
    warm=False,
    prepared=False,
    timeout=300,
    timing=None,
):
    # Observe stdout before teardown. Do not persist or echo worker output.
    start = time.monotonic()
    output = bytearray()
    errors = bytearray()
    ready = None
    with (
        subprocess.Popen(
            argv, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE
        ) as child,
        selectors.DefaultSelector() as events,
    ):
        try:
            child.stdin.write(data)
            child.stdin.close()
            events.register(child.stdout, selectors.EVENT_READ, output)
            events.register(child.stderr, selectors.EVENT_READ, errors)
            while events.get_map():
                remaining = start + timeout - time.monotonic()
                if remaining <= 0 or not (blocks := events.select(remaining)):
                    raise TimeoutError("worker timed out")
                for key, _ in blocks:
                    chunk = os.read(key.fd, 8192)
                    if not chunk:
                        events.unregister(key.fileobj)
                        continue
                    if len(key.data) + len(chunk) > 1024 * 1024:
                        raise ValueError("unexpected output volume")
                    key.data.extend(chunk)
                    if ready is None and output.startswith(expected):
                        ready = time.monotonic()
            result = child.wait(timeout=max(0, start + timeout - time.monotonic()))
        finally:
            if child.poll() is None:
                child.terminate()
                try:
                    child.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    child.kill()
    if result != status or output != expected or ready is None:
        raise ValueError("unexpected worker result")
    if warm != (b"Using the prebooted VM." in errors):
        raise ValueError("unexpected boot path")
    if prepared and b"Cloning a prepared Workbench." not in errors:
        raise ValueError("prepared template was not used")
    if b"Disposable VM removed. Session control channels closed." not in errors:
        raise ValueError("cleanup unconfirmed")
    done = time.monotonic()
    if timing is not None:
        timing.update(startup_timing(errors))
    return ready - start, done - ready


def main(name):
    if not re.fullmatch("pilot-[ab]-[0-9a-f]{8}", name):
        raise SystemExit("Use a disposable pilot created by check-pilots.sh.")
    probe = secrets.token_hex(12).encode() + b"\n"
    base = ["cell", "run", name]
    private = [*base, "--incognito", "--exec"]
    saved = [*base, "--exec"]

    def check(label, args, *, expected=probe, **options):
        print(f"Checking {label}…", flush=True)
        try:
            ready, cleanup = measure(args, expected, **options)
        except (OSError, ValueError, subprocess.SubprocessError) as exc:
            raise SystemExit(
                f"FAIL {label} ({type(exc).__name__}). Check cell inspect {name}."
            ) from None
        print(
            f"PASS {label}. First output {ready:.2f}s, remaining time {cleanup:.2f}s.",
            flush=True,
        )

    check("cold worker", [*private, "cat"], data=probe)
    if sys.platform == "darwin":
        subprocess.run(
            ["cell", "system", "warm", name],
            stdin=subprocess.DEVNULL,
            check=True,
            timeout=300,
        )
        check("prebooted worker", [*private, "cat"], data=probe, warm=True)
    check(
        "save on nonzero exit",
        [*saved, "bash", "-c", "cat > pilot.txt && cat pilot.txt && exit 23"],
        data=probe,
        status=23,
    )
    check(
        "private separation",
        [
            *private,
            "bash",
            "-c",
            "test ! -e pilot.txt && cat > pilot.txt && cat pilot.txt",
        ],
        data=b"private-" + probe,
        expected=b"private-" + probe,
    )
    check("restore after private exit", [*saved, "cat", "pilot.txt"])
    if sys.platform == "darwin":
        check(
            "save and prepare next boot",
            [*base, "--keep-warm", "--exec", "cat", "pilot.txt"],
        )
        check(
            "immediate handoff to private worker",
            [*private, "bash", "-c", "test ! -e pilot.txt && cat"],
            data=probe,
            warm=True,
        )


if __name__ == "__main__":
    main(*sys.argv[1:])
