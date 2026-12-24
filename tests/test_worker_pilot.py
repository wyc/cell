"""Exercise timing and failure reporting without a VM or provider."""

import contextlib
import io
from pathlib import Path
import runpy
import sys
import unittest
from unittest.mock import patch

pilot = runpy.run_path(str(Path(__file__).with_name("worker_pilot.py")))


class WorkerPilot(unittest.TestCase):
    def test_timing_is_bound_to_output_and_teardown(self):
        def sample(warm=False, cleaned=True, status=23):
            command = """
import sys
if sys.argv[1] == "True":
    print("Using the prebooted VM. Checking isolation…",file=sys.stderr)
print("private noise",file=sys.stderr)
sys.stdout.buffer.write(sys.stdin.buffer.read())
if sys.argv[2] == "True":
    print("Disposable VM removed. Session control channels closed.",file=sys.stderr)
sys.exit(int(sys.argv[3]))
"""
            return [
                sys.executable,
                "-IB",
                "-c",
                command,
                str(warm),
                str(cleaned),
                str(status),
            ]

        probe = b"example\x00data"
        for warm in (True, False):
            timing = pilot["measure"](
                sample(warm), probe, data=probe, status=23, warm=warm
            )
            self.assertGreater(timing[0], 0)
            self.assertGreaterEqual(timing[1], 0)
        for cmd in [sample(True), sample(cleaned=False), sample(status=0)]:
            with self.assertRaises(ValueError) as error:
                pilot["measure"](cmd, probe, data=probe, status=23)
            self.assertNotIn("private noise", str(error.exception))

    def test_pilot_only(self):
        with (
            patch.dict(pilot["main"].__globals__, measure=self.fail),
            self.assertRaises(SystemExit),
        ):
            pilot["main"]("folio")

    def test_offline_flow(self):
        def run(argv, probe, **options):
            self.assertEqual(argv[:3], ["cell", "run", "pilot-b-123456ab"])
            self.assertIn("--exec", argv)
            self.assertNotIn("-w", argv)
            self.assertNotIn("--workspace", argv)
            return 1, 1

        with (
            patch.object(sys, "platform", "darwin"),
            patch("subprocess.run") as warm,
            patch.dict(pilot["main"].__globals__, measure=run),
            contextlib.redirect_stdout(io.StringIO()) as log,
        ):
            pilot["main"]("pilot-b-123456ab")
        self.assertEqual(log.getvalue().count("PASS"), 7)
        warm.assert_called_once()
