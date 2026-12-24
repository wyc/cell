"""Host inference service. Accept only authenticated, length-delimited model calls."""

import asyncio
import contextlib
import hmac
import json
import math
import os
import re
import signal
import socket
import ssl
import secrets
import subprocess
import sys
import time
from time import monotonic as clock
from pathlib import Path
from datetime import datetime, timedelta, timezone

sys.path.insert(0, str(Path(__file__).resolve().parent / "bin"))
if os.environ.get("CELL_BIN"):
    sys.path.insert(0, os.environ["CELL_BIN"])
import cell_assurance
import cell_billing
from collections import deque
from statistics import median
import cell_inspect
import cell_chat
import cell_local
import cell_providers
from cell_quota import Quota
from cell_audit import (
    AuditCapacity,
    AuditEntryTooLarge,
    receipt_event,
    append,
    append_receipt,
    encode,
    save,
    signed,
    unpack,
)
from cell_store import SHA, read, scan

STATE = None
MAX_REQUEST = 8 * 1024**2
MAX_RESPONSE = 64 * 1024**2


def markers():
    if STATE is None:
        return []
    return [
        bytes.fromhex(x)
        for x in read(STATE["registry"], 1048576).decode().splitlines()
        if x
    ]


def log(**fields):
    if STATE and STATE["retention"] == "full":
        with (Path(STATE["root"]) / "egress.jsonl").open("ab") as f:
            if f.tell() > 128 * 1024**2:
                raise ValueError("egress log full")
            f.write(encode(dict(at=time.time_ns(), **fields)) + b"\n")


def provider_request(req):
    if req.get("model") != "default":
        raise ValueError("unknown model")
    # The endpoint is text chat with client-executed function tools. Avoid
    # passing through URL-bearing media parts or provider-side extensions.
    if not isinstance(req.get("messages"), list):
        raise ValueError("missing messages")
    for message in req["messages"]:
        if not isinstance(message, dict):
            raise ValueError("invalid message")
        content = message.get("content")
        if isinstance(content, list):
            if any(
                not isinstance(v, dict)
                or v.get("type") != "text"
                or not isinstance(v.get("text"), str)
                for v in content
            ):
                raise ValueError("only text parts supported")
        elif content is not None and not isinstance(content, str):
            raise ValueError("invalid content")
    if "web_search_options" in req or any(
        not isinstance(t, dict)
        or t.get("type") != "function"
        or not isinstance(t.get("function"), dict)
        or t["function"].get("name") != "workspace_shell"
        for t in (req.get("tools") or [])
    ):
        raise ValueError("unsupported tools")
    fields = (
        "messages",
        "stream",
        "stream_options",
        "temperature",
        "top_p",
        "top_k",
        "stop",
        "max_tokens",
        "max_completion_tokens",
        "presence_penalty",
        "frequency_penalty",
        "seed",
        "tools",
        "tool_choice",
        "parallel_tool_calls",
        "response_format",
        "reasoning_effort",
        "n",
    )
    return dict({k: req[k] for k in fields if k in req}, model=STATE["policy"]["model"])


def client_choice(choice):
    view = {k: choice[k] for k in ("index", "finish_reason", "text") if k in choice}
    for key in ("delta", "message"):
        msg = choice.get(key)
        if isinstance(msg, dict):
            view[key] = {
                k: msg[k]
                for k in (
                    "role",
                    "content",
                    "tool_calls",
                    "function_call",
                    "refusal",
                    "reasoning_content",
                    "reasoning",
                )
                if k in msg
            }
    return view


def client_body(output, stream):
    # Preserve original signed frames in the trace. Never substitute inside content.
    response_id = "chatcmpl-" + secrets.token_hex(12)

    def frame(event):
        visible = {}
        if "created" in event:
            visible["created"] = event["created"]
        if "choices" in event:
            visible["choices"] = [client_choice(c) for c in event["choices"]]
        if "id" in event:
            visible["id"] = response_id
        if "object" in event:
            visible["object"] = "chat.completion.chunk" if stream else "chat.completion"
        if isinstance(event.get("usage"), dict):
            visible["usage"] = {
                k: v
                for k, v in event["usage"].items()
                if k in ("prompt_tokens", "completion_tokens", "total_tokens")
                and type(v) is int
            }
        if "model" in event:
            visible["model"] = "default"
        return encode(visible)

    if not stream:
        return frame(output)
    return (
        b"".join(b"data: " + frame(event) + b"\n\n" for event in output)
        + b"data: [DONE]\n\n"
    )


