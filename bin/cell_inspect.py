"""Read-only, bounded operator status. Never serialize the gateway configuration."""

import contextlib
import contextvars
import fcntl
import os
import re
import cell_assurance
from cell_billing import USD
import json
import threading
import socket
import shutil
import sys
import subprocess
import time
from cell_providers import KDS_DELAYS, ProviderError

# Aligned with the inference worker exit codes. Discovery has separate codes.
EXIT = {
    30: "policy",
    31: "provider",
    32: "verification",
    33: "timeout",
    34: "rate_limit",
    35: "provider_auth",
    36: "transport",
    37: "attestation",
    38: "quote_format",
    39: "attestation_collateral",
    91: "deployment_unapproved",
    92: "gateway_changed",
    93: "route_changed",
    94: "receipt_unavailable",
    96: "provider_rejected",
    97: "provider_server",
    98: "provider_interrupted",
    99: "request_too_large",
    100: "response_too_large",
    101: "stream_incomplete",
    102: "response_format",
    103: "response_decryption",
    104: "receipt_format",
    105: "receipt_signer",
    106: "receipt_coverage",
    107: "receipt_signature",
    108: "provider_abort",
    109: "response_reset",
    110: "response_closed",
    111: "attestation_unavailable",
}
AUDIT_ERRORS = ("audit_capacity", "audit_entry")
CATEGORIES = (
    *EXIT.values(),
    "attestation_rate_limit",
    "storage",
    "internal",
    *AUDIT_ERRORS,
)


def retry_delay(exc):
    if isinstance(exc, ProviderError):
        return KDS_DELAYS.get(exc.code, 0)
    if isinstance(exc, subprocess.CalledProcessError):
        return KDS_DELAYS.get(exc.returncode, 0)
    return 0


def category(exc, stage):
    if stage == "storage":
        return "storage"
    if retry_delay(exc):
        return "attestation_rate_limit"
    if isinstance(exc, ProviderError):
        return EXIT.get(exc.code, "provider")
    if isinstance(exc, (TimeoutError, subprocess.TimeoutExpired)):
        return "timeout"
    if isinstance(exc, subprocess.CalledProcessError):
        return EXIT.get(exc.returncode, "internal")
    if isinstance(exc, OSError):
        return "storage" if stage != "worker" else "internal"
    if stage == "verification":
        return "verification"
    if isinstance(exc, ValueError) and stage == "policy":
        return "policy"
    return "internal"


def snapshot(g, config):
    failed = sum(g.failures.values())
    last = g.last_evidence
    age = None if last is None else int(time.time() * 1000) - last
    ttl = (config.get("policy") or {}).get("ttl", 0)
    rotation = {}
    rules = config.get("policy") or {}
    if cell_assurance.follows(rules):
        rotation["rotation"] = dict(
            model=rules["model"],
            current=g.current,
            changes=g.changes,
            changed=g.current is not None
            and g.current not in rules.get("deployments", []),
        )
    return dict(
        **rotation,
        telemetry=g.telemetry(),
        **({"mount_count": config["mount_count"]} if config.get("mount_count") else {}),
        mode=config.get("mode", "unknown"),
        retention=config["retention"],
        save_out=config.get("save_out", False),
        preflight=g.preflight,
        relay=dict(
            request_bytes=g.request_bytes,
            response_bytes=g.response_bytes,
            broker_denials=g.broker_denials,
        ),
        used=g.calls,
        limit=g.limit,
        ceiling=g.ceiling,
        successful=g.successful,
        failed=failed,
        in_flight=g.calls - failed - g.successful,
        refusals=g.refusals,
        retry_after=g.retry_after(),
        renewal=g.renewal,
        failures=dict(g.failures),
        last_failure=g.last_failure,
        evidence=(
            config["policy"]["provider"]
            if (config.get("policy") or {}).get("profile") == "remote-v1"
            else (
                "local"
                if (config.get("policy") or {}).get("profile") == "local-v1"
                else (
                    "none"
                    if age is None
                    else ("fresh" if 0 <= age < ttl else "expired")
                )
            )
        ),
    )


def validate_telemetry(t):
    def numeric(obj, keys):
        if any(type(obj[k]) is not int or not 0 <= obj[k] <= 10**26 for k in keys):
            raise ValueError("Invalid meter counters")

    timing = {
        "elapsed_ms",
        "last_ms",
        "median_ms",
        "queue_ms",
        "queued",
        "queue_timeouts",
        "cooldown",
        "paused_calls",
    }
    if (
        not isinstance(t, dict)
        or set(t) != timing | {"stage", "usage"}
        or t["stage"]
        not in (
            "idle",
            "storage",
            "policy",
            "worker",
            "verification",
            "attestation",
            "generation",
            "receipt",
        )
    ):
        raise ValueError("Invalid request progress")
    numeric(t, timing)
    usage = t["usage"]
    basic = {"prompt", "completion", "cached", "last_prompt", "unknown"}
    costs = {"estimated", "uncertain", "reserved", "limit", "refusals"}
    if not isinstance(usage, dict) or set(usage) not in (
        basic,
        basic | costs | {"blocked", "shared"},
    ):
        raise ValueError("Invalid usage report")
    numeric(usage, basic)
    if usage["cached"] > usage["prompt"] or usage["last_prompt"] > usage["prompt"]:
        raise ValueError("Invalid prompt total")
    if "estimated" in usage:
        numeric(usage, costs)
        if type(usage["shared"]) is not bool or usage["blocked"] not in (
            None,
            "session",
            "month",
            "day",
            "unavailable",
            "overrun",
        ):
            raise ValueError("Invalid spending report")


