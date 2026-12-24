"""Host pricing and admission. All money is integer trillionths of a USD.

The gateway never opens a ledger. A launcher-owned socket accepts one outstanding
reservation at a time, scoped to its configured cell and credential. Commit the
maximum first so losing either process cannot implicitly refund a submitted call.
"""

import contextlib
import hashlib
import json
import re
import socket
import sqlite3
import stat
import threading
from datetime import datetime, timezone

from cell_assurance import NEAR_CATALOG

# Public list prices and rounded-up input ceilings. See docs/BILLING.md.
DEFAULT_RATES = {entry["model"]: entry["rates"] for entry in NEAR_CATALOG.values()}

USD = 10**12
MAX_AMOUNT = 1_000_000 * USD


def amount(value):
    if not isinstance(value, str) or not re.fullmatch(
        r"(?:0|[1-9]\d{0,6})(?:\.\d{1,6})?", value, re.ASCII
    ):
        raise ValueError("Use a positive USD amount with up to six decimal places")
    whole, _, frac = value.partition(".")
    result = int(whole) * USD + int(frac.ljust(12, "0"))
    if not 0 < result <= MAX_AMOUNT:
        raise ValueError("USD amount must be positive and at most 1000000")
    return result


def unique(items):
    result = dict(items)
    if len(result) != len(items):
        raise ValueError("Duplicate billing policy field")
    return result


def pricing(home, policy, budget):
    path = home / "billing.json"
    if policy.get("profile") == "local-v1":
        if budget is not None:
            raise ValueError("Local Qwen has no provider budget")
        return None
    try:
        info = path.lstat()
    except FileNotFoundError:
        return parse('{"version":1}', policy.get("model"), budget)
    if (
        not stat.S_ISREG(info.st_mode)
        or info.st_size > 65536
        or info.st_mode & 0o022
        or info.st_uid != 0
    ):
        raise ValueError(
            "billing.json must be a small administrator-owned regular file"
        )
    return parse(path.read_text(), policy["model"], budget)


def parse(text, model, budget=None):
    raw = json.loads(text, object_pairs_hook=unique)
    fields = {"version", "rates", "session_usd", "cell_daily_usd", "key_monthly_usd"}
    if (
        not isinstance(raw, dict)
        or raw.keys() - fields
        or type(raw.get("version")) is not int
        or raw["version"] != 1
        or not isinstance(raw.get("rates", {}), dict)
    ):
        raise ValueError("Expected billing.json version 1 with model rates")
    limits = {
        key: amount(raw[key]) if key in raw else 0
        for key in fields - {"version", "rates"}
    }
    if budget is not None:
        cap = amount(budget)
        if limits["session_usd"] and cap > limits["session_usd"]:
            raise ValueError("Requested budget exceeds the administrator session limit")
        limits["session_usd"] = cap
    prices = {}
    for name, rate in {**DEFAULT_RATES, **raw.get("rates", {})}.items():
        required = {"max_input_tokens", "input", "output"}
        if (
            not isinstance(rate, dict)
            or not required <= rate.keys() <= required | {"cached"}
            or type(rate["max_input_tokens"]) is not int
            or not 1 <= rate["max_input_tokens"] <= 100_000_000
        ):
            raise ValueError("Invalid fields or input ceiling in billing.json")
        prices[name] = dict(
            prompt=amount(rate["input"]) // 10**6,
            cached=amount(rate.get("cached", rate["input"])) // 10**6,
            output=amount(rate["output"]) // 10**6,
            maximum=rate["max_input_tokens"],
        )
        if reservation(prices[name]) > MAX_AMOUNT:
            raise ValueError("Per-request reservation exceeds supported range")
    if model not in prices:
        if any(limits.values()):
            raise ValueError("Missing model price for a budgeted route in billing.json")
        return None
    return dict(**prices[model], **limits)


def reservation(rate, output=16384):
    return (
        max(rate["prompt"], rate["cached"]) * rate["maximum"] + rate["output"] * output
    )


