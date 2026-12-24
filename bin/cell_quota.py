"""Session-local quota. The only control endpoint is a host Unix socket."""

import asyncio
import json
import os
import socket
from pathlib import Path

MAX_REQUESTS = 10000


def address(home, name):
    return home / "logs" / ("quota-" + name + ".sock")


def query(path, add):
    if type(add) is not int or not 0 <= add <= MAX_REQUESTS:
        raise ValueError("invalid quota increment")
    with socket.socket(socket.AF_UNIX) as conn:
        conn.settimeout(3)
        try:
            conn.connect(str(path))
        except (FileNotFoundError, ConnectionRefusedError) as exc:
            raise ValueError(
                "No active quota service for this cell. Sessions started before "
                "live quota support cannot be extended."
            ) from exc
        conn.sendall(str(add).encode() + b"\n")
        with conn.makefile("rb") as stream:
            reply = json.loads(stream.readline(256))
    if "error" in reply:
        raise ValueError("request increase exceeds the session ceiling")
    print(
        f"{reply['used']} of {reply['limit']} requests used. Session ceiling {reply['ceiling']}."
    )


class Quota:
    def __init__(self, config):
        self.calls = 0
        self.limit = (config.get("policy") or {}).get("requests", 0)
        self.ceiling = config.get("ceiling", self.limit)
        if not 0 <= self.limit <= self.ceiling <= MAX_REQUESTS:
            raise ValueError("invalid quota bounds")
        self.notice_fd = config.get("notice_fd")
        self.name = config.get("name")
        self.quota_recorded = False
        self.warned = False

    def notify(self, message):
        if self.notice_fd is None:
            return
        hint = ""
        if self.limit < self.ceiling:
            hint = f" In another terminal, run cell system quota {self.name} --add {min(100, self.ceiling - self.limit)} to extend."
        try:
            os.write(
                self.notice_fd,
                f"\r\nCell quota {message}. {self.calls}/{self.limit} requests used.{hint}\r\n".encode(),
            )
        except OSError:
            self.notice_fd = None

    def take(self):
        if self.calls >= self.limit:
            return False
        self.calls += 1
        if self.calls == self.limit:
            self.notify("reached")
        elif not self.warned and 5 * self.calls >= 4 * self.limit:
            self.warned = True
            self.notify("warning")
        return True

    def adjust(self, add):
        if type(add) is not int or not 0 <= add <= self.ceiling - self.limit:
            raise ValueError("invalid quota increment")
        if add:
            self.limit += add
            self.warned = False
            self.quota_recorded = False
        return dict(used=self.calls, limit=self.limit, ceiling=self.ceiling)

    async def control(self, reader, writer):
        try:
            line = await asyncio.wait_for(reader.readline(), 2)
            if line == b"inspect\n" and hasattr(self, "snapshot"):
                reply = self.snapshot()
            elif line.endswith(b"\n") and line[:-1].isdigit():
                reply = self.adjust(int(line))
            else:
                raise ValueError("invalid request")
        except (ValueError, TimeoutError):
            reply = {"error": True}
        try:
            writer.write(json.dumps(reply, separators=(",", ":")).encode() + b"\n")
            await writer.drain()
        finally:
            writer.close()

    async def listen(self, path):
        # The launcher holds the cell lock. No other live gateway can own it.
        Path(path).unlink(missing_ok=True)
        server = await asyncio.start_unix_server(self.control, path=path, limit=16)
        os.chmod(path, 0o600)
        return server