def validate_status(status):
    # Accept only complete historical category sets.
    if isinstance(status, dict) and isinstance(status.get("failures"), dict):
        groups = (
            (EXIT[111],),
            tuple(EXIT[n] for n in range(108, 111)),
            AUDIT_ERRORS,
            tuple(EXIT[n] for n in range(101, 108)),
            tuple(EXIT[n] for n in range(96, 101)),
            tuple(EXIT[n] for n in (92, 93, 94)),
        )
        for new in groups:
            if (
                not set(new).isdisjoint(status["failures"])
                or status.get("last_failure") in new
                or status.get("renewal") in new
            ):
                break
            status = dict(
                status, failures={**status["failures"], **dict.fromkeys(new, 0)}
            )
    if isinstance(status, dict) and "renewal" not in status:
        added = {"deployment_unapproved"}
        if "retry_after" not in status:
            added.update(
                ("quote_format", "attestation_collateral", "attestation_rate_limit")
            )
        old = status.get("failures")
        if (
            isinstance(old, dict)
            and set(old) == set(CATEGORIES) - added
            and status.get("last_failure") in (None, *old)
        ):
            status = dict(
                status,
                renewal="idle",
                retry_after=status.get("retry_after", 0),
                failures={**old, **dict.fromkeys(added, 0)},
            )
    counts = {
        "used",
        "limit",
        "ceiling",
        "successful",
        "failed",
        "in_flight",
        "refusals",
        "retry_after",
    }
    flags = {"save_out", "preflight"}
    if isinstance(status, dict) and "library" in status:
        flags.add("library")
    enums = {
        "mode": ("incognito", "resume", "fresh", "probe", "unknown"),
        "retention": ("full", "receipts", "memory"),
        "last_failure": (None, *CATEGORIES),
        "renewal": ("idle", "scheduled", "checking", "ready", *CATEGORIES),
        "evidence": (
            "none",
            "fresh",
            "expired",
            "local",
            "anthropic",
            "openai",
            "tinfoil",
            "openrouter",
            "compatible",
        ),
    }
    extra = set()
    if isinstance(status, dict) and "telemetry" in status:
        validate_telemetry(status["telemetry"])
        extra.add("telemetry")
    if isinstance(status, dict) and "mount_count" in status:
        if (
            type(status["mount_count"]) is not int
            or status["mount_count"] <= 0
            or "library" in status
        ):
            raise ValueError("invalid mount count")
        extra.add("mount_count")
    # Older running gateways have no counters. Do not synthesize zeroes.
    if isinstance(status, dict) and "relay" in status:
        relay = status["relay"]
        if (
            not isinstance(relay, dict)
            or set(relay) != {"request_bytes", "response_bytes", "broker_denials"}
            or any(
                type(value) is not int or not 0 <= value < 2**64
                for name, value in relay.items()
                if name != "broker_denials" or value is not None
            )
        ):
            raise ValueError("invalid relay counters")
        extra.add("relay")
    if isinstance(status, dict) and "rotation" in status:
        r = status["rotation"]
        if (
            not isinstance(r, dict)
            or set(r) != {"model", "current", "changes", "changed"}
            or r["model"] not in cell_assurance.NEAR_ALIASES.values()
            or type(r["changes"]) is not int
            or r["changes"] < 0
            or type(r["changed"]) is not bool
        ):
            raise ValueError("invalid deployment status")
        if r["current"] is not None:
            cell_assurance.deployment(r["current"])
        extra.add("rotation")
    if (
        not isinstance(status, dict)
        or set(status) != counts | flags | set(enums) | {"failures"} | extra
        or any(type(status[k]) is not bool for k in flags)
        or any(status[k] not in allowed for k, allowed in enums.items())
        or not isinstance(status["failures"], dict)
        or set(status["failures"]) != set(CATEGORIES)
        or any(
            type(n) is not int or n < 0
            for n in [*(status[k] for k in counts), *status["failures"].values()]
        )
        or status["retry_after"] > max(KDS_DELAYS.values())
        or status["failed"] != sum(status["failures"].values())
        or status["used"]
        != status["successful"] + status["failed"] + status["in_flight"]
        or not status["used"] <= status["limit"] <= status["ceiling"]
        or (
            status["last_failure"] is not None
            and not status["failures"][status["last_failure"]]
        )
    ):
        raise ValueError("invalid inspection reply")
    return status


def read_status(path):
    with socket.socket(socket.AF_UNIX) as conn:
        conn.settimeout(3)
        try:
            conn.connect(str(path))
        except (FileNotFoundError, ConnectionRefusedError):
            return None
        conn.sendall(b"inspect\n")
        with conn.makefile("rb") as stream:
            raw = stream.readline(4097)
    if len(raw) > 4096 or not raw.endswith(b"\n"):
        raise ValueError("invalid inspection reply")
    status = json.loads(raw)
    if "error" in status:
        raise ValueError(
            "gateway does not support inspection. Reopen the cell after updating"
        )
    return validate_status(status)


