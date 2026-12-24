"""Host-only status probes. Return enumerated results and public measurements."""

import json
from pathlib import Path
import plistlib
import re
import subprocess
import sys

# The verifier bundles this same catalog. A route still needs a separate policy.
NEAR_CATALOG = json.loads(Path(__file__).with_name("near-models.json").read_bytes())
NEAR_ALIASES = {alias: entry["model"] for alias, entry in NEAR_CATALOG.items()}
DEFAULT_NEAR = NEAR_ALIASES["1214"]
LEGACY_NEAR = "deepseek-ai/DeepSeek-V4.1-Flash-1017-abliterated"
KIMI = NEAR_ALIASES["kimi"]
FOLLOW = "near-hardware-v1"
FIELDS = ("compose", "gateway", "modelLaunch", "gatewayLaunch")
UNKNOWN = [
    "loaded_weights",
    "provider_retention",
    "runtime_administration",
    "independent_build_review",
]


def discovery_error(code):
    from cell_providers import KDS_DELAYS

    if code in KDS_DELAYS:
        return (
            "AMD KDS rate limited hardware verification (HTTP 429). "
            f"Wait at least {KDS_DELAYS[code]} seconds before retrying once."
        )
    # Shared with EvidenceError in model/verify.ts. The worker's output may
    # include third-party content. Only its numeric exit code is trusted here.
    if 40 <= code <= 79:
        target, reason = divmod(code - 40, 20)
        component = ("Gateway", "Model")[target]
        checks = (
            "TDX quote format is unsupported or truncated.",
            "TDX quote reports a debug guest.",
            "quote does not bind the fresh nonce.",
            "quote does not bind the signer and TLS key.",
            "runtime event log does not match the quoted RTMR3.",
            "MRCONFIGID format is unsupported.",
            "compose hash does not match MRCONFIGID.",
            "Intel verification collateral could not be fetched.",
            "Intel DCAP quote or collateral verification failed.",
            "Intel TCB status is unrecognized. Cell requires UpToDate.",
        )
        statuses = (
            "OutOfDate",
            "ConfigurationNeeded",
            "SWHardeningNeeded",
            "ConfigurationAndSWHardeningNeeded",
            "OutOfDateConfigurationNeeded",
            "TDRelaunchAdvised",
            "TDRelaunchAdvisedConfigurationNeeded",
            "Revoked",
        )
        if reason == 18:
            return f"{component} quote version is unsupported. Expected TDX v4 or v5."
        if reason == 19:
            return f"{component} quote is missing the expected TDX or P-256 identifier."
        if reason < len(checks):
            return f"{component} {checks[reason]}"
        if 10 <= reason < 10 + len(statuses):
            return f"{component} Intel TCB status is {statuses[reason - 10]}. Cell requires UpToDate."
    return {
        20: "Could not reach a verification service. Check your connection.",
        21: "NEAR returned no matching deployment for the selected model.",
        22: "NVIDIA GPU verification failed.",
        23: "The hardware or gateway identity check failed.",
        24: "NEAR declined the attestation request.",
        25: "The live gateway TLS key differs from the attested key.",
        26: "NEAR returned no gateway evidence.",
        27: "NEAR rate limited the attestation request (HTTP 429). Try again later.",
        28: "NEAR returned a server error during attestation (HTTP 5xx).",
        29: "No model candidate supplied an Intel TDX quote. Gateway evidence alone is insufficient.",
        80: "NEAR SDK rejected the model dstack evidence.",
        81: "The dstack verifier could not fetch hardware verification collateral.",
        82: "Model dstack identity, nonce or TLS binding failed.",
        83: "Model dstack GPU verification failed.",
        84: "Model dstack TCB status is not UpToDate.",
        85: "Model dstack compose or launch measurement is missing or invalid.",
        86: "NEAR dstack verification requires host Node.js 24.22.1 or newer.",
        95: "The network policy rejected a verification request or connection.",
    }.get(code, "The attestation checks did not pass.")