def quote(rate, tokens):
    prompt, completion, cached = tokens
    return (
        (prompt - cached) * rate["prompt"]
        + cached * rate["cached"]
        + completion * rate["output"]
    )


def tokens(output):
    # SSE usage is cumulative. Read only the final usage report, never sum chunks.
    frames = output if isinstance(output, list) else [output]
    for frame in reversed(frames):
        if not isinstance(frame, dict) or frame.get("usage") is None:
            continue
        u = frame["usage"]
        if not isinstance(u, dict):
            return None
        details = u.get("prompt_tokens_details") or {}
        if not isinstance(details, dict):
            return None
        p, c = u.get("prompt_tokens"), u.get("completion_tokens")
        cached = details.get("cached_tokens", u.get("prompt_cache_hit_tokens", 0))
        if (
            any(type(n) is not int or not 0 <= n <= 100_000_000 for n in (p, c, cached))
            or not p
            or cached > p
            or (
                "total_tokens" in u
                and (type(u["total_tokens"]) is not int or u["total_tokens"] != p + c)
            )
        ):
            return None
        return p, c, cached
    return None


def shared(rate):
    return rate and (rate["cell_daily_usd"] or rate["key_monthly_usd"])


class Ledger:
    def __init__(self, path, rate, name, credential):
        self.path = path
        self.rate = rate
        self.cell = hashlib.sha256(name.encode()).hexdigest()
        self.key = hashlib.sha256(credential.encode()).hexdigest()
        self.pending = None

    def reserve(self, charge):
        if self.pending or not 0 < charge <= reservation(self.rate):
            raise ValueError("Invalid reservation")
        now = datetime.now(timezone.utc)
        rows = [
            (scope, period, identity, limit)
            for scope, period, identity, limit in (
                (
                    "month",
                    now.strftime("%Y-%m"),
                    self.key,
                    self.rate["key_monthly_usd"],
                ),
                (
                    "day",
                    now.strftime("%Y-%m-%d"),
                    self.cell,
                    self.rate["cell_daily_usd"],
                ),
            )
            if limit
        ]
        result = self.update(rows, charge, True)
        if result == "ok":
            self.pending = rows, charge
        return result

    def settle(self, cost):
        if not self.pending or not 0 <= cost <= MAX_AMOUNT:
            raise ValueError("No matching reservation")
        rows, held = self.pending
        self.update(rows, cost - held, False)
        self.pending = None

    def update(self, rows, change, admission):
        with contextlib.closing(sqlite3.connect(self.path, timeout=3)) as db, db:
            db.execute("BEGIN IMMEDIATE")
            db.execute("""CREATE TABLE IF NOT EXISTS spend (
                scope TEXT, period TEXT, identity TEXT, value INTEGER NOT NULL CHECK(
                typeof(value)='integer' AND value>=0), PRIMARY KEY(scope,period,identity))""")
            updates = []
            for scope, period, identity, cap in rows:
                key = (scope, period, identity)
                row = db.execute(
                    "SELECT value FROM spend WHERE scope=? AND period=? AND identity=?",
                    key,
                ).fetchone()
                if not admission and not row:
                    raise ValueError("Reservation missing")
                value = (row[0] if row else 0) + change
                if admission and value > cap:
                    return scope
                updates.append((*key, value))
            db.executemany("INSERT OR REPLACE INTO spend VALUES (?,?,?,?)", updates)
            # Keep the immediately preceding period too for in-flight settlements.
            if admission:
                for scope, period, _, _ in rows:
                    valid = db.execute(
                        "SELECT DISTINCT period FROM spend WHERE scope=? AND period<? ORDER BY period DESC LIMIT 1",
                        (scope, period),
                    ).fetchone()
                    if valid:
                        db.execute(
                            "DELETE FROM spend WHERE scope=? AND period<?",
                            (scope, valid[0]),
                        )
            return "ok"


def summary(path):
    if not path.exists():
        return {}
    now = datetime.now(timezone.utc)
    with contextlib.closing(
        sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)
    ) as db:
        return {
            scope: sum(v[0] for v in amounts)
            for scope, period in (
                ("month", now.strftime("%Y-%m")),
                ("day", now.strftime("%Y-%m-%d")),
            )
            if (
                amounts := db.execute(
                    "SELECT value FROM spend WHERE scope=? AND period=?",
                    (scope, period),
                ).fetchall()
            )
        }