@contextlib.contextmanager
def batch_progress(path, stream, *, interval=20):
    """Read only the same validated host counters as cell inspect."""
    done = threading.Event()
    start = time.monotonic()

    def monitor():
        while not done.wait(interval):
            try:
                status = read_status(path)
            except (OSError, ValueError):
                status = None
            elapsed = int(time.monotonic() - start)
            if status is None:
                summary = "gateway status unavailable"
            else:
                summary = (
                    f"{status['used']} of {status['limit']} requests used · "
                    f"{status['successful']} completed · {status['in_flight']} in progress · "
                    f"{status['failed']} failed"
                )
                if "telemetry" in status:
                    summary += " · " + activity(status["telemetry"])
            if done.is_set():
                return
            try:
                print(
                    f"Batch running · {elapsed}s · {summary}", file=stream, flush=True
                )
            except OSError:
                return

    thread = threading.Thread(target=monitor, daemon=True)
    thread.start()
    try:
        yield
    finally:
        done.set()
        thread.join()


def activity(t):
    phase = (
        f"retry in {t['cooldown']}s"
        if t["cooldown"]
        else (
            "idle"
            if t["stage"] == "idle"
            else f"{t['stage']} {t['elapsed_ms'] // 1000}s"
        )
    )
    u = t["usage"]
    if "estimated" in u:
        if u["blocked"]:
            return f"budget paused ({u['blocked']})"
        phase += f" · est. ${u['estimated'] / USD:.4f}"
        if u["uncertain"]:
            phase += f" + ${u['uncertain'] / USD:.4f} uncertain"
    return phase


def guidance(data, name, *, exiting=False):
    """Operator-only advice. Never interpolate provider or guest strings."""
    if not data:
        return ""
    t = data.get("telemetry", {})
    block = t.get("usage", {}).get("blocked")
    if block:
        return {
            "day": "Daily cell budget would be exceeded.",
            "month": "Monthly shared credential budget would be exceeded.",
            "session": "Insufficient session budget to reserve the next request.",
            "unavailable": "Spending ledger unavailable. Paid inference paused.",
            "overrun": "Usage exceeded the configured token ceiling. Review billing.json before restarting.",
        }[block]
    if data.get("limit") and data.get("used", 0) >= data["limit"]:
        if exiting:
            if data.get("refusals"):
                return "Request quota exhausted. The next session gets a new allowance."
        elif data.get("ceiling", data["limit"] + 1) <= data["limit"]:
            return (
                "Request quota reached the session ceiling. Exit normally to save work."
            )
        else:
            return (
                f"Quota reached. Review cell system quota {name} before increasing it."
            )
    if t.get("cooldown") and not exiting:
        return f"Provider requests paused. Retry in {t['cooldown']}s."
    delay = data["retry_after"]
    if delay and data["last_failure"] != "deployment_unapproved":
        if not exiting and data["evidence"] == "fresh":
            return f"AMD KDS rate limited renewal. Existing evidence is still valid. Cooldown {delay}s."
        return f"AMD KDS rate limited hardware verification. Wait {delay}s before retrying."
    if "deployment_unapproved" in (data["last_failure"], data["renewal"]):
        route = " --incognito" if data["mode"] == "incognito" else ""
        pause = f" Recheck in {delay}s." if delay else ""
        return (
            f"An unapproved deployment was observed. Review with cell model trust {name}{route} --live"
            + pause
        )
    failure = data["last_failure"]
    if not failure and data["renewal"] in CATEGORIES:
        failure = data["renewal"]
    if failure == "attestation_rate_limit":
        return "Hardware verification was rate limited. Check provider status before retrying."
    if failure == "attestation_unavailable":
        if not exiting and data["evidence"] == "fresh":
            return "Verification service temporarily unavailable. Current evidence is still valid."
        return "Verification service temporarily unavailable. Retry when it recovers. Keep the current approvals."
    if failure == "attestation_collateral":
        return "Hardware verification data was unavailable. Wait before retrying. Keep the current approvals."
    if failure == "quote_format":
        return "The verifier could not read the hardware quote. Check for a Cell update before retrying."
    if failure == "attestation":
        return (
            "NEAR hardware verification failed. Changing approvals will not fix this."
        )
    return {
        "route_changed": "The route changed or rejected the request. Retry once for fresh verification.",
        "gateway_changed": "The gateway TLS key changed. Fresh verification is required.",
        "receipt_unavailable": "Could not retrieve the completion receipt. The request may have been billed.",
        "verification": "The response could not be verified. No response was released.",
        "stream_incomplete": "The encrypted stream ended without both completion markers. The request may have been billed.",
        "response_format": "The response format, event count or completion ID was invalid. No reply released.",
        "response_decryption": "An encrypted frame failed authentication or decoding. No reply released.",
        "receipt_format": "The receipt was missing required fields or was malformed. No reply released.",
        "receipt_signer": "The receipt did not match the attested signer. The next request requires fresh evidence.",
        "receipt_coverage": "The receipt did not cover the exact request and response bytes. No reply released.",
        "receipt_signature": "The receipt signature was invalid. No reply released.",
        "provider_auth": "The provider rejected authorization. Check the credential and account.",
        "policy": "A request or response was blocked by local policy.",
        "rate_limit": "The provider rate limited this session. Wait before retrying.",
        "timeout": "The model request timed out. It may have been billed.",
        "transport": "The connection failed. Check connectivity before retrying.",
        "provider": "Inference failed without a more specific provider diagnosis.",
        "provider_rejected": "The provider rejected the request. Check the model and request options.",
        "provider_server": "The provider returned a server error. Wait before retrying.",
        "provider_abort": "Provider aborted the encrypted response. No reply released. Check usage before retrying.",
        "response_reset": "Connection reset while receiving the response. No reply released. Check usage before retrying.",
        "response_closed": "Response stream closed prematurely. No reply released. Check usage before retrying.",
        "provider_interrupted": "The response ended early. The request may have been billed.",
        "request_too_large": "The provider rejected the request size. Shorten the context or start a fresh chat.",
        "response_too_large": "The response exceeded the size limit. Ask for a shorter answer.",
        "audit_capacity": f"Exit and reopen {name} to seal a full trace. If the signed audit is full, start a separate cell.",
        "audit_entry": "One evidence record exceeded 16 MiB. Shorten the context or request a shorter answer. The request may have been billed.",
        "storage": "Could not record the request. Check free space and run cell system doctor.",
        "internal": "The inference worker failed. Check cell system doctor before restarting.",
    }.get(failure, "")