def deployment(data):
    if (
        not isinstance(data, dict)
        or set(data) != set(FIELDS)
        or any(
            not isinstance(data[k], str) or not re.fullmatch("[a-f0-9]{64}", data[k])
            for k in FIELDS
        )
    ):
        raise ValueError("invalid launch measurements")
    return {k: data[k] for k in FIELDS}


def reviewed(rules):
    if "deployments" not in rules:
        return {}
    rows = rules["deployments"]
    if not isinstance(rows, list) or not 1 <= len(rows) <= 64:
        raise ValueError("invalid reviewed deployments")
    entries = [deployment(row) for row in rows]
    if any(row[k] not in rules[k] for row in entries for k in FIELDS[:2]):
        raise ValueError("deployment outside approved measurements")
    return dict(deployments=entries)


def measurements(evidence):
    return deployment(
        dict(
            compose=evidence["composeHash"],
            gateway=evidence["gateway"]["composeHash"],
            modelLaunch=evidence["launchHash"],
            gatewayLaunch=evidence["gateway"]["launchHash"],
        )
    )


def follows(rules):
    return (
        rules.get("rotation") == FOLLOW and rules.get("model") in NEAR_ALIASES.values()
    )


def accepts(rules, row):
    if follows(rules):
        try:
            deployment(row)
        except ValueError:
            return False
        return all(v != "0" * 64 for v in row.values())
    return (
        row["compose"] in rules["compose"]
        and row["gateway"] in rules["gateway"]
        and ("deployments" not in rules or row in rules["deployments"])
    )


def near_rules(model, p):
    """Canonical active rules. Field order is part of the signed policy digest."""

    def require(ok, message):
        if not ok:
            raise ValueError(message)

    require(isinstance(p, dict), "invalid NEAR policy")
    rotation = {}
    if "rotation" in p:
        require(
            p["rotation"] == FOLLOW and model in NEAR_ALIASES.values(),
            "unsupported NEAR rotation policy",
        )
        rotation["rotation"] = FOLLOW
    for k in ("compose", "gateway"):
        require(
            isinstance(p.get(k), list)
            and (p[k] or rotation)
            and all(
                isinstance(x, str) and re.fullmatch("[a-f0-9]{64}", x) for x in p[k]
            ),
            "invalid measurement pins",
        )
    ttl = p.get("ttl", 3600000)
    count = p.get("requests", 500)
    require(
        type(ttl) is int
        and type(count) is int
        and 60000 <= ttl <= 43200000
        and 1 <= count <= 10000,
        "invalid policy bounds",
    )
    return dict(
        model=model,
        compose=p["compose"],
        gateway=p["gateway"],
        ttl=ttl,
        requests=count,
        profile="locked-v2",
        **reviewed(p),
        **rotation,
    )


def retired_rules(model, entry):
    """These snapshots are only for reading previously signed evidence."""
    archive = entry.get("retired", [])
    if not isinstance(archive, list) or len(archive) > 64:
        raise ValueError("invalid NEAR policy history")
    result = []
    for snapshot in archive:
        if not isinstance(snapshot, dict):
            raise ValueError("invalid retired NEAR policy")
        prior = snapshot.get("model")
        if prior != model and (prior, model) != (LEGACY_NEAR, DEFAULT_NEAR):
            raise ValueError("unexpected historical model")
        rules = near_rules(prior, snapshot)
        if snapshot != rules or not (rules.get("deployments") or follows(rules)):
            raise ValueError("invalid retired NEAR policy")
        result.append(rules)
    return result


