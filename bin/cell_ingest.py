"""Sandboxed archive decoder. No filesystem output and no service secrets."""

import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from cell_store import INGEST_CODES, archive, ingest_reason


def main():
    markers = [bytes.fromhex(m) for m in json.loads(sys.stdin.buffer.readline(2**21))]
    for row in archive(
        sys.stdin.buffer,
        int(sys.argv[1]),
        int(sys.argv[2]),
        markers,
        guest_paths=sys.argv[3:] == ["--guest-paths"],
    ):
        sys.stdout.buffer.write(json.dumps(row[:8]).encode() + b"\n")
        if row[-1]:
            sys.stdout.buffer.write(row[-1])


if __name__ == "__main__":
    try:
        main()
    except (OSError, ValueError) as exc:
        # A rejected archive can contain sensitive paths and content. Only
        # return a fixed status, including on the final (non-quiet) save.
        sys.exit(INGEST_CODES.get(ingest_reason(exc), 1))