def rotation_notice(data):
    r = (data or {}).get("rotation")
    if not r or not r["current"] or not (r["changed"] or r["changes"]):
        return ""
    row = r["current"]
    return (
        f"NEAR automatic acceptance · {r['model']} · {r['changes']} changes during this session\n"
        + "  ".join(f"{k} {row[k][:12]}" for k in cell_assurance.FIELDS)
    )


def report(
    name,
    vm,
    path,
    as_json,
    *,
    workbench=None,
    workbench_version=None,
    workbench_family="purple",
    cell_version=None,
    standby=None,
    resources=None,
    resize_pending=False,
    progress_state=None,
):
    data = read_status(path)
    running = vm in ("Running", "Disposable Running")
    progress_state = dict(progress_state or {})
    version = progress_state.pop("guest_version", None)
    if standby and standby["phase"] == "ready":
        version = standby.get("guest_version")
    if not running or not valid_version(version):
        version = None
    if not running or standby:
        progress_state.pop("network", None)
    network = progress_state.get("network")
    if network:
        network["guest_checks"] = "passed" if version else "unknown"
    if as_json:
        result = dict(cell=name, vm=vm, gateway=data, **progress_state)
        result["guest_version"] = version
        result["guest_modules_locked"] = True if version else None
        if resources:
            result.update(resources=resources, resize_pending=resize_pending)
        if standby:
            result["standby"] = standby
        if cell_version:
            result["cell_version"] = cell_version
        if workbench:
            result["workbench"] = "sha256:" + workbench
            result["workbench_family"] = workbench_family
            result["workbench_version"] = workbench_version
        print(json.dumps(result))
        return
    print(f"{name}  ·  VM {vm}")
    if cell_version:
        print(f"Installed Cell launcher {cell_version}")
    if version:
        print(f"Guest runtime {version}  ·  kernel modules locked at startup")
        if cell_version and version != cell_version:
            print("Versions differ. Exit and reopen to use the installed runtime.")
    elif running:
        print(
            "Guest runtime unknown. No version or module lock confirmed for this boot."
        )
    if resources:
        print(
            f"Configured  {resources['cpus']} CPUs  {resources['memory']} GiB RAM  {resources['disk']} GiB disk  {resources['scratch']} GiB scratch"
        )
    if resize_pending:
        print(f"Resize incomplete. Retry cell config set {name}.")
    if workbench:
        label = (
            f"{workbench_family.title()} {workbench_version}"
            if workbench_version
            else "Workbench pilot"
        )
        print(f"{label} pinned to sha256:{workbench}")
    if progress_state:
        for line in progress_lines(progress_state):
            print(line)
    if network:
        print(f"Network  {network['profile']}  ·  worker policy  private loopback")
        print("  Services started  " + (", ".join(network["services"]) or "none"))
        print("  Local text preview  " + ("active" if network["preview"] else "off"))
        if reads := network.get("reads"):
            print("  HTTPS read channel  " + reads["state"])
            for op, row in reads["operations"].items():
                elapsed = (
                    str(row["last_ms"]) + "ms" if row["last_ms"] else "unavailable"
                )
                print(
                    f"  Live read {op}  {row['requests']}/{row['limit']} requests  {row['bytes']} response bytes  Last {elapsed}  Failed {row['failed']}  Denied {row['denied']}"
                    + ("  In progress" if row["in_progress"] else "")
                )
            print(f"  Unknown read denials  {reads['unknown_denials']}")
            if trace := reads.get("trace"):
                print(
                    f"  Recent broker decisions  {len(trace['events'])} retained, {trace['overwritten']} overwritten"
                )
                for event in trace["events"]:
                    print(
                        f"    +{event['at_s']}s  {event['operation'] or 'unknown'}  {event['outcome']}  {event['elapsed_ms']}ms"
                    )
        print("  Guest startup checks  " + network["guest_checks"])
        print(
            "  Host enforcement untested in this session. Run cell test network "
            + name
            + " after exit."
        )
    if standby and data is None:
        phase = standby["phase"]
        if phase == "ready":
            print(
                f"Standby ready for {standby['seconds_left']}s. Run cell run {name} or cell stop {name}."
            )
        elif phase == "preparing":
            print("Preparing a clean VM for the next run.")
        elif phase == "invalid":
            print("Standby record invalid. VM handoff blocked.")
        elif phase == "expired":
            print("Standby expired. The next run will start cold.")
        else:
            print(
                f"Background preparation failed. Run cell system warm {name} for details."
            )
        return
    if data is None:
        if not progress_state or progress_state.get("phase") == "In session":
            print("No live gateway status. No historical session data was read.")
        return
    local = data["evidence"] == "local"
    near = data["evidence"] in ("none", "fresh", "expired")
    backend = "Local Qwen" if local else "NEAR" if near else data["evidence"]
    print(f"Session  {data['mode']}  ·  {backend}")
    print("Startup checks")
    count = data.get("mount_count", int(data.get("library", False)))
    share = (
        f"{count} read-only host mount{'s' if count != 1 else ''}"
        if count
        else "Host mounts absent"
    )
    print(f"  {share}, guest firewall and RAM policy checked")
    if data["mode"] == "probe":
        print(
            "  Two synthetic inference requests. No command worker or workspace input."
        )
    else:
        print(
            "  Workspace tmpfs, restricted privileges, isolated command worker  "
            + ("passed" if data["preflight"] else "awaiting guest confirmation")
        )
    if not network:
        print("  Host network enforcement requires a separate cell test network run")
    if "relay" in data:
        relay = data["relay"]
        print(
            f"  Relay payload bytes  {relay['request_bytes']} in"
            f"    {relay['response_bytes']} out"
        )
        denied = relay["broker_denials"]
        if denied is not None:
            print("  Hosted requests use application-level broker rules")
        print(f"  Broker denials  {denied if denied is not None else 'unavailable'}")
    else:
        print("  Relay counters  unknown")
    print("Live inference")
    print(f"  Requests  {data['used']} / {data['limit']}    Ceiling  {data['ceiling']}")
    print(
        f"  {'Completed' if not near else 'Verified'}  {data['successful']}    Failed  {data['failed']}    In progress  {data['in_flight']}"
    )
    print(
        (
            "  Host trust only"
            if local
            else (
                "  SDK attestation"
                if backend == "tinfoil"
                else (
                    "  Provider trust"
                    if not near
                    else f"  Last verified attestation  {data['evidence']}"
                )
            )
        )
        + f"    Quota refusals  {data['refusals']}"
    )
    if "telemetry" in data:
        print_telemetry(data["telemetry"])
    if near and data["renewal"] != "idle":
        print(f"  Attestation renewal  {data['renewal']}")
    if "rotation" in data:
        r = data["rotation"]
        print(f"  Automatic NEAR rotation  {r['model']}    Changes  {r['changes']}")
        if r["current"]:
            print(
                "  Accepted new measurements"
                if r["changed"]
                else "  Baseline measurements"
            )
            for field in cell_assurance.FIELDS:
                print(f"    {field}  {r['current'][field]}")
    if data["failed"]:
        print("  Last failure  " + (data["last_failure"] or "recovered"))
        print("  " + "    ".join(f"{k}  {v}" for k, v in data["failures"].items() if v))
    if hint := guidance(data, name):
        print("  " + hint)
    print("Configured retention")
    if data["retention"] == "full":
        print("  Encrypted traces, workspace checkpoints and outbox")
    else:
        print("  No saved chat or work files, RAM outbox")
        print(
            "  Receipts  "
            + ("on" if data["retention"] == "receipts" else "off")
            + "    Encrypted outbox export  "
            + ("on" if data["save_out"] else "off")
        )