def private_mode():
    if STATE.get("retention") not in ("memory", "receipts", "full") or not re.fullmatch(
        "[0-9a-f]{32}", STATE.get("run_id", "")
    ):
        raise ValueError("invalid gateway mode or run")
    return STATE["retention"] in ("memory", "receipts")


def remaining(evidence, policy):
    if evidence:
        age = time.time() * 1000 - evidence["at"]
        if 0 <= age < policy["ttl"]:
            return (policy["ttl"] - age) / 1000
    return 0


def renew(policy):
    # The renewal process gets the bound policy only, even in full sessions.
    if "broker_fd" in STATE:
        raw = cell_providers.exchange(
            STATE.get("renewal_fd", STATE["broker_fd"]),
            encode(dict(policy=policy, renew=True)),
        )
    else:
        raw = cell_providers.renew_evidence(STATE["worker"], policy)
    evidence = json.loads(raw)
    if evidence["model"] != policy["model"] or not remaining(evidence, policy):
        raise ValueError("invalid renewal")
    return evidence


def turn(body, *, quota=False):
    from cryptography.hazmat.primitives.serialization import load_pem_private_key

    root = Path(STATE["root"])
    memory = STATE["retention"] == "memory"
    kind = cell_providers.event_kind(STATE["policy"])
    local = kind == "local"
    host_only = kind is not None
    if kind == "remote" and (
        STATE["retention"] == "receipts"
        or STATE.get("approved_route") != SHA(encode(STATE["policy"]))
        or "credentials" in STATE
        or "local_socket" in STATE
    ):
        raise ValueError("Invalid remote configuration")
    if kind != "remote" and "approved_route" in STATE:
        raise ValueError("Unexpected hosted provider approval")
    if local and (
        STATE["retention"] == "receipts"
        or any(
            k in STATE for k in ("worker", "credentials", "session_key", "broker_fd")
        )
    ):
        raise ValueError("Invalid local gateway configuration")
    STATE["_stage"] = "storage"
    if not memory:
        key = load_pem_private_key(read(STATE["signer"], 4096), None)
    policy = STATE["policy"]
    generation = STATE["generation"]
    private = private_mode()
    run_id = STATE["run_id"]
    if STATE.get("_audit_failed"):
        raise ValueError("receipt storage unavailable")
    if not private:
        secret = (
            bytes.fromhex(STATE["trace_key_hex"])
            if "trace_key_hex" in STATE
            else read(STATE["trace_key"], 32)
        )
        if len(secret) != 32:
            raise ValueError("invalid trace key")
    digest = SHA(encode(policy))
    ident = secrets.token_hex(16)

    chat_id = None

    def record(kind, trace, **kw):
        if memory and host_only:
            return
        if memory:
            # Same pin, signature and evidence checks as a stored receipt.
            # Only the completion tags and cached attestation survive this call.
            receipt_event(
                kind,
                ident,
                time.time_ns(),
                policy,
                **(kw if kind == "provider_tee" else {}),
            )
            return
        if private:
            proof = kw if kind == "provider_tee" else {}
            try:
                append_receipt(
                    root, key, generation, digest, run_id, ident, kind, policy, **proof
                )
            except OSError:
                # A partially published record invalidates the chain for this run.
                STATE["_audit_failed"] = True
                raise
            return
        if chat_id is not None and "response" in trace:
            # Bind routing to the authenticated encrypted trace only.
            trace["chat"] = chat_id
        previous_stage = STATE["_stage"]
        STATE["_stage"] = "storage"
        try:
            append(
                root,
                key,
                generation,
                digest,
                dict(kind=kind, attempt=ident, run_id=run_id, **kw),
                dict(source="shim", attempt=ident, run_id=run_id, **trace),
                secret,
            )
        except (AuditEntryTooLarge, AuditCapacity):
            # Rejected before journaling. An existing start can still be closed.
            raise
        except (OSError, ValueError):
            STATE["_audit_failed"] = True
            raise
        # Recording a failure must preserve the original failure stage.
        STATE["_stage"] = previous_stage

    if quota:
        record("quota_pause", {})
        return b"E", b""
    record("start", {}, model=policy["model"])
    try:
        STATE["_stage"] = "policy"
        m = markers()
        scan(body, m)
        req = json.loads(body)
        if not isinstance(req, dict):
            raise ValueError("bad request")
        scan(encode(req), m)
        sid = req.pop("_session", None)
        req = provider_request(req)
        if not private and "sessions" in STATE:
            req, chat_id = cell_chat.route(req, sid, STATE["sessions"])
            scan(encode(req), m)
        elif not private and STATE.get("history"):
            req = cell_chat.restore(req, STATE["history"].encode())
            scan(encode(req), m)
        if host_only:
            if local and policy["model"] != cell_local.MODEL:
                raise ValueError("Unexpected local model")
            STATE["_stage"] = "worker"
            STATE["_submitted"] = True
            if local:
                reply = cell_local.complete(STATE["local_socket"], req)
            elif "broker_fd" in STATE:
                raw = encode(dict(policy=policy, request=req, key=STATE["session_key"]))
                reply = json.loads(cell_providers.exchange(STATE["broker_fd"], raw))
            else:
                reply = cell_providers.complete(policy, req, STATE["session_key"])
            STATE["_stage"] = "verification"
            output = cell_local.normalize(reply, req)
            scan(encode(output), m)
            stream = req.get("stream") is True
            raw = client_body(output, stream)
            if not 0 < len(raw) <= MAX_RESPONSE:
                raise ValueError("Invalid inference reply")
            STATE["_usage"] = cell_billing.tokens(output)
            record(kind, dict(request=req, response=output, id=ident), id=ident)
            STATE["_completed"] = STATE.get("_completed", 0) + 1
            return (b"S" if stream else b"J"), raw
        STATE["_stage"] = "storage"
        creds = STATE.get("session_key")
        if creds is None:
            creds = json.loads(read(STATE["credentials"], 65536))[0]["value"]["key"]
        if not isinstance(creds, str) or not creds:
            raise ValueError("missing credential")
        cache = root / "state" / "evidence.json"
        cached = STATE.get("_evidence" if private else "_renewed")
        ev = cached if remaining(cached, policy) else None
        # A background renewal is RAM-only until its first completed turn.
        publish = not private
        if not private and ev is None and cache.is_file():
            stored = unpack(read(cache), key.public_key())
            if (
                stored["policy"] == digest
                and stored["generation"] == generation
                and remaining(stored["evidence"], policy)
            ):
                ev = stored["evidence"]
                publish = False
        # Code 92 is reserved for a TLS key mismatch before the POST.
        # Rebuild the entire encrypted request once, under fresh evidence.
        # A conflict, changed TLS key or mismatched receipt signer can only retire
        # cached evidence for the next independently requested turn.
        STATE["_stage"] = "worker"
        started = clock()
        if req.get("stream") is True:
            req["stream_options"] = {"include_usage": True}
        for attempt in range(2):
            payload = encode(
                dict(
                    key=creds,
                    policy=policy,
                    request=req,
                    markers=[x.decode() for x in m],
                    cached=ev,
                )
            )
            try:
                STATE["_submitted"] = True
                if "broker_fd" in STATE:
                    raw = cell_providers.exchange(
                        STATE["broker_fd"],
                        payload,
                        progress=lambda stage: STATE.update(_stage=stage),
                    )
                else:
                    raw = subprocess.run(
                        ["node", STATE["worker"]],
                        input=payload,
                        stdout=subprocess.PIPE,
                        stderr=subprocess.DEVNULL if private else None,
                        timeout=600,
                        check=True,
                    ).stdout
                break
            except (subprocess.CalledProcessError, cell_providers.ProviderError) as exc:
                code = (
                    exc.returncode
                    if isinstance(exc, subprocess.CalledProcessError)
                    else exc.code
                )
                # Only refund known pre-POST failures. A missing receipt is ambiguous.
                if code in (37, 38, 39, 87, 88, 89, 90, 91, 92, 111):
                    STATE["_submitted"] = False
                if code not in (92, 93, 105):
                    raise
                STATE.pop("_evidence", None)
                STATE.pop("_renewed", None)
                if not private and ev is not None and cache.is_file():
                    # If a RAM renewal failed on its first use, do not
                    # resurrect the older disk entry on the next request.
                    prior = unpack(read(cache), key.public_key())
                    if (
                        prior["policy"] == digest
                        and prior["generation"] == generation
                        and prior["evidence"]["at"] <= ev["at"]
                    ):
                        cache.unlink(missing_ok=True)
                if (
                    code != 92
                    or attempt
                    or ev is None
                    or STATE.get("_refresh_blocked")
                    or clock() - started > 20
                ):
                    raise
                ev = None
                publish = not private
        STATE["_stage"] = "verification"
        data = json.loads(raw)
        if cell_assurance.follows(policy):
            if data["evidence"]["model"] != policy[
                "model"
            ] or not cell_assurance.accepts(
                policy, cell_assurance.measurements(data["evidence"])
            ):
                raise ValueError("invalid deployment")
        output = data["output"]
        STATE["_stage"] = "policy"
        scan(encode(output), m)
        STATE["_stage"] = "verification"
        raw = client_body(output, data["stream"])
        if len(raw) > MAX_RESPONSE:
            raise ValueError("response too large")
        STATE["_usage"] = cell_billing.tokens(output)
        if private:
            completion = data["id"]
            if not isinstance(completion, str) or not 0 < len(completion) <= 1024:
                raise ValueError("invalid completion id")
            if "_tag_key" not in STATE:
                STATE["_tag_key"] = secrets.token_bytes(32)
            tag = hmac.digest(
                STATE["_tag_key"], encode([run_id, completion]), "sha256"
            ).hex()
            tags = STATE.setdefault("_tags", set())
            if tag in tags:
                raise ValueError("duplicate completion")
            record(
                "provider_tee",
                {},
                tag=tag,
                evidence=data["evidence"],
                provider=data["receipt"],
            )
            tags.add(tag)
            STATE["_evidence"] = data["evidence"]
            return (b"S" if data["stream"] else b"J"), raw
        if publish:
            STATE["_stage"] = "storage"
            save(
                cache,
                signed(
                    dict(
                        policy=digest, generation=generation, evidence=data["evidence"]
                    ),
                    key,
                ),
            )
            STATE.pop("_renewed", None)
            STATE["_stage"] = "verification"
        _, rh, sh = data["receipt"]["text"].rsplit(":", 2)
        record(
            "provider_tee",
            dict(request=data["request"], response=output, id=data["id"]),
            id=data["id"],
            req=rh,
            resp=sh,
            e2ee=True,
            evidence=data["evidence"],
            receipt=data["receipt"],
        )
    except Exception:
        if not STATE.get("_audit_failed"):
            record("failed", {"blocked": True})
        raise
    STATE["_evidence"] = data["evidence"]
    return (b"S" if data["stream"] else b"J"), raw