def trust(
    model, source, rules, current, as_json, name=None, incognito=False, *, shared=False
):
    current = current.copy() if current is not None else None
    platform = current.pop("platform", None) if current is not None else None
    report = dict(
        model=model,
        source=source,
        live="unchecked",
        observed=current,
        compose=rules.get("compose", []),
        gateway=rules.get("gateway", []),
        deployments=rules.get("deployments", []),
        ttl_ms=rules.get("ttl"),
        unknown=UNKNOWN,
    )
    if shared:
        report["credential_scope"] = "default"
    if follows(rules):
        report["rotation"] = FOLLOW
    if platform:
        report["platform"] = platform
    if current is not None:
        deployment(current)
        approved = all(current[k] in report[k] for k in FIELDS[:2])
        if platform or report["deployments"]:
            approved = approved and current in report["deployments"]
        if follows(rules):
            if not accepts(rules, current):
                raise ValueError("invalid measured deployment")
            report["live"] = "match" if current in report["deployments"] else "accepted"
        else:
            report["live"] = "match" if approved else "unapproved"
    if as_json:
        print(json.dumps(report))
    else:
        print(f"NEAR  {model}\nPolicy  {source}    Live comparison  {report['live']}")
        if rules:
            print(f"Evidence lifetime  {rules['ttl'] // 1000} seconds")
            label = "Approved"
            if follows(rules):
                print(
                    "Automatic rotation enabled. Trust NEAR software after hardware verification."
                )
                label = "Baseline"
            for k in FIELDS[:2]:
                for digest in report[k]:
                    print(f"{label} {k}  {digest}")
            if not follows(rules):
                print(
                    f"Complete deployment combinations pinned  {len(report['deployments'])}"
                )
            for i, row in enumerate(report["deployments"], 1):
                for k, v in row.items():
                    print(f"  Deployment {i}  {k}  {v}")
        if current:
            if platform:
                print(f"Verified model platform  {platform}")
            print(
                "Live checks passed for model and gateway CPU quotes, gateway TLS identity and model GPU evidence."
            )
            for k, v in current.items():
                print(f"Observed {k}  {v}")
        else:
            print(
                "Saved policy only. Add --live to check the current deployment without a key or prompt."
            )
        print(
            "Unverified  loaded weights, provider retention, runtime administration and independent build review."
        )
        if report["live"] in ("unapproved", "accepted") and report["deployments"]:
            for i, row in enumerate(report["deployments"], 1):
                changes = ", ".join(k for k in FIELDS if current[k] != row[k])
                print(f"Changed from deployment {i}  {changes}")
            if name and source == "administrator" and not follows(rules):
                route = " --incognito" if incognito else ""
                print(
                    f"To review replacement for all cells using this model, run cell model trust {name}{route} --rotate"
                )
                print(
                    f"To keep existing approvals and review an additional deployment, run cell model trust {name}{route} --add"
                )
    if current is not None and report["live"] not in ("match", "accepted"):
        raise SystemExit(1)


def probe(*cmd):
    try:
        r = subprocess.run(
            cmd,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            timeout=8,
            env={"PATH": "/usr/bin:/bin:/usr/sbin:/sbin", "LC_ALL": "C"},
        )
    except (OSError, subprocess.TimeoutExpired):
        return None
    if r.returncode or len(r.stdout) > 262144:
        return None
    return r.stdout.decode("utf-8", "replace").strip()