def print_telemetry_exit(t, stream):
    u = t["usage"]
    details = f"{u['prompt']:,} input and {u['completion']:,} output tokens reported."
    if "estimated" in u:
        details += f" Estimated ${u['estimated'] / USD:.6f}."
    if u["unknown"]:
        details += f" Missing usage for {u['unknown']} attempts."
    if u.get("uncertain"):
        details += f" Held ${u['uncertain'] / USD:.6f}."
    if t["stage"] != "idle":
        details += " A request was still active."
    print(details, file=stream)


def print_telemetry(t):
    u = t["usage"]
    print(
        f"  Request  {t['stage']}  {t['elapsed_ms'] / 1000:.1f}s    Queued  {t['queued']}    Last wait  {t['queue_ms']}ms"
    )
    print(
        f"  Last turn  {t['last_ms'] / 1000:.1f}s    Median  {t['median_ms'] / 1000:.1f}s    Queue timeouts  {t['queue_timeouts']}"
    )
    print(
        f"  Reported tokens  {u['prompt']:,} input  {u['cached']:,} cached  {u['completion']:,} output"
    )
    print(
        f"  Last prompt  {u['last_prompt']:,} tokens    Missing usage  {u['unknown']}"
    )
    if "estimated" in u:
        cap = f" / ${u['limit'] / USD:.6f}" if u["limit"] else ""
        print(
            f"  Estimated  ${u['estimated'] / USD:.6f}{cap}    Uncertain  ${u['uncertain'] / USD:.6f}    Reserved  ${u['reserved'] / USD:.6f}"
        )
        print(
            f"  Budget refusals  {u['refusals']}    Shared ledger  {'on' if u['shared'] else 'off'}"
        )
    else:
        print("  Cost tracking off")


def dashboard(rows, width=120):
    lines = [
        "CELL             IMAGE    VM                   MODE         CPU/RAM    REQUESTS   FAILED    RELAY IN/OUT KiB"
    ]
    if width < 110:
        lines = []
    for row in rows:
        live = row.get("live", {})
        relay = live.get("relay")
        traffic = (
            f"{relay['request_bytes'] // 1024}/{relay['response_bytes'] // 1024}"
            if relay
            else "-"
        )
        standby = row.get("standby")
        mode = live.get("mode", "-")
        if standby:
            mode = (
                f"warm {standby['seconds_left']}s"
                if standby["phase"] == "ready"
                else standby["phase"]
            )
        if row.get("resize_pending"):
            mode = "resize"
        if row.get("error"):
            mode = "unavailable"
        limits = row.get("resources")
        size = f"{limits['cpus']}/{limits['memory']}GiB" if limits else "-"
        usage = f"{live['used']}/{live['limit']}" if live else "-"
        if width < 110:
            lines.append(
                f"{row['name']}  {row.get('image', '-')}  {row.get('vm', '-')}  {mode}"
            )
            lines.append(
                f"  {size}  Requests {usage}  Failed {live.get('failed', '-')}"
            )
            if relay:
                lines.append(f"  Relay {traffic} KiB in/out")
            if "telemetry" in live:
                lines.append("  " + activity(live["telemetry"]))
            lines.extend("  " + line for line in progress_lines(row))
            continue
        lines.append(
            f"{row['name']:<16} {row.get('image', '-'):<8} {row.get('vm', '-'):<20} {mode:<12} {size:<10} {usage:<10} {live.get('failed', '-')!s:<9} {traffic}"
        )
        if "telemetry" in live:
            lines.append("  " + activity(live["telemetry"]))
        lines.extend("  " + line for line in progress_lines(row))
    if not rows:
        lines.append("No cells yet. Create one with cell new NAME.")
    return lines


