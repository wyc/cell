"""Signed verdicts with an independently loaded key and durable chain tip."""

import base64
import io
import json
import os
import re
import stat
import tempfile
import time
from pathlib import Path

from cell_providers import event_kind
from cell_assurance import accepts, follows, DEFAULT_NEAR, LEGACY_NEAR
from cell_store import MAX_LOG, SHA, read, seal, unseal
from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey


def encode(obj):
    return json.dumps(
        obj, separators=(",", ":"), ensure_ascii=False, allow_nan=False
    ).encode()


def signed(obj, key):
    return encode({**obj, "sig": base64.b64encode(key.sign(encode(obj))).decode()})


def unpack(data, key):
    obj = json.loads(data)
    sig = obj.pop("sig")
    try:
        key.verify(base64.b64decode(sig, validate=True), encode(obj))
    except InvalidSignature as e:
        raise ValueError("invalid signature") from e
    return obj


def save(path, data):
    path = Path(path)
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as f:
        try:
            f.write(data)
            f.flush()
            os.fsync(f.fileno())
            os.replace(f.name, path)
        finally:
            Path(f.name).unlink(missing_ok=True)


PENDING = "pending-audit"
_LOGS = ("trace.enc", "host-audit.jsonl")
_MAX_ENTRY = 16 * 1024**2
MAX_TRACE_LOG = 512 * 1024**2
SEGMENT_BYTES = 128 * 1024**2
RETENTION = "trace-retention.json"
SEGMENT = re.compile(r"trace-([1-9][0-9]{0,18})\.enc")


class AuditCapacity(ValueError):
    """A bounded workspace log cannot fit another turn."""


class AuditEntryTooLarge(ValueError):
    """Rejected before writing the append journal."""


def _limit(name):
    return MAX_TRACE_LOG if name == "trace.enc" else MAX_LOG


def _size(path):
    try:
        st = path.lstat()
    except FileNotFoundError:
        return 0
    if not stat.S_ISREG(st.st_mode):
        raise ValueError("invalid evidence file")
    return st.st_size


def segments(root):
    sealed = []
    for path in root.glob("trace-*.enc"):
        match = SEGMENT.fullmatch(path.name)
        if not match or not _size(path):
            raise ValueError("invalid encrypted trace segment")
        sealed.append((int(match[1]), path))
    return sorted(sealed)


def has_traces(root):
    return (
        os.path.lexists(root / "trace.enc")
        or os.path.lexists(root / RETENTION)
        or bool(segments(root))
    )


def capacity(root):
    sealed = segments(root)
    return {
        "sealed_segments": len(sealed),
        "sealed_bytes": sum(_size(path) for _, path in sealed),
        "trace_bytes": _size(root / "trace.enc"),
        "max_trace_bytes": MAX_TRACE_LOG,
        "audit_bytes": _size(root / "host-audit.jsonl"),
        "max_audit_bytes": MAX_LOG,
        "max_entry_bytes": _MAX_ENTRY,
    }


def _log_file(path):
    return os.fdopen(os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), "rb")


def trace_lines(path, secret):
    with _log_file(path) as f:
        st = os.fstat(f.fileno())
        if not stat.S_ISREG(st.st_mode) or st.st_size > MAX_TRACE_LOG:
            raise ValueError("invalid or oversized trace")
        while line := f.readline(_MAX_ENTRY + 2):
            if (
                len(line) > _MAX_ENTRY + 1
                or not line.endswith(b"\n")
                or f.tell() > st.st_size
            ):
                raise ValueError("incomplete or oversized trace record")
            record = unseal(base64.b64decode(line[:-1], validate=True), secret)
            if not record or b"\n" in record or b"\r" in record:
                raise ValueError("invalid trace record")
            yield record
        if f.tell() != st.st_size:
            raise ValueError("trace changed during read")


def rekey_segment(source, old_key, dest, new_key):
    # Destination is a new, unpublished workspace generation. Read back each
    # envelope without materializing a whole segment in plaintext.
    with dest.open("xb") as f:
        os.fchmod(f.fileno(), 0o600)
        for record in trace_lines(source, old_key):
            f.write(base64.b64encode(seal(record, new_key)) + b"\n")
        f.flush()
        os.fsync(f.fileno())
    for original, restored in zip(
        trace_lines(source, old_key), trace_lines(dest, new_key), strict=True
    ):
        if original != restored:
            raise ValueError("workspace trace changed during rekey")