def serve(sock, ledger):
    # No filenames, credential selectors or arbitrary queries cross this channel.
    try:
        with sock.makefile("rb") as reader:
            while line := reader.readline(32):
                if not re.fullmatch(rb"[RS][0-9]{1,19}\n", line):
                    return
                value = int(line[1:])
                if line.startswith(b"R"):
                    verdict = ledger.reserve(value)
                else:
                    ledger.settle(value)
                    verdict = "ok"
                sock.sendall({"day": b"D", "month": b"M", "ok": b"Y"}[verdict])
    except (ValueError, OSError, sqlite3.Error, OverflowError):
        # Closing this channel stops further paid inference.
        pass
    finally:
        sock.close()


@contextlib.contextmanager
def channel(ledger):
    server, client = socket.socketpair()
    worker = threading.Thread(target=serve, args=(server, ledger), daemon=True)
    worker.start()
    try:
        yield client.fileno()
    finally:
        client.close()
        worker.join(timeout=4)


def exchange(fd, action, value):
    with socket.fromfd(fd, socket.AF_UNIX, socket.SOCK_STREAM) as sock:
        sock.settimeout(5)
        sock.sendall(f"{action}{value}\n".encode())
        result = sock.recv(1)
        if result not in (b"D", b"M", b"Y"):
            raise OSError("Budget service unavailable")
        return {b"D": "day", b"M": "month", b"Y": "ok"}[result]


class Meter:
    def __init__(self, config):
        self.rate = config.get("billing")
        self.fd = config.get("billing_fd")
        self.prompt = self.output = self.cached = self.unknown = 0
        self.estimated = self.uncertain = self.held = 0
        self.block = None
        self.refusals = 0
        self.last = 0
        self.warned = False

    def reserve(self, body):
        if not self.rate:
            return True
        if self.block not in ("unavailable", "overrun"):
            self.block = None
            # Reserve the configured model input ceiling, including restored chat.
            # Output is bounded independently by the provider adapters.
            try:
                req = json.loads(body)
                limit = (
                    req.get("max_completion_tokens") or req.get("max_tokens") or 16384
                )
            except (ValueError, AttributeError, RecursionError):
                limit = 16384
            self.max_out = (
                min(limit, 16384) if type(limit) is int and limit > 0 else 16384
            )
            hold = reservation(self.rate, self.max_out)
            cap = self.rate["session_usd"]
            if cap and self.estimated + self.uncertain + hold > cap:
                self.block = "session"
            elif shared(self.rate):
                try:
                    result = exchange(self.fd, "R", hold)
                    if result != "ok":
                        self.block = result
                except OSError:
                    self.block = "unavailable"
            if not self.block:
                self.held = hold
                return True
        self.refusals += 1
        return False

    def settle(self, usage, submitted):
        cost = 0
        if usage is not None:
            p, c, cached = usage
            self.prompt += p
            self.output += c
            self.cached += cached
            self.last = p
            if self.rate:
                cost = quote(self.rate, usage)
                if p > self.rate["maximum"] or c > self.max_out:
                    self.block = "overrun"
                self.estimated += cost
        elif submitted:
            self.unknown += 1
            cost = self.held
            self.uncertain += cost
        if shared(self.rate):
            try:
                if exchange(self.fd, "S", cost) != "ok":
                    self.block = "unavailable"
            except OSError:
                self.block = "unavailable"
        self.held = 0

    def snapshot(self):
        info = dict(
            prompt=self.prompt,
            completion=self.output,
            cached=self.cached,
            last_prompt=self.last,
            unknown=self.unknown,
        )
        if self.rate:
            info.update(
                estimated=self.estimated,
                uncertain=self.uncertain,
                reserved=self.held,
                limit=self.rate["session_usd"],
                blocked=self.block,
                refusals=self.refusals,
                shared=bool(shared(self.rate)),
            )
        return info