def status_command(a, status_rows):
    if not a.watch:
        rows = status_rows()
        width = shutil.get_terminal_size().columns if sys.stdout.isatty() else 120
        print(json.dumps(rows) if a.json else "\n".join(dashboard(rows, width)))
        return
    if not sys.stdout.isatty():
        raise ValueError("Use cell system status --watch in a terminal")
    try:
        print("\033[?1049h", end="", flush=True)
        while True:
            cols, height = shutil.get_terminal_size()
            lines = dashboard(status_rows(), cols)
            if len(lines) >= height:
                lines[max(0, height - 2)] = (
                    "More rows available with cell system status"
                )
            screen = "\n".join(
                line[: max(1, cols - 1)] for line in lines[: max(1, height - 1)]
            )
            print("\033[H\033[2J" + screen, end="", flush=True)
            time.sleep(3)
    except KeyboardInterrupt:
        return
    finally:
        print("\033[?1049l", end="", flush=True)


# A byte range on an empty file in the service lock directory identifies the
# current phase. No session data is written. Kernel locks vanish on crash.
_PHASES = (
    "Preparing",
    "Boot and SSH",
    "Isolation and tool checks",
    "Starting gateway",
    "In session",
    "Cleanup",
    "Checking mounts",
    "Checking workspace",
    "Cloning VM",
    "Staging files",
    "Restoring chats",
    "Offline shell",
    "Offline command",
    "Saving workspace",
    "Checking outbox",
    "Waiting for repair",
    "Starting services",
    "Opening encrypted storage",
)
# Separate range so an autosave update cannot clear the launcher phase.
_SAVE_OFFSET = 32
_SAVES = ("waiting", "current", "work skipped", "outbox skipped", "both skipped")
# One lock per release number, held only by the launcher that checked this
# boot. This works for agentless sessions and keeps the phase file empty.
_GUEST_READY = 63
_PARTS = range(1000)
_VERSION_OFFSETS = (64, 1064, 2064)
_RC_READY = 62
_RC_OFFSET = 3200
# Keep the original summary range for launchers from older releases. The
# reason ranges follow the three version parts and contain no user strings.
_SAVE_REASONS = {"work": 3064, "out": 3128}
SAVE_HINTS = {
    "changed": "Files changed during collection. Pause writes for one check.",
    "unsupported": "Check for links, special files, nested mounts or deeply nested directories.",
    "size_limit": "Size limit reached. Check individual files, total bytes and workspace capacity.",
    "path_limit": "Too many entries. Move generated files to /tmp.",
    "permissions": "Check file read and directory traversal permissions.",
    "name": "Check for long, invalid, reserved or duplicate names.",
    "reserved": "Move hidden files, startup files and reserved names out of the work folder.",
    "executable": "Executable file or content detected. Keep build output in /tmp.",
    "protected": "A file or name triggered the sensitive data check.",
    "disk_full": "Host disk space or disk quota exhausted.",
    "session_changed": "The workspace session changed. Check recovery before resuming.",
    "scan_timeout": "The guest file scan exceeded 5 seconds.",
    "transfer_timeout": "Timed out collecting or validating the files.",
    "validation": "The archive failed validation.",
    "scan": "Could not scan files in the guest.",
    "transfer": "Could not transfer files from the guest.",
    "storage": "Could not save the encrypted checkpoint. Check host storage.",
}
_REASONS = tuple(SAVE_HINTS)
_progress = contextvars.ContextVar("progress", default=None)
_current_phase = contextvars.ContextVar("current_phase", default=None)


def _remember_phase(exc):
    # A finally block can publish Cleanup before the launcher sees the failure.
    label = _current_phase.get()
    if label in _PHASES and not hasattr(exc, "_cell_phase"):
        exc._cell_phase = label


@contextlib.contextmanager
def progress(home, name):
    path = home / "logs" / "locks" / (name + ".phase")
    fd = os.open(path, os.O_CREAT | os.O_WRONLY | os.O_NOFOLLOW | os.O_NONBLOCK, 0o600)
    token = _progress.set(fd)
    phase_token = _current_phase.set(None)
    try:
        phase("Preparing")
        yield
    except Exception as exc:
        _remember_phase(exc)
        raise
    finally:
        _current_phase.reset(phase_token)
        _progress.reset(token)
        os.close(fd)
        path.unlink(missing_ok=True)


def _publish_state(fd, offset, labels, label):
    if fd is None:
        return
    # Progress is advisory. Never delay serving the session or saving a draft.
    with contextlib.suppress(OSError):
        fcntl.lockf(fd, fcntl.LOCK_UN, len(labels), offset)
        if label is not None:
            fcntl.lockf(
                fd, fcntl.LOCK_EX | fcntl.LOCK_NB, 1, offset + labels.index(label)
            )