class TraceRecords:
    """Verify every retained record, optionally collecting one run across segments."""

    def __init__(self, root, secret, *, capture=False, capture_run=None):
        self.root = root
        self.secret = secret
        self.active = io.BytesIO() if capture else None
        self.capture_run = capture_run

    def _capture(self, record, *, sealed):
        if self.active is None:
            return
        if self.capture_run is None:
            if sealed:
                return
        elif (
            self.capture_run.encode() not in record
            or json.loads(record).get("run_id") != self.capture_run
        ):
            return
        if self.active.tell() + len(record) + 1 > MAX_TRACE_LOG:
            raise ValueError("oversized run trace")
        self.active.write(record + b"\n")

    def records(self, offset=0):
        count = offset
        sealed = segments(self.root)
        for end, path in sealed:
            if end <= offset:
                continue  # Committed retention, unlink interrupted.
            for record in trace_lines(path, self.secret):
                count += 1
                self._capture(record, sealed=True)
                yield record
            if count != end:
                raise ValueError("wrong trace segment boundary")
        path = self.root / "trace.enc"
        if os.path.lexists(path) or (not sealed and not offset):
            for record in trace_lines(path, self.secret):
                self._capture(record, sealed=False)
                yield record


def open_trace(root, secret):
    # Full evidence exports require every original trace record.
    if os.path.lexists(root / RETENTION):
        raise ValueError("Traces were pruned. Use a deliverables-only export.")
    result = io.BytesIO()
    for record in TraceRecords(root, secret).records():
        if result.tell() + len(record) + 1 > MAX_TRACE_LOG:
            raise ValueError("Combined evidence exceeds the export limit")
        result.write(record + b"\n")
    return result.getvalue()


def rotate_trace(root, public, generation):
    """Caller has verified the complete chain and recovered pending runs under lock."""
    path = root / "trace.enc"
    if _size(path) < SEGMENT_BYTES:
        return
    head = unpack(read(root / "head.json", 4096), public)
    end = _integer(head["count"])
    dest = root / f"trace-{end}.enc"
    if (
        head["generation"] != generation
        or os.path.lexists(dest)
        or os.path.lexists(root / PENDING)
    ):
        raise ValueError("cannot seal trace with conflicting evidence")
    # No empty replacement is required. The next journaled append creates it.
    os.rename(path, dest)
    _sync_directory(root)


def retained_offset(root, public, generation, lines):
    marker = root / RETENTION
    if not os.path.lexists(marker):
        return 0
    obj = unpack(read(marker, 4096), public)
    end = _integer(obj["through"], len(lines))
    if obj != dict(
        kind="trace-retention-v1",
        generation=generation,
        through=end,
        tip=SHA(lines[end - 1]),
    ):
        raise ValueError("invalid trace retention boundary")
    return end


def prune_segments(root, key, generation, keep):
    """Only after workspace verification under lock. Never prune the active file."""
    if type(keep) is not int or keep < 0 or os.path.lexists(root / PENDING):
        raise ValueError("invalid trace retention request")
    lines = read(root / "host-audit.jsonl").splitlines()
    offset = retained_offset(root, key.public_key(), generation, lines)
    sealed = segments(root)
    retained = [end for end, _ in sealed if end > offset]
    if len(retained) > keep:
        offset = retained[len(retained) - keep - 1]
        boundary = dict(
            kind="trace-retention-v1",
            generation=generation,
            through=offset,
            tip=SHA(lines[offset - 1]),
        )
        # Publish signed intent durably before deleting a single encrypted byte.
        save(root / RETENTION, signed(boundary, key))
        _sync_directory(root)
    for end, path in sealed:
        if end <= offset:
            path.unlink()
    _sync_directory(root)