# Leave time for one broker renewal (90s). The guest's transport
# deadline also covers a pre-send route change and a full worker deadline.
QUEUE_TIMEOUT = 100
FAILURE_FRAMES = {
    "storage": b"Z",
    "audit_capacity": b"z",
    "audit_entry": b"o",
    "deployment_unapproved": b"A",
    "attestation_rate_limit": b"B",
    "rate_limit": b"B",
    "timeout": b"T",
    "transport": b"C",
    "provider_auth": b"U",
    "provider": b"F",
    "provider_rejected": b"X",
    "provider_server": b"Y",
    "provider_interrupted": b"I",
    "provider_abort": b"a",
    "response_reset": b"r",
    "response_closed": b"p",
    "request_too_large": b"L",
    "response_too_large": b"O",
    "stream_incomplete": b"K",
    "response_format": b"M",
    "response_decryption": b"G",
    "receipt_format": b"W",
    "receipt_signer": b"W",
    "receipt_coverage": b"W",
    "receipt_signature": b"W",
    "receipt_unavailable": b"D",
    "attestation_collateral": b"H",
    "attestation_unavailable": b"h",
    "route_changed": b"V",
    "gateway_changed": b"V",
    "verification": b"V",
    "attestation": b"V",
    "quote_format": b"V",
}