def phase(label):
    fd = _progress.get()
    if fd is not None:
        if label == "Cleanup" and (exc := sys.exc_info()[1]) is not None:
            _remember_phase(exc)
        _current_phase.set(label)
        _publish_state(fd, 0, _PHASES, label)


def valid_version(value):
    return isinstance(value, str) and bool(
        re.fullmatch(
            r"(?:0|[1-9][0-9]{0,2})(?:\.(?:0|[1-9][0-9]{0,2})){2}(?:-rc\.[1-9][0-9]{0,2})?",
            value,
        )
    )


def checked_guest(version):
    fd = _progress.get()
    if fd is None or not valid_version(version):
        return
    with contextlib.suppress(OSError):
        release, _, rc = version.partition("-rc.")
        for offset, part in zip(_VERSION_OFFSETS, release.split("."), strict=True):
            fcntl.lockf(fd, fcntl.LOCK_EX | fcntl.LOCK_NB, 1, offset + int(part))
        if rc:
            fcntl.lockf(fd, fcntl.LOCK_EX | fcntl.LOCK_NB, 1, _RC_OFFSET + int(rc))
            fcntl.lockf(fd, fcntl.LOCK_EX | fcntl.LOCK_NB, 1, _RC_READY)
        # Publish last. Readers never interpret a partial version as success.
        fcntl.lockf(fd, fcntl.LOCK_EX | fcntl.LOCK_NB, 1, _GUEST_READY)


# The phase file stays empty, including for private runs. Publish only
# validated catalog labels, never URLs, host ports or configuration values.
# Each slot holds a length and up to 31 letters. Four services at most.
_NET_READY = 4200  # follows _RC_OFFSET + 999
_NET_LABELS = "abcdefghijklmnopqrstuvwxyz0123456789-"


@contextlib.contextmanager
def active_network(profile, services, preview):
    fd = _progress.get()
    names = (profile, *services)
    if (
        fd is None
        or len(names) > 5
        or not all(re.fullmatch("[a-z][a-z0-9-]{0,30}", s) for s in names)
    ):
        yield
        return
    try:
        with contextlib.suppress(OSError):

            def mark(offset):
                fcntl.lockf(fd, fcntl.LOCK_EX | fcntl.LOCK_NB, 1, offset)

            for i, name in enumerate(names):
                start = _NET_READY + 64 + i * 1200
                mark(start + len(name))
                for j, letter in enumerate(name):
                    mark(start + 32 + j * len(_NET_LABELS) + _NET_LABELS.index(letter))
            mark(_NET_READY + 1 + len(services))
            if preview:
                mark(_NET_READY + 6)
            mark(_NET_READY)
        yield
    finally:
        with contextlib.suppress(OSError):
            fcntl.lockf(fd, fcntl.LOCK_UN, 6064, _NET_READY)


def _network(fd):
    if not _state(fd, _NET_READY, (True,)):
        return
    count = _state(fd, _NET_READY + 1, range(5))
    if count is None:
        return
    names = []
    for i in range(count + 1):
        start = _NET_READY + 64 + i * 1200
        size = _state(fd, start, range(32))
        if not size:
            return
        letters = [
            _state(fd, start + 32 + j * len(_NET_LABELS), _NET_LABELS)
            for j in range(size)
        ]
        if None in letters:
            return
        names.append("".join(letters))
    preview = bool(_state(fd, _NET_READY + 6, (True,)))
    if _state(fd, _NET_READY, (True,)):
        return dict(
            profile=names[0],
            services=names[1:],
            preview=preview,
            worker_policy="private_loopback",
            host_enforcement="not_tested",
        )


# As with the network labels, publish only bounded counters through advisory
# locks. No data is written to the phase file, even if the launcher is killed.
_READ_START = 11000
_READ_FIELDS = (
    "requests",
    "limit",
    "denied",
    "failed",
    "bytes",
    "max_bytes",
    "last_ms",
    "in_progress",
)
_READ_STATES = ("starting", "open", "closed")
# Keep counters and the optional read history inside one revision. Slots
# contain only approved operation indices, outcomes and relative times.
_RECENT = _READ_START + 4 * 2400 + 128
_DECISIONS = ("allowed", "denied", "failed")
_READ_SPAN = _RECENT - _READ_START + 160 + 16 * 264


@contextlib.contextmanager
def read_counters(broker=None):
    fd = _progress.get()
    revision = 0

    def publish(rows, unknown, state):
        nonlocal revision
        if fd is None:
            return

        def mark(slot):
            fcntl.lockf(fd, fcntl.LOCK_EX | fcntl.LOCK_NB, 1, slot)

        def number(slot, n):
            for i in range(8):
                mark(slot + 16 * i + ((n >> (i * 4)) & 15))

        with contextlib.suppress(OSError):
            fcntl.lockf(fd, fcntl.LOCK_UN, _READ_SPAN, _READ_START)
            revision += 1
            for i, (name, row) in enumerate(rows.items()):
                start = _READ_START + 128 + 2400 * i
                mark(start + len(name))
                for j, c in enumerate(name):
                    mark(start + 32 + j * len(_NET_LABELS) + _NET_LABELS.index(c))
                for j, field in enumerate(_READ_FIELDS):
                    number(start + 1200 + 128 * j, row[field])
            if broker is not None and broker.recent.maxlen:
                mark(_RECENT)
                mark(_RECENT + 1 + len(broker.recent))
                number(_RECENT + 32, broker.overwritten)
                for i, (op, outcome, at, duration) in enumerate(broker.recent):
                    slot = _RECENT + 160 + 264 * i
                    mark(slot + op)
                    mark(slot + 5 + _DECISIONS.index(outcome))
                    number(slot + 8, at)
                    number(slot + 136, duration)
            mark(_READ_START + 1 + len(rows))
            mark(_READ_START + 8 + unknown)
            mark(_READ_START + 73 + _READ_STATES.index(state))
            # Sequence number prevents splicing observations across requests.
            for i in range(3):
                mark(_READ_START + 76 + 16 * i + ((revision >> (4 * i)) & 15))
            mark(_READ_START)

    try:
        yield publish
    finally:
        if fd is not None and revision:
            with contextlib.suppress(OSError):
                fcntl.lockf(fd, fcntl.LOCK_UN, _READ_SPAN, _READ_START)