def _append_line(path, record):
    with os.fdopen(
        os.open(
            path,
            os.O_CREAT | os.O_APPEND | os.O_NOFOLLOW | os.O_WRONLY,
            0o600,
        ),
        "ab",
    ) as f:
        if f.tell() + len(record) + 1 > _limit(path.name) or len(record) > _MAX_ENTRY:
            raise ValueError("evidence quota exceeded")
        f.write(record + b"\n")
        f.flush()
        os.fsync(f.fileno())


def _sync_directory(root):
    fd = os.open(root, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def _stage_append(root, key, generation, previous, records, end, *, starting):
    # One writer per workspace. Bind both byte offsets and the exact encrypted
    # record to the two signed heads before touching either append-only log.
    path = root / PENDING
    if os.path.lexists(path):
        raise ValueError("unfinished audit write")
    offsets = []
    for name, record in zip(_LOGS, records, strict=True):
        log = root / name
        offset = _size(log)
        if len(record) > _MAX_ENTRY:
            raise AuditEntryTooLarge("evidence record too large")
        # The gateway serializes turns. Reserve a full terminal record in both
        # logs before committing the start or submitting a billable request.
        reserve = _MAX_ENTRY + 1 if starting else 0
        if offset + len(record) + 1 + reserve > _limit(name):
            raise AuditCapacity("workspace evidence limit reached")
        offsets.append(offset)
    payload = b"\n".join((*records, end))
    header = signed(
        dict(
            kind="workspace-append-v1",
            generation=generation,
            offsets=offsets,
            previous=SHA(previous),
            payload=SHA(payload),
        ),
        key,
    )
    save(path, header + b"\n" + payload)
    _sync_directory(root)


def _finish_append(root):
    # If the unlink is lost, replay sees the completed head and does no writes.
    _sync_directory(root)
    (root / PENDING).unlink()


def recover_append(root, public, generation):
    """Under the cell lock, after gateway shutdown. Never truncate a log."""
    path = root / PENDING
    raw = read(path, 2 * _MAX_ENTRY + 65536)
    header, payload = raw.split(b"\n", 1)
    intent = unpack(header, public)
    head = root / "head.json"
    current = read(head) if os.path.lexists(head) else b""
    trace, audit, end = payload.split(b"\n")
    if (
        intent.get("kind") != "workspace-append-v1"
        or intent.get("generation") != generation
        or intent.get("payload") != SHA(payload)
        or (current != end and intent["previous"] != SHA(current))
    ):
        raise ValueError("audit write does not match this workspace")
    # Check BOTH tails first. Even a single conflicting byte stops recovery.
    writes = []
    for name, start, record in zip(
        _LOGS, intent["offsets"], (trace, audit), strict=True
    ):
        log = root / name
        line = record + b"\n"
        size = _size(log)
        if (
            not 0 <= start <= size
            or start + len(line) > _limit(name)
            or len(record) > _MAX_ENTRY
        ):
            raise ValueError("conflicting audit tail")
        tail = b""
        if size:
            with _log_file(log) as stream:
                stream.seek(start)
                tail = stream.read(len(line) + 1)
        if (
            len(tail) != size - start
            or not line.startswith(tail)
            or (current == end and tail != line)
        ):
            raise ValueError("conflicting audit tail")
        writes.append((log, line[len(tail) :]))
    for log, suffix in writes:
        if suffix:
            _append_line(log, suffix[:-1])
    if current != end:
        _sync_directory(root)
        save(head, end)
    _finish_append(root)


def append(root, key, generation, policy, verdict, trace, secret=None):
    head = root / "head.json"
    prev = {"count": 0, "tip": ""}
    previous = b""
    if os.path.lexists(head):
        previous = read(head)
        prev = unpack(previous, key.public_key())
    t = encode(trace)
    line = signed(
        dict(
            **verdict,
            v=2,
            generation=generation,
            policy=policy,
            at=time.time_ns(),
            trace=SHA(t),
            seq=prev["count"] + 1,
            previous=prev["tip"],
        ),
        key,
    )
    entry = (
        ("trace.enc", base64.b64encode(seal(t, secret)))
        if secret
        else ("trace.jsonl", t)
    )
    end = signed(
        dict(
            generation=generation,
            policy=policy,
            count=prev["count"] + 1,
            tip=SHA(line),
        ),
        key,
    )
    if secret:
        _stage_append(
            root,
            key,
            generation,
            previous,
            (entry[1], line),
            end,
            starting=verdict.get("kind") == "start",
        )
    for file, record in [entry, ("host-audit.jsonl", line)]:
        _append_line(root / file, record)
    if secret and not previous:
        _sync_directory(root)
    save(head, end)
    if secret:
        _finish_append(root)


def receipt(obj, policy):
    e = obj["evidence"]
    r = obj["receipt"]
    if not (
        obj["e2ee"] is True
        and e["gpu"]["verified"] is True
        and e["gpu"]["devices"] > 0
        and e["tcb"] == e["gateway"]["tcb"] == "UpToDate"
        and r["signing_address"] == e["signer"]
        and r["signature_kind"] == "provider_tee"
        and r["signing_algo"] == "ed25519"
    ):
        raise ValueError("evidence mismatch")
    if policy and (
        e["model"] != policy["model"]
        or not accepts(
            policy,
            dict(
                compose=e["composeHash"],
                gateway=e["gateway"]["composeHash"],
                modelLaunch=e.get("launchHash"),
                gatewayLaunch=e["gateway"].get("launchHash"),
            ),
        )
        or not 0 <= obj["at"] / 1e6 - e["at"] <= policy["ttl"] + 600000
    ):
        raise ValueError("unapproved evidence")
    text = r["text"]
    if text != f"{e['model']}:{obj['req']}:{obj['resp']}":
        raise ValueError("receipt mismatch")
    sig = r["signature"]
    Ed25519PublicKey.from_public_bytes(bytes.fromhex(e["signer"])).verify(
        bytes.fromhex(sig) if len(sig) == 128 else base64.b64decode(sig, validate=True),
        text.encode(),
    )


def policy_digests(policy, rules):
    # Before the default changed to 500, the same verified measurements and
    # model were recorded with a 100-request budget. Accept just that variant.
    accepted = {policy}
    if rules and rules.get("requests") == 500 and policy == SHA(encode(rules)):
        accepted.add(SHA(encode(dict(rules, requests=100))))
    return accepted


def verification_rules(policy, rules, retired):
    if event_kind(rules):
        if retired:
            raise ValueError("unexpected host policy history")
        return {policy: rules}
    allowed = {digest: rules for digest in policy_digests(policy, rules)}
    for prior in retired:
        if (
            not rules
            or policy != SHA(encode(rules))
            or rules.get("profile") != "locked-v2"
            or prior.get("profile") != "locked-v2"
            or (
                prior["model"] != rules["model"]
                and (prior["model"], rules["model"]) != (LEGACY_NEAR, DEFAULT_NEAR)
            )
            or not (rules.get("deployments") or follows(rules))
            or not (prior.get("deployments") or follows(prior))
        ):
            raise ValueError("wrong NEAR policy history")
        for digest in policy_digests(SHA(encode(prior)), prior):
            allowed[digest] = prior
    return allowed


def check(
    audit,
    trace,
    head,
    key,
    generation,
    policy,
    locked=True,
    rules=None,
    *,
    retired=(),
    allow_retention=False,
):
    host_kind = event_kind(rules)
    if host_kind and (locked or policy != SHA(encode(rules))):
        raise ValueError("This backend has no NEAR provider signature")
    allowed = verification_rules(policy, rules, retired)
    end = unpack(head, key)
    lines = audit.splitlines()
    offset = 0
    if isinstance(trace, TraceRecords):
        offset = retained_offset(trace.root, key, generation, lines)
        if offset and (locked or not allow_retention):
            raise ValueError("Full evidence unavailable after explicit trace pruning")
        traces = trace.records(offset)
    else:
        traces = (
            line.removesuffix(b"\n").removesuffix(b"\r") for line in io.BytesIO(trace)
        )
    if not lines or len(lines) != end["count"]:
        raise ValueError("incomplete audit or trace")
    tip = ""
    ids = set()
    pending = {}
    failures = 0
    for i, line in enumerate(lines, 1):
        obj = unpack(line, key)
        digest = obj["trace"]
        if i > offset:
            t = next(traces, None)
            if not t or len(t) > _MAX_ENTRY:
                raise ValueError("incomplete audit or trace")
            digest = SHA(t)
        if (
            obj["seq"],
            obj["previous"],
            obj["generation"],
            obj["trace"],
        ) != (i, tip, generation, digest) or obj["policy"] not in allowed:
            raise ValueError("chain or trace mismatch")
        tip = SHA(line)
        ident = obj["attempt"]
        if obj["kind"] == "start":
            if ident in pending:
                raise ValueError("duplicate attempt")
            pending[ident] = obj["policy"]
        else:
            if ident not in pending or pending[ident] != obj["policy"]:
                raise ValueError("unexpected completion")
            del pending[ident]
            if obj["kind"] in ("local", "remote"):
                if obj["kind"] != host_kind or obj["id"] != ident or ident in ids:
                    raise ValueError("Invalid host completion")
                ids.add(ident)
            elif obj["kind"] == "provider_tee":
                if host_kind:
                    raise ValueError("Unexpected provider record")
                receipt(obj, allowed[obj["policy"]])
                if not obj["id"] or obj["id"] in ids:
                    raise ValueError("duplicate completion")
                ids.add(obj["id"])
            else:
                failures += 1
    if next(traces, None) is not None:
        raise ValueError("incomplete audit or trace")
    # Each record's policy was checked above. A pre-upgrade head must
    # match its own last signed record, even before the first new call.
    if (tip, generation, obj["policy"]) != (
        end["tip"],
        end["generation"],
        end["policy"],
    ):
        raise ValueError("wrong chain tip")
    if locked and (failures or pending or not ids):
        raise ValueError("failed, incomplete or empty locked history")
    return dict(
        records=len(lines),
        **({"pruned_records": offset} if offset else {}),
        verified=0 if host_kind else len(ids),
        **({host_kind: len(ids)} if host_kind else {}),
        failed=failures,
        incomplete=len(pending),
        tip=tip,
    )


def _hex(value, length):
    if (
        not isinstance(value, str)
        or len(value) != length
        or not re.fullmatch("[0-9a-f]+", value)
    ):
        raise ValueError("invalid receipt identifier")
    return value


def _integer(value, maximum=2**63 - 1):
    if type(value) is not int or not 0 < value <= maximum:
        raise ValueError("invalid receipt counter")
    return value


def _context(generation, policy, run_id, rules):
    if not rules or policy != SHA(encode(rules)):
        raise ValueError("wrong receipt policy")
    return dict(
        v=3,
        retention="receipts",
        generation=generation,
        policy=policy,
        run_id=_hex(run_id, 32),
    )


def receipt_event(kind, attempt, at, rules, tag=None, evidence=None, provider=None):
    """Rebuild the permitted signed fields, including nested provider data."""
    obj = dict(kind=kind, attempt=_hex(attempt, 32), at=_integer(at))
    if kind in ("start", "failed", "quota", "quota_pause"):
        return obj
    if kind != "provider_tee":
        raise ValueError("unknown receipt event")
    try:
        if any(k in provider for k in ("error_code", "error", "message")):
            raise ValueError("provider rejected")
        gpu = evidence["gpu"]
        gateway = evidence["gateway"]
        signer = _hex(evidence["signer"].lower(), 64)
        model = evidence["model"]
        if not isinstance(model, str) or not 0 < len(model) <= 256:
            raise ValueError("invalid receipt model")
        ev = dict(
            model=model,
            signer=signer,
            at=_integer(evidence["at"]),
            composeHash=evidence["composeHash"],
            tcb=evidence["tcb"],
            gpu=dict(verified=gpu["verified"], devices=_integer(gpu["devices"], 65536)),
            gateway=dict(tcb=gateway["tcb"], composeHash=gateway["composeHash"]),
        )
        if "deployments" in rules or follows(rules):
            ev["launchHash"] = _hex(evidence["launchHash"], 64)
            ev["gateway"]["launchHash"] = _hex(gateway["launchHash"], 64)
        text = provider["text"]
        if len(text) > 386:
            raise ValueError("oversized receipt text")
        _, req, resp = text.rsplit(":", 2)
        sig = provider["signature"]
        if len(sig) == 88:
            sig = base64.b64decode(sig, validate=True).hex()
        proof = dict(
            signature_kind=provider["signature_kind"],
            signing_address=provider["signing_address"].lower(),
            signing_algo=provider["signing_algo"],
            text=text,
            signature=_hex(sig.lower(), 128),
        )
        obj.update(
            tag=_hex(tag, 64),
            e2ee=True,
            req=_hex(req, 64),
            resp=_hex(resp, 64),
            evidence=ev,
            receipt=proof,
        )
        receipt(obj, rules)
    except (AttributeError, KeyError, TypeError, InvalidSignature) as exc:
        raise ValueError("invalid provider receipt") from exc
    return obj


def _unpack_receipt(raw, public):
    # Reject duplicate keys and bytes outside the signed canonical representation.
    obj = json.loads(raw)
    if (
        not isinstance(obj, dict)
        or not isinstance(obj.get("sig"), str)
        or encode(obj) != raw
    ):
        raise ValueError("invalid receipt encoding")
    return unpack(raw, public)


def _receipt_head(root, public, context):
    raw = read(root / "head.json", 4096)
    obj = _unpack_receipt(raw, public)
    count, tip = _integer(obj["count"]), _hex(obj["tip"], 64)
    if encode(obj) != encode(dict(**context, count=count, tip=tip)):
        raise ValueError("wrong receipt head")
    return count, tip


def append_receipt(
    root,
    key,
    generation,
    policy,
    run_id,
    attempt,
    kind,
    rules,
    *,
    tag=None,
    evidence=None,
    provider=None,
):
    context = _context(generation, policy, run_id, rules)
    event = receipt_event(kind, attempt, time.time_ns(), rules, tag, evidence, provider)
    head = root / "head.json"
    count, tip = (
        _receipt_head(root, key.public_key(), context) if head.exists() else (0, "")
    )
    line = signed(dict(**context, seq=count + 1, previous=tip, **event), key)
    _append_line(root / "receipts.jsonl", line)
    save(head, signed(dict(**context, count=count + 1, tip=SHA(line)), key))


def check_receipts(
    root, key, generation, policy, run_id, rules, locked=True, *, retired=()
):
    """Verify one run's signed decisions. No trace or trace decryption key is involved."""
    context = _context(generation, policy, run_id, rules)
    previous = _unpack_receipt(read(root / "head.json", 4096), key)["policy"]
    allowed = verification_rules(policy, rules, retired)
    if previous not in allowed:
        raise ValueError("wrong receipt policy")
    rules = allowed[previous]
    context["policy"] = previous
    count, expected = _receipt_head(root, key, context)
    data = read(root / "receipts.jsonl")
    lines = data.removesuffix(b"\n").split(b"\n")
    if len(lines) != count or not data.endswith(b"\n"):
        raise ValueError("incomplete receipt chain")
    tip = ""
    pending = set()
    seen = set()
    tags = set()
    failures = 0
    for i, line in enumerate(lines, 1):
        obj = _unpack_receipt(line, key)
        kind, attempt = obj["kind"], obj["attempt"]
        event = receipt_event(
            kind,
            attempt,
            obj["at"],
            rules,
            obj.get("tag"),
            obj.get("evidence"),
            obj.get("receipt"),
        )
        if encode(obj) != encode(dict(**context, seq=i, previous=tip, **event)):
            raise ValueError("receipt chain mismatch")
        tip = SHA(line)
        if kind in ("start", "quota", "quota_pause"):
            if attempt in seen:
                raise ValueError("duplicate attempt")
            seen.add(attempt)
            if kind == "start":
                pending.add(attempt)
            elif kind == "quota":
                failures += 1
        else:
            if attempt not in pending:
                raise ValueError("unexpected completion")
            pending.remove(attempt)
            if kind == "failed":
                failures += 1
            elif event["tag"] in tags:
                raise ValueError("duplicate completion")
            else:
                tags.add(event["tag"])
    if tip != expected:
        raise ValueError("wrong receipt tip")
    if locked and (failures or pending or not tags):
        raise ValueError("failed, incomplete or empty locked history")
    return dict(
        retention="receipts",
        run_id=run_id,
        records=count,
        verified=len(tags),
        failed=failures,
        incomplete=len(pending),
        tip=tip,
    )