class Gateway(Quota):
    def __init__(self):
        self.lock = asyncio.Lock()
        self.verifier = asyncio.Lock()
        self.closed = False
        self.successful = self.refusals = 0
        self.request_bytes = self.response_bytes = 0
        self.broker_denials = 0 if "broker_fd" in STATE else None
        self.last_evidence = self.last_failure = None
        self.renewal = "idle"
        self.renewal_task = None
        self.scheduled_at = None
        self.retry_at = 0
        self.backoff = 0
        self.meter = cell_billing.Meter(STATE)
        self.started = None
        self.durations = deque(maxlen=128)
        self.queued = self.wait_ms = self.queue_timeouts = 0
        self.consecutive = self.pause_until = self.paused_calls = 0
        self.renewal_margin = 600
        self.current = None
        self.changes = 0
        self.failures = dict.fromkeys(cell_inspect.CATEGORIES, 0)
        self.preflight = False
        self.fixture = None
        if "fixture" in STATE:
            from cell_checks import Fixture

            if (
                STATE["policy"] is not None
                or STATE["retention"] != "memory"
                or any(
                    k in STATE
                    for k in (
                        "session_key",
                        "broker_fd",
                        "renewal_fd",
                        "worker",
                        "signer",
                        "credentials",
                        "control",
                    )
                )
            ):
                raise ValueError("invalid offline gateway")
            self.fixture = Fixture(**STATE["fixture"])

        super().__init__(STATE)

    def snapshot(self):
        return cell_inspect.snapshot(self, STATE)

    def telemetry(self):
        return dict(
            stage=STATE.get("_stage", "policy") if self.started is not None else "idle",
            elapsed_ms=(
                max(0, int((clock() - self.started) * 1000))
                if self.started is not None
                else 0
            ),
            last_ms=self.durations[-1] if self.durations else 0,
            median_ms=int(median(self.durations)) if self.durations else 0,
            queued=self.queued,
            queue_ms=self.wait_ms,
            queue_timeouts=self.queue_timeouts,
            cooldown=self.pause(),
            paused_calls=self.paused_calls,
            usage=self.meter.snapshot(),
        )

    def pause(self):
        return max(0, math.ceil(self.pause_until - clock()))

    def transient(self):
        if self.last_failure in (
            "timeout",
            "transport",
            "provider_server",
            "provider_interrupted",
            "provider_abort",
            "response_reset",
            "response_closed",
            "stream_incomplete",
            "attestation_collateral",
            "attestation_unavailable",
            "receipt_unavailable",
            "rate_limit",
        ):
            self.consecutive += 1
            if self.last_failure == "rate_limit" or self.consecutive >= 3:
                self.pause_until = clock() + 30 * 2 ** min(
                    3, max(0, self.consecutive - 3)
                )
        else:
            self.consecutive = 0

    async def budget_available(self, body):
        if not self.meter.rate or self.calls >= self.limit:
            return True
        try:
            return await asyncio.to_thread(self.meter.reserve, body)
        except asyncio.CancelledError:
            self.closed = True
            raise

    async def measured_turn(self, body):
        STATE.update(_stage="policy", _usage=None, _submitted=False)
        self.started = clock()
        try:
            return await asyncio.to_thread(turn, body)
        except asyncio.CancelledError:
            # Cancelling to_thread cannot stop a submitted worker. Seal the
            # session and never refund its reservation or reuse the broker.
            self.closed = True
            STATE["_submitted"] = True
            raise
        finally:
            self.durations.append(max(0, int((clock() - self.started) * 1000)))
            self.started = None
            usage = STATE.pop("_usage", None)
            submitted = STATE.pop("_submitted", False)
            if self.meter.fd is not None:
                await asyncio.to_thread(self.meter.settle, usage, submitted)
            else:
                self.meter.settle(usage, submitted)
            cap = (self.meter.rate or {}).get("session_usd")
            spent = self.meter.estimated + self.meter.uncertain
            if cap and not self.meter.warned and spent * 5 >= cap * 4:
                self.meter.warned = True
                if self.notice_fd is not None:
                    with contextlib.suppress(OSError):
                        os.write(
                            self.notice_fd,
                            b"\r\nCell estimated session spend has reached 80% of budget.\r\n",
                        )

    def failure(self, exc, stage):
        if isinstance(exc, AuditCapacity):
            return "audit_capacity"
        if isinstance(exc, AuditEntryTooLarge):
            return "audit_entry"
        if (
            self.broker_denials is not None
            and isinstance(exc, cell_providers.ProviderError)
            and exc.code == 95
        ):
            self.broker_denials += 1
            return "policy"
        return cell_inspect.category(exc, stage)

    def retry_after(self):
        return max(0, math.ceil(self.retry_at - clock()))

    def throttle(self, delay):
        self.backoff = max(delay, min(3600, 2 * self.backoff))
        self.retry_at = clock() + self.backoff
        self.renewal_margin = min(1200, max(self.renewal_margin, 600 + self.backoff))

    def renewal_lead(self, policy):
        return min(self.renewal_margin, policy["ttl"] / 3000)

    def adjust(self, add):
        exhausted = self.calls >= self.limit
        result = super().adjust(add)
        if (
            exhausted
            and add
            and self.last_evidence is not None
            and self.renewal == "idle"
            and not self.retry_after()
            and remaining(STATE.get("_evidence"), STATE["policy"])
        ):
            # An earlier scheduled check may have stopped at the old quota.
            self.scheduled_at = None
            self.schedule_renewal()
        return result

    def schedule_renewal(self):
        policy = STATE["policy"]
        if (
            policy.get("profile") != "locked-v2"
            or self.last_evidence is None
            or self.scheduled_at == self.last_evidence
            or self.closed
        ):
            return
        if self.renewal_task:
            self.renewal_task.cancel()
        self.scheduled_at = self.last_evidence
        self.renewal = "scheduled"
        self.renewal_task = asyncio.create_task(
            self.refresh(policy, STATE["_evidence"])
        )

    async def refresh(self, policy, evidence=None):
        # One renewal per used attestation. Idle sessions do not poll forever.
        # Serialize worker access because the broker is a framed stream.
        if evidence is None:
            evidence = STATE["_evidence"]
        lead = self.renewal_lead(policy)
        delay = max(0, remaining(evidence, policy) - lead)
        for attempt in range(3):
            await asyncio.sleep(delay)
            async with self.verifier:
                if self.closed or self.last_evidence != evidence["at"]:
                    return
                if not remaining(evidence, policy) or self.calls >= self.limit:
                    self.renewal = "idle"
                    return
                self.renewal = "checking"
                try:
                    pending = asyncio.create_task(asyncio.to_thread(renew, policy))
                    try:
                        fresh = await asyncio.shield(pending)
                    except asyncio.CancelledError:
                        # Superseding a renewal cannot stop a blocking read.
                        # Drain its reply before releasing the framed stream.
                        with contextlib.suppress(Exception):
                            await pending
                        raise
                except Exception as exc:
                    if self.closed or self.last_evidence != evidence["at"]:
                        return
                    self.renewal = self.failure(exc, "worker")
                    pause = cell_inspect.retry_delay(exc)
                    if pause:
                        self.throttle(pause)
                        delay = self.retry_after()
                    elif self.renewal in (
                        "attestation_collateral",
                        "attestation_unavailable",
                        "timeout",
                        "transport",
                        "rate_limit",
                    ):
                        self.renewal_margin = min(1200, self.renewal_margin + 120)
                        delay = 60 * (attempt + 1)
                    else:
                        return
                    if delay >= remaining(evidence, policy):
                        return
                else:
                    # Publish between turns, never over a newer foreground result.
                    async with self.lock:
                        if self.closed or self.last_evidence != evidence["at"]:
                            return
                        if fresh["at"] <= evidence["at"] or not remaining(
                            fresh, policy
                        ):
                            self.renewal = "idle"
                            return
                        STATE["_evidence"] = fresh
                        if not private_mode():
                            STATE["_renewed"] = fresh
                        self.last_evidence = fresh["at"]
                        self.renewal = "ready"
                        if attempt == 0:
                            self.renewal_margin = max(600, self.renewal_margin - 120)
                        self.backoff = self.retry_at = 0
                        return

    def independent_turn(self):
        # Only valid evidence and independent streams allow overlapping work.
        return ("broker_fd" not in STATE or "renewal_fd" in STATE) and remaining(
            STATE.get("_evidence"), STATE["policy"]
        ) > 0

    @contextlib.asynccontextmanager
    async def admission(self):
        # Bound queueing only. Cancelling a submitted turn would leave the
        # worker running without its audit lock or broker serialization.
        async with contextlib.AsyncExitStack() as gates:
            self.queued += 1
            queued_at = clock()
            try:
                async with asyncio.timeout(QUEUE_TIMEOUT):
                    independent = self.independent_turn()
                    if independent:
                        await gates.enter_async_context(self.lock)
                        # A queued turn can outlive its evidence. Drop the
                        # lock before waiting for renewal to publish.
                        independent = self.independent_turn()
                        if not independent:
                            await gates.aclose()
                    if not independent:
                        await gates.enter_async_context(self.verifier)
                        await gates.enter_async_context(self.lock)
            except TimeoutError:
                self.queue_timeouts += 1
                admitted = False
            else:
                admitted = True
            finally:
                self.queued -= 1
                self.wait_ms = max(0, int((clock() - queued_at) * 1000))
            yield admitted

    async def handle(self, reader, writer):
        # Zero length requests identify the catalog. There is no destination,
        # HTTP method, URL, or upstream header in this protocol.
        try:
            async with asyncio.timeout(15):
                auth = await reader.readexactly(64)
                if not hmac.compare_digest(auth, STATE["token"].encode("ascii")):
                    return
                size = int.from_bytes(await reader.readexactly(4), "big")
                if size == 0xFFFFFFFF:
                    # Reserved authenticated guest preflight notification, never an HTTP body.
                    self.preflight = True
                    writer.write(b"R" + bytes(4))
                    await writer.drain()
                    return
                if size > MAX_REQUEST:
                    return
                body = await reader.readexactly(size)
            # Only complete, authenticated relay payloads, including catalog
            # responses. Excludes framing, TLS, and the upstream connection.
            self.request_bytes += len(body)
            if not size:
                kind, raw = (
                    b"J",
                    encode(
                        {
                            "object": "list",
                            "data": [{"id": "default", "object": "model"}],
                        }
                    ),
                )
                log(kind="catalog", ok=True)
            elif self.fixture is not None:
                if self.closed:
                    return
                finished = self.fixture.complete
                kind, raw = self.fixture.respond(body)
                if self.fixture.interrupt and self.fixture.complete and not finished:
                    # Hold the live guest after it returned the synthetic files.
                    await asyncio.get_running_loop().sock_sendall(self.channel, b"X")
                    await reader.read(1)
                    return
            elif STATE["policy"] is None:
                # Local egress diagnostics have no provider or worker.
                kind, raw = b"E", b""
            else:
                kind, raw = b"E", b""
                async with self.admission() as admitted:
                    transport = getattr(writer, "transport", None)
                    if self.closed or (
                        transport is not None
                        and (transport.is_closing() or reader.at_eof())
                    ):
                        return
                    if not admitted:
                        kind = b"N"
                    elif self.retry_after() and not remaining(
                        STATE.get("_evidence"), STATE["policy"]
                    ):
                        # No provider attempt, audit entry or quota charge.
                        kind = (
                            b"A"
                            if self.last_failure == "deployment_unapproved"
                            else b"B"
                        )
                    elif self.pause():
                        self.paused_calls += 1
                        kind = b"B"
                    elif not await self.budget_available(body):
                        kind = b"P"
                    elif transport is not None and (
                        transport.is_closing() or reader.at_eof()
                    ):
                        # Disconnect during a shared reservation. No upstream dispatch.
                        if self.meter.held:
                            await asyncio.to_thread(self.meter.settle, None, False)
                        return
                    elif self.take():
                        STATE["_stage"] = "policy"
                        STATE["_refresh_blocked"] = bool(
                            self.retry_after() or self.renewal == "checking"
                        )
                        try:
                            kind, raw = await self.measured_turn(body)
                            if (
                                kind not in (b"J", b"S")
                                or not 0 < len(raw) <= MAX_RESPONSE
                            ):
                                raise RuntimeError("invalid worker result")
                            if cell_assurance.follows(STATE["policy"]):
                                row = cell_assurance.measurements(STATE["_evidence"])
                                if self.current and self.current != row:
                                    self.changes += 1
                                self.current = row
                            self.consecutive = self.pause_until = 0
                            self.successful += 1
                            self.last_failure = None
                            self.last_evidence = STATE.get("_evidence", {}).get("at")
                            if not self.retry_after():
                                self.backoff = 0
                            self.schedule_renewal()
                        except Exception as exc:
                            kind, raw = b"E", b""
                            self.last_failure = self.failure(exc, STATE["_stage"])
                            self.failures[self.last_failure] += 1
                            self.transient()
                            if (
                                self.last_evidence is not None
                                and "_evidence" not in STATE
                            ):
                                self.last_evidence = self.scheduled_at = None
                                self.renewal = "idle"
                                if self.renewal_task:
                                    self.renewal_task.cancel()
                            delay = cell_inspect.retry_delay(exc)
                            kind = FAILURE_FRAMES.get(self.last_failure, b"E")
                            if delay:
                                self.throttle(delay)
                            elif self.last_failure == "deployment_unapproved":
                                self.retry_at = clock() + 60
                            log(kind="model", ok=False, reason=self.last_failure)
                    else:
                        self.refusals += 1
                        kind = b"Q"
                        if not self.quota_recorded:
                            self.quota_recorded = True
                            if private_mode():
                                await asyncio.to_thread(turn, None, quota=True)
                            else:
                                log(kind="model", ok=False, reason="quota")
            if len(raw) > MAX_RESPONSE:
                kind, raw = b"E", b""
            writer.write(kind + len(raw).to_bytes(4, "big") + raw)
            await writer.drain()
            self.response_bytes += len(raw)
        except (OSError, asyncio.IncompleteReadError):
            return
        finally:
            writer.close()

    def finish(self):
        # Called on the event loop. Seal admission before counting, so a late
        # request cannot change the verdict while the host collects output.
        self.closed = True
        if self.renewal_task:
            self.renewal_task.cancel()
        if self.lock.locked():
            raise ValueError("inference still active")
        if self.fixture is not None:
            return dict(
                offline=self.preflight
                and self.fixture.complete
                and not self.fixture.failed
            )
        kind = cell_providers.event_kind(STATE.get("policy"))
        if STATE["retention"] == "full":
            # Full sessions log signed records instead of private completion tags.
            return {"calls": self.calls, kind or "verified": self.successful}
        if kind:
            return {"calls": self.calls, kind: STATE.get("_completed", 0)}
        return dict(calls=self.calls, verified=len(STATE.get("_tags", ())))