def privacy(home, as_json):
    if sys.platform == "linux":
        from pathlib import Path
        import resource

        result = dict(
            swap="unknown",
            crash_handler="unknown",
            core_limit="disabled"
            if resource.getrlimit(resource.RLIMIT_CORE)[0] == 0
            else "enabled",
            storage_encryption="unverified",
        )
        try:
            swaps = Path("/proc/swaps").read_text().splitlines()
            if swaps and swaps[0].startswith("Filename"):
                result["swap"] = "active" if len(swaps) > 1 else "none listed"
            pattern = Path("/proc/sys/kernel/core_pattern").read_text().strip()
            result["crash_handler"] = "pipe" if pattern.startswith("|") else "file"
        except OSError:
            pass
        if as_json:
            print(json.dumps(result))
        else:
            print("Linux host observations. No settings changed.")
            for name, status in result.items():
                print(f"  {name.replace('_', ' '):24} {status}")
        return
    if sys.platform != "darwin":
        raise ValueError("macOS privacy check required")
    result = dict.fromkeys(
        (
            "filevault",
            "system_integrity",
            "swap",
            "compression",
            "hibernatemode",
            "time_machine",
            "local_snapshots",
            "crash_reports",
            "terminal_capture",
            "unified_log_content",
            "sleep_image_content",
        ),
        "unknown",
    )
    fv = probe("/usr/bin/fdesetup", "status") or ""
    if fv.strip() == "FileVault is On.":
        result["filevault"] = "on"
    elif fv.startswith("FileVault is Off."):
        result["filevault"] = "off"
    sip = probe("/usr/bin/csrutil", "status") or ""
    for status in ("enabled", "disabled"):
        if sip.endswith("status: " + status + "."):
            result["system_integrity"] = status
    swap = probe("/usr/sbin/sysctl", "-n", "vm.swapusage") or ""
    m = re.search(r"total\s*=\s*([0-9]+(?:\.[0-9]+)?)", swap)
    if m:
        result["swap"] = "allocated" if float(m[1]) else "none allocated now"
    vm = probe("/usr/bin/vm_stat") or ""
    m = re.search(r"Pages occupied by compressor:\s*(\d+)", vm)
    if m:
        result["compression"] = "in use" if int(m[1]) else "none in use now"
    pm = probe("/usr/bin/pmset", "-g", "custom") or ""
    modes = sorted(set(re.findall(r"^\s*hibernatemode\s+(\d{1,3})\s*$", pm, re.M)))
    if modes:
        result["hibernatemode"] = ", ".join(modes)
    for subpath in ("", "keys", "cells", "lima", "logs"):
        tm = probe("/usr/bin/tmutil", "isexcluded", str(home / subpath)) or ""
        key = "time_machine" + ("_" + subpath if subpath else "")
        result[key] = "unknown"
        for status in ("Included", "Excluded"):
            if tm.startswith("[" + status + "]"):
                result[key] = status.lower()
    result["core_dumps"] = {"0": "disabled", "1": "enabled"}.get(
        probe("/usr/sbin/sysctl", "-n", "kern.coredump"), "unknown"
    )
    result["data_volume_snapshots"] = "unknown"
    raw = probe(
        "/usr/sbin/diskutil", "apfs", "listSnapshots", "/System/Volumes/Data", "-plist"
    )
    if raw and raw.startswith("<?xml"):
        try:
            volumes = plistlib.loads(raw.encode())
        except (ValueError, plistlib.InvalidFileException):
            volumes = None
        if isinstance(volumes, dict) and isinstance(volumes.get("Snapshots"), list):
            result["data_volume_snapshots"] = (
                "present" if volumes["Snapshots"] else "none listed"
            )
    snaps = probe("/usr/bin/tmutil", "listlocalsnapshots", "/")
    if snaps and snaps.startswith("Snapshots for"):
        result["local_snapshots"] = (
            "present" if len(snaps.splitlines()) > 1 else "none listed"
        )
    if as_json:
        print(json.dumps(result))
    else:
        print("Mac privacy observations. No settings changed.")
        for name, status in result.items():
            print(f"  {name.replace('_', ' '):24} {status}")
        print(
            "Host storage settings cannot establish whether session content was recorded."
        )


def _profile_path(value):
    # Resolve macOS /tmp and /var aliases before building sandbox rules.
    from pathlib import Path

    path = Path(value)
    if path.is_symlink():
        raise ValueError("unexpected gateway symlink")
    return json.dumps(str(path.resolve()))


def broker_profile(home):
    """The broker needs code and trust stores, never Cell data directories."""
    home = home.resolve()
    private_paths = " ".join(
        "(subpath " + _profile_path(home / d) + ")"
        for d in ("cells", "keys", "archive", "logs", "lima", "home")
    )
    profile = f'(version 1)(allow default)(deny file-read-data {private_paths})(deny file-write*)(allow file-write-data (literal "/dev/null"))'
    return profile


def gateway_profile(home, conf):
    """Only the separate broker may connect to the Internet."""
    profile = broker_profile(home)
    profile += '(deny network-outbound (remote ip "*:*"))(deny network-outbound (literal "/private/var/run/mDNSResponder"))'
    for key in ("registry", "credentials", "signer"):
        if key in conf:
            profile += f"(allow file-read-data (literal {_profile_path(conf[key])}))"
    if conf["retention"] != "memory":
        profile += f"(allow file-read-data file-write* (subpath {_profile_path(conf['root'])}))"
    if "control" in conf:
        profile += f"(allow file-write* (literal {_profile_path(conf['control'])}))"
    return profile
