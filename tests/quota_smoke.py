"""Offline session with a real operator command, control socket and fake model."""

import asyncio
import io
import runpy
import sys
import tempfile
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
app = runpy.run_path(str(ROOT / "egress-policy.py"))
cell_quota = sys.modules["cell_quota"]


class Writer(io.BytesIO):
    async def drain(self):
        pass

    def close(self):
        pass


async def main():
    with tempfile.TemporaryDirectory(dir="/tmp") as home:
        root = Path(home)
        (root / "logs").mkdir()
        (root / "cells/demo").mkdir(parents=True)
        config = dict(
            policy=dict(requests=2),
            ceiling=4,
            root=home,
            retention="receipts",
            run_id="a" * 32,
            token="x" * 64,
        )

        def turn(body, quota=False):
            return (b"E", b"") if quota else (b"J", b"fixture")

        async def command(*args):
            p = await asyncio.create_subprocess_exec(
                sys.executable,
                "-I",
                "-B",
                str(ROOT / "bin/cell"),
                "quota",
                "demo",
                *args,
                env=dict(CELL_HOME=home, HOME=home, PATH="/usr/bin:/bin"),
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
            )
            out, err = await p.communicate()
            return p.returncode, out + err

        with patch.dict(app["turn"].__globals__, STATE=config, turn=turn):
            g = app["Gateway"]()

            async def send():
                reader = asyncio.StreamReader()
                reader.feed_data(b"x" * 64 + b"\x00\x00\x00\x02{}")
                w = Writer()
                await g.handle(reader, w)
                return w.getvalue()[:1]

            path = cell_quota.address(root, "demo")
            async with await g.listen(path):
                assert path.stat().st_mode & 0o777 == 0o600
                assert await send() == await send() == b"J"
                assert await send() == b"Q"
                assert b"2 of 2" in (await command())[1]
                assert (await command("--add", "3"))[0] != 0
                assert (await command("--add", "-1"))[0] != 0
                assert b"2 of 4" in (await command("--add", "2"))[1]
                assert await send() == b"J"
                assert b"3 of 4" in (await command())[1]
            assert (await command())[0] != 0
            print("Quota pause, bounded extension, resume and offline refusal passed")


asyncio.run(main())