@contextlib.contextmanager
def pem_pipe(pem):
    reader, writer = os.pipe()
    try:
        with os.fdopen(writer, "wb") as f:
            f.write(pem)
        yield f"/dev/fd/{reader}"
    finally:
        os.close(reader)


def session_ca():
    from cryptography import x509
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import ec

    key = ec.generate_private_key(ec.SECP256R1())
    name = x509.Name([x509.NameAttribute(x509.NameOID.COMMON_NAME, "localhost")])
    now = datetime.now(timezone.utc)
    cert = (
        x509.CertificateBuilder()
        .subject_name(name)
        .issuer_name(name)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - timedelta(minutes=5))
        .not_valid_after(now + timedelta(days=2))
        .add_extension(
            x509.SubjectAlternativeName([x509.DNSName("localhost")]), critical=False
        )
        .add_extension(x509.BasicConstraints(ca=False, path_length=None), critical=True)
        .sign(key, hashes.SHA256())
    )
    public = cert.public_bytes(serialization.Encoding.PEM)
    secret = key.private_bytes(
        serialization.Encoding.PEM,
        serialization.PrivateFormat.PKCS8,
        serialization.NoEncryption(),
    )
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    with pem_pipe(public) as cert_path, pem_pipe(secret) as key_path:
        ctx.load_cert_chain(cert_path, key_path)
    return ctx, public.decode("ascii")