def _read_counters(fd):
    def value(slot, labels):
        n = _state(fd, slot, labels)
        if n is None:
            raise LookupError
        return n

    def version():
        value(_READ_START, (True,))
        return tuple(value(_READ_START + 76 + 16 * i, range(16)) for i in range(3))

    def number(slot):
        return sum(value(slot + 16 * i, range(16)) << (4 * i) for i in range(8))

    try:
        before = version()
        count = value(_READ_START + 1, range(5))
        unknown = value(_READ_START + 8, range(65))
        state = value(_READ_START + 73, _READ_STATES)
        rows = {}
        for i in range(count):
            start = _READ_START + 128 + 2400 * i
            name = "".join(
                value(start + 32 + j * len(_NET_LABELS), _NET_LABELS)
                for j in range(value(start, range(32)))
            )
            rows[name] = {
                k: number(start + 1200 + 128 * j) for j, k in enumerate(_READ_FIELDS)
            }
        result = dict(operations=rows, unknown_denials=unknown, state=state)
        if _state(fd, _RECENT, (True,)):
            events = []
            for i in range(value(_RECENT + 1, range(17))):
                slot = _RECENT + 160 + 264 * i
                op = value(slot, range(len(rows) + 1))
                events.append(
                    dict(
                        operation=list(rows)[op - 1] if op else None,
                        outcome=value(slot + 5, _DECISIONS),
                        at_s=number(slot + 8),
                        elapsed_ms=number(slot + 136),
                    )
                )
            result["trace"] = dict(events=events, overwritten=number(_RECENT + 32))
        if before == version():
            return result
    except LookupError:
        return None


def save_reporter():
    # The pool thread has a different context. Its lifetime is bounded by
    # autosaving(), which joins the writer before this fd can be closed.
    fd = _progress.get()

    def report(label, failures=None):
        _publish_state(fd, _SAVE_OFFSET, _SAVES, None)
        for kind, offset in _SAVE_REASONS.items():
            reason = (failures or {}).get(kind)
            _publish_state(fd, offset, _REASONS, reason)
        if label is not None:
            _publish_state(fd, _SAVE_OFFSET, _SAVES, label)

    return report


def _state(fd, offset, labels):
    for index, label in enumerate(labels, offset):
        try:
            fcntl.lockf(fd, fcntl.LOCK_SH | fcntl.LOCK_NB, 1, index)
        except BlockingIOError:
            return label
        fcntl.lockf(fd, fcntl.LOCK_UN, 1, index)


def live_progress(home, name):
    path = home / "logs" / "locks" / (name + ".phase")
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    except FileNotFoundError:
        return {}
    try:
        result = {}
        if label := _state(fd, 0, _PHASES):
            result["phase"] = label
        if network := _network(fd):
            if reads := _read_counters(fd):
                network["reads"] = reads
            result["network"] = network
        if save := _state(fd, _SAVE_OFFSET, _SAVES):
            result["autosave"] = save
            if save.endswith("skipped"):
                reasons = {
                    kind: reason
                    for kind, offset in _SAVE_REASONS.items()
                    if (reason := _state(fd, offset, _REASONS))
                }
                if reasons:
                    result["autosave_reasons"] = reasons
        if _state(fd, _GUEST_READY, (True,)):
            parts = [_state(fd, offset, _PARTS) for offset in _VERSION_OFFSETS]
            candidate = _state(fd, _RC_READY, (True,))
            rc = _state(fd, _RC_OFFSET, _PARTS) if candidate else None
            if None not in parts and (not candidate or rc):
                result["guest_version"] = ".".join(map(str, parts)) + (
                    f"-rc.{rc}" if rc else ""
                )
        return result
    finally:
        os.close(fd)


def current_phase(home, name):
    return live_progress(home, name).get("phase")


def save_messages(row):
    reasons = row.get("autosave_reasons", {})
    details = [
        f"{label} autosave skipped. {SAVE_HINTS[reasons[kind]]}"
        for kind, label in (("work", "Work"), ("out", "Outbox"))
        if reasons.get(kind) in SAVE_HINTS
    ]
    if details:
        return details
    summary = {
        "waiting": "Waiting for the first file check.",
        "current": "Last work and outbox check passed.",
        "work skipped": "Work autosave skipped. Check file types and space before exit.",
        "outbox skipped": "Outbox autosave skipped. Check output files and space before exit.",
        "both skipped": "Both autosaves skipped. Check files and free space before exit.",
    }.get(row.get("autosave"), "")
    return [summary] if summary else []


def save_hint(row):
    return " ".join(save_messages(row))


def progress_lines(row):
    if row.get("phase"):
        yield "Phase  " + row["phase"]
    yield from save_messages(row)