def gateway_endpoint(config):
    # All hosted routes use the inherited policy broker. Validate before
    # opening any listener or acknowledging readiness to the launcher.
    policy = config.get("policy")
    hosted = policy is not None and policy.get("profile") != cell_local.PROFILE
    if hosted != ("broker_fd" in config) or (hosted and "local_socket" in config):
        raise ValueError("Incorrect gateway broker configuration")
    if "renewal_fd" in config and (
        not hosted
        or policy.get("profile") != "locked-v2"
        or config["renewal_fd"] == config["broker_fd"]
    ):
        raise ValueError("Incorrect gateway renewal channel")
    for key in ("broker_fd", "renewal_fd"):
        if key not in config:
            continue
        fd = config[key]
        if type(fd) is not int or fd < 3:
            raise ValueError("Invalid gateway broker descriptor")
        try:
            with socket.socket(fileno=os.dup(fd)) as broker:
                if broker.family != socket.AF_UNIX or broker.type != socket.SOCK_STREAM:
                    raise ValueError("Invalid gateway broker channel")
                broker.getpeername()
        except (OSError, OverflowError) as exc:
            raise ValueError("Missing connected gateway broker") from exc
    if "listener_fd" not in config:
        if sys.platform == "linux":
            raise ValueError("Missing private gateway listener")
        return dict(host="127.0.0.1", port=config["port"])
    import cell_linux

    cell_linux.require_network()
    listener = socket.socket(fileno=config["listener_fd"])
    if listener.getsockname() != (
        "127.0.0.1",
        config["port"],
    ) or not listener.getsockopt(socket.SOL_SOCKET, socket.SO_ACCEPTCONN):
        listener.close()
        raise ValueError("Incorrect private gateway listener")
    return dict(sock=listener)


async def main():
    global STATE
    STATE = json.loads(sys.stdin.readline())
    private_mode()
    gateway = Gateway()
    tls, certificate = session_ca()
    loop = asyncio.get_running_loop()
    channel = socket.socket(fileno=STATE["channel"])
    channel.setblocking(False)
    gateway.channel = channel
    endpoint = gateway_endpoint(STATE)
    async with (
        contextlib.AsyncExitStack() as stack,
        await asyncio.start_server(
            gateway.handle,
            **endpoint,
            ssl=tls,
            ssl_handshake_timeout=10,
        ) as server,
    ):
        stack.enter_context(channel)
        if "control" in STATE:
            await stack.enter_async_context(await gateway.listen(STATE["control"]))
        ready = dict(pid=os.getpid(), nonce=STATE["nonce"], ca=certificate)
        await loop.sock_sendall(channel, encode(ready) + b"\n")
        # The parent owns the only other endpoint. EOF means it exited.
        if await loop.sock_recv(channel, 1) == b"F":
            server.close()
            verdict = gateway.finish()
            await loop.sock_sendall(channel, encode(verdict) + b"\n")
            # The launcher owns process-group shutdown, including child workers.
            await loop.sock_recv(channel, 1)
        # A killed launcher cannot run its shutdown handler. Stop any Node
        # worker before asyncio waits for its blocking subprocess thread.
        if os.getpgrp() == os.getpid():
            os.killpg(os.getpid(), signal.SIGTERM)


if __name__ == "__main__":
    asyncio.run(main())
