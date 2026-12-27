"""Installed profiles and operator-prepared offline dependencies."""

import base64
import getpass
import hashlib
import json
import os
import re
import stat
import subprocess
import sys
import tomllib
import warnings

from cell_cli import UserError, read_frame
from cell_directory import Fetch

MIB = 1024**2
LOCKS = ("Cargo.lock", "package-lock.json")
LIMIT = 128 * MIB
ITEM = 16 * MIB
VERSION = r"[0-9]+\.[0-9]+\.[0-9]+(?:[-+][0-9A-Za-z.+-]+)?"


def unique(items):
    obj = dict(items)
    if len(obj) != len(items):
        raise ValueError("Duplicate network or lockfile field")
    return obj


def valid_port(port):
    return type(port) is int and 1024 <= port <= 65535 and port != 8080


def https_fixture(row):
    routes = row.get("routes")
    if (
        set(row) != {"host", "port", "routes"}
        or not valid_port(row["port"])
        or not isinstance(row["host"], str)
        or not re.fullmatch(r"[a-z](?:[a-z0-9-]{0,61}[a-z0-9])?\.test", row["host"])
        or not isinstance(routes, list)
        or not 1 <= len(routes) <= 16
    ):
        raise ValueError("HTTPS fixtures need one .test name and 1 to 16 routes")
    seen = set()
    total = 0
    for route in routes:
        if (
            not isinstance(route, dict)
            or set(route) - {"method", "path", "status", "body", "delay_ms", "type"}
            or route.get("method") not in ("GET", "POST", "PUT", "PATCH", "DELETE")
            or not isinstance(route.get("path"), str)
            or not re.fullmatch(r"/[a-zA-Z0-9._~/-]{0,255}", route["path"])
            or "//" in route["path"]
            or route["path"].startswith("/_cell/")
            or any(p in (".", "..") for p in route["path"].split("/"))
            or route.get("type", "application/json")
            not in ("application/json", "text/plain", "text/html")
            or type(route.get("status")) is not int
            or route["status"]
            not in (200, 201, 202, 400, 401, 403, 404, 409, 429, 500, 502, 503, 504)
            or type(route.get("delay_ms", 0)) is not int
            or not 0 <= route.get("delay_ms", 0) <= 5000
            or not isinstance(route.get("body"), str)
        ):
            raise ValueError("Invalid HTTPS fixture route")
        pair = (route["method"], route["path"])
        if pair in seen:
            raise ValueError("Duplicate HTTPS fixture route")
        seen.add(pair)
        total += len(route["body"].encode())
        if total > 32768:
            raise ValueError("Fixture responses exceed 32 KiB")


def read_summary(item):
    return {
        name: dict(
            host=Fetch(rule["url"]).host,
            requests=rule["requests"],
            max_bytes=rule["max_bytes"],
            timeout=rule["timeout"],
            authenticated=rule.get("bearer", False),
        )
        for name, rule in item.get("reads", {}).items()
    }


def profile(templates, name):
    catalog = json.loads(
        (templates / "networks.json").read_bytes(), object_pairs_hook=unique
    )
    profiles = catalog["profiles"]
    if name not in profiles or not re.fullmatch("[a-z][a-z0-9-]{0,30}", name):
        raise UserError(
            "Unknown installed network profile. Run cell security network NAME to list profiles."
        )
    item = profiles[name]
    if (
        not isinstance(item, dict)
        or set(item) - {"dependencies", "fixtures", "resource", "services", "reads"}
        or type(item.get("dependencies", False)) is not bool
        or profiles.get("isolated") != {}
        or not isinstance(item.get("services", []), list)
        or not all(isinstance(n, str) for n in item.get("services", []))
    ):
        raise ValueError("Invalid network profile")
    reads = item.get("reads", {})
    if not isinstance(reads, dict) or len(reads) > 4:
        raise ValueError("Choose at most four named HTTPS reads")
    for op, rule in reads.items():
        if (
            not re.fullmatch(r"[a-z][a-z0-9-]{0,30}", op)
            or not isinstance(rule, dict)
            or set(rule) - {"url", "requests", "max_bytes", "timeout", "bearer"}
            or not isinstance(rule.get("url"), str)
            or any(c in rule["url"] for c in "?#")
            or type(rule.get("bearer", False)) is not bool
            or any(
                type(rule.get(k)) is not int or not 1 <= rule[k] <= limit
                for k, limit in (("requests", 100), ("max_bytes", MIB), ("timeout", 30))
            )
        ):
            raise ValueError("Invalid named HTTPS read or budget")
        Fetch(rule["url"])
    fixtures = item.get("fixtures", {})
    if not isinstance(fixtures, dict) or len(fixtures) > 4:
        raise ValueError("Invalid fixture list")
    hosts = set()
    for key, row in fixtures.items():
        if (
            not re.fullmatch("[a-z][a-z0-9_]{0,25}", key)
            or key.startswith(("cell_", "ssh_", "opencode_"))
            or not isinstance(row, dict)
        ):
            raise ValueError("Invalid fixture name or definition")
        if "host" in row:
            https_fixture(row)
            if row["host"] in hosts:
                raise ValueError("Duplicate HTTPS fixture host")
            hosts.add(row["host"])
            continue
        if (
            set(row) != {"port", "status", "delay_ms", "body"}
            or not valid_port(row["port"])
            or type(row["status"]) is not int
            or row["status"]
            not in (200, 400, 401, 403, 404, 409, 429, 500, 502, 503, 504)
            or type(row["delay_ms"]) is not int
            or not 0 <= row["delay_ms"] <= 5000
            or not isinstance(row["body"], str)
            or len(row["body"].encode()) > 32768
        ):
            raise ValueError("Invalid HTTP fixture")
    if "resource" in item:
        row = item["resource"]
        if (
            not isinstance(row, dict)
            or set(row) != {"url", "sha256"}
            or not re.fullmatch("[0-9a-f]{64}", row["sha256"])
        ):
            raise ValueError("Private resource needs an exact URL and SHA256")
        Fetch(row["url"])
    return item


def select(templates, args, specs, selection):
    name = getattr(args, "network", None) or "isolated"
    item = profile(templates, name)
    names = list(item.get("services", []))
    for ref in getattr(args, "services", None) or ():
        key, sep, digest = ref.partition("@")
        if sep and (key not in specs or specs[key]["image"].split("@")[1] != digest):
            raise UserError("Expected the current approved image digest")
        names.append(key)
    if names:
        selection(specs, names, error=UserError)
    ports = [p for n in names for p in specs[n]["ports"]]
    variables = {key for n in names for key in specs[n].get("worker", {})}
    for key, row in item.get("fixtures", {}).items():
        ports.append(row["port"])
        if key.upper() + "_URL" in variables:
            raise UserError("Fixture conflicts with a service variable")
    if getattr(args, "preview", None) is not None:
        if not valid_port(args.preview):
            raise UserError("Choose a worker HTTP port from 1024 to 65535 except 8080")
        ports.append(args.preview)
    if len(set(ports)) != len(ports):
        raise UserError(
            "Conflicting service, preview or fixture ports. Choose distinct ports."
        )
    return item, names


def available(templates):
    catalog = json.loads(
        (templates / "networks.json").read_bytes(), object_pairs_hook=unique
    )
    result = {}
    for name in catalog["profiles"]:
        item = profile(templates, name)
        result[name] = dict(
            dependencies=item.get("dependencies", False),
            private_resource="resource" in item,
            services=len(item.get("services", [])),
            fixtures=len(item.get("fixtures", {})),
            reads=list(item.get("reads", {})),
        )
    return result


def locks(directory):
    result = {}
    directory_fd = os.open(directory, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        for name in LOCKS:
            try:
                fd = os.open(
                    name,
                    os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK,
                    dir_fd=directory_fd,
                )
            except FileNotFoundError:
                continue
            with os.fdopen(fd, "rb") as f:
                info = os.fstat(fd)
                if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
                    raise ValueError(
                        "Expected regular lockfiles with no additional hard links"
                    )
                data = f.read(4 * MIB + 1)
                if (
                    info.st_ctime_ns != os.fstat(fd).st_ctime_ns
                    or len(data) != info.st_size
                ):
                    raise ValueError("Lockfile changed or exceeds 4 MiB")
                if not 0 < len(data) <= 4 * MIB:
                    raise ValueError("Lockfile is empty or exceeds 4 MiB")
                result[name] = data
    finally:
        os.close(directory_fd)
    return result


def cargo(data):
    lock = tomllib.loads(data.decode())
    if lock["version"] not in (3, 4) or not isinstance(lock["package"], list):
        raise ValueError("Expected Cargo.lock version 3 or 4")
    for p in lock["package"]:
        name, version = p["name"], p["version"]
        if "source" not in p:
            continue
        if (
            p["source"] != "registry+https://github.com/rust-lang/crates.io-index"
            or not re.fullmatch("[a-zA-Z0-9_-]{1,64}", name)
            or not re.fullmatch(VERSION, version)
            or len(version) > 96
            or not re.fullmatch("[0-9a-f]{64}", p["checksum"])
        ):
            raise ValueError("Replay requires pinned crates.io packages")
        folder = f"{name}-{version}"
        yield (
            p["checksum"],
            folder,
            f"https://static.crates.io/crates/{name}/{folder}.crate",
        )


def npm(data):
    lock = json.loads(data.decode(), object_pairs_hook=unique)
    if lock["lockfileVersion"] not in (2, 3) or "" not in lock["packages"]:
        raise ValueError("Expected npm lockfile version 2 or 3")
    for path, p in lock["packages"].items():
        if path == "" or p.get("inBundle") is True and "resolved" not in p:
            continue
        name = path.split("node_modules/")[-1]
        version = p["version"]
        if (
            "node_modules/" not in path
            or len(name) > 214
            or not re.fullmatch(
                r"(?:@[a-z0-9_-][a-z0-9._-]*/)?[a-z0-9_-][a-z0-9._-]*", name
            )
            or not re.fullmatch(VERSION, version)
            or len(version) > 96
        ):
            raise ValueError("Replay requires registry.npmjs.org tarballs")
        url = f"https://registry.npmjs.org/{name}/-/{name.split('/')[-1]}-{version}.tgz"
        if p["resolved"] != url or not p["integrity"].startswith("sha512-"):
            raise ValueError("Expected exact npm registry URL and SHA512")
        digest = base64.b64decode(p["integrity"][7:], validate=True)
        if len(digest) != 64:
            raise ValueError("Invalid npm integrity")
        yield digest.hex(), "npm", url


def requests(item, files):
    if bool(files) != item.get("dependencies", False) or set(files) - set(LOCKS):
        raise ValueError(
            "Supply a root Cargo.lock or package-lock.json for dependency replay"
        )
    entries = {}

    def add(digest, kind, url):
        if digest in entries and entries[digest] != (kind, url):
            raise ValueError("Conflicting dependency pins")
        entries[digest] = (kind, url)
        if len(entries) > 2000:
            raise ValueError("Replay exceeds 2000 artifacts")

    for name, parse in zip(LOCKS, (cargo, npm)):
        if name in files:
            try:
                for row in parse(files[name]):
                    add(*row)
            except (KeyError, AttributeError, TypeError, ValueError, RecursionError):
                raise ValueError(
                    f"Unsupported or incomplete {name}. Only pinned public registry packages can be prepared."
                ) from None
    if "resource" in item:
        res = item["resource"]
        add(res["sha256"], "resource", res["url"])
    if not files and not entries:
        raise ValueError("This profile requires no preparation")
    return entries


def matches(digest, data):
    return (
        0 < len(data) <= ITEM
        and hashlib.new("sha256" if len(digest) == 64 else "sha512", data).hexdigest()
        == digest
    )


def check(digest, data):
    if not matches(digest, data):
        raise ValueError("Invalid replay artifact size or digest")


def policy_id(item):
    return hashlib.sha256(json.dumps(item, sort_keys=True).encode()).hexdigest()


def prepare(w, item, files, fetch):
    entries = requests(item, files)
    index = w._index()
    if "active" in index:
        raise ValueError("Recover the workspace before preparing dependencies")
    old = index.get("replay", {})
    reuse = old.get("blobs", {}) if old.get("policy") == policy_id(item) else {}
    refs = {}
    size = hits = 0
    try:
        for digest in entries:
            ref = reuse.get(digest)
            data = w.cached_dependency(ref) if ref is not None else None
            if data is not None and matches(digest, data):
                hits += 1
            else:
                ref = None
                data = fetch(digest)
                check(digest, data)
            size += len(data)
            if size > LIMIT:
                raise ValueError("Replay exceeds 128 MiB")
            refs[digest] = ref if ref is not None else w._put("deps", data)
        index["replay"] = dict(
            policy=policy_id(item),
            locks={n: hashlib.sha256(d).hexdigest() for n, d in files.items()},
            kinds={d: kind for d, (kind, _) in entries.items()},
            blobs=refs,
        )
        w._publish(index)
    finally:
        w._prune(w._index())
    print(
        f"Prepared {len(refs)} artifacts, {size} bytes, {hits} reused.", file=sys.stderr
    )


def frame(data):
    return len(data).to_bytes(4, "big") + data


def receive(w, item):
    files = {}
    names = json.loads(read_frame(0, 128))
    if (
        not isinstance(names, list)
        or len(names) > 2
        or any(n not in LOCKS for n in names)
        or len(names) != len(set(names))
    ):
        raise ValueError("Invalid preparation header")
    for name in names:
        files[name] = read_frame(0, 4 * MIB)

    def fetch(digest):
        print(digest, flush=True)
        return read_frame(0, ITEM)

    prepare(w, item, files, fetch)


def download(kind, url):
    target = Fetch(url)
    target.limit = ITEM
    if kind != "resource":
        return target.read()
    if not sys.stdin.isatty():
        raise ValueError("Private resource preparation requires a terminal")
    with warnings.catch_warnings():
        warnings.simplefilter("error", getpass.GetPassWarning)
        token = getpass.getpass(
            f"One-use read token for {url} (hidden, Return cancels) "
        ).encode()
    if not re.fullmatch(rb"[a-zA-Z0-9._~+/-]{8,4096}=*", token):
        raise ValueError("Expected a scoped bearer token")
    data = target.read(bearer=token)
    if token in data:
        raise ValueError("Credential reflected by resource endpoint")
    return data


def operator(service, templates, args, workspace):
    item = profile(templates, args.network)
    files = locks(args.directory) if item.get("dependencies") else {}
    authorized = requests(item, files)
    print(
        f"Preparing up to {len(authorized)} pinned artifacts. Registry requests reveal package names and versions.",
        file=sys.stderr,
    )
    if "resource" in item:
        print(
            "The pinned private response will be saved in this workspace and readable by the worker and model.",
            file=sys.stderr,
        )
    # The service receives only framed lockfiles and verified objects. Never
    # trust a child to provide a destination, a path, or a credential reference.
    cmd = [
        *service,
        *(["--workspace-pipe"] if workspace else []),
        "workspace",
        "prepare",
        args.name,
        ".",
        "--network",
        args.network,
    ]
    if args.workspace:
        cmd += ["-w", args.workspace]
    with subprocess.Popen(cmd, stdin=subprocess.PIPE, stdout=subprocess.PIPE) as child:
        count = size = 0
        try:
            if workspace:
                child.stdin.write(workspace)
            child.stdin.write(frame(json.dumps(list(files)).encode()))
            for data in files.values():
                child.stdin.write(frame(data))
            child.stdin.flush()
            while line := child.stdout.readline(132):
                digest = line.decode("ascii").rstrip("\n")
                if digest not in authorized:
                    raise ValueError("Unexpected artifact request")
                data = download(*authorized.pop(digest))
                check(digest, data)
                count += 1
                size += len(data)
                child.stdin.write(frame(data))
                child.stdin.flush()
        finally:
            child.stdin.close()
        if child.wait():
            raise SystemExit(child.returncode)
        print(
            f"Host preparation downloaded {count} artifacts, {size} bytes. Reused {len(authorized)}.",
            file=sys.stderr,
        )


def payload(w, item, preview, *, trace=False):
    header = dict(
        fixtures=item.get("fixtures", {}), preview=preview, locks={}, kinds={}
    )
    blobs = bytearray()
    if trace:
        header["network_trace"] = True
        print(
            "Network trace in memory only. Fixture events at /_cell/trace. Named reads in cell inspect.",
            file=sys.stderr,
        )
    if item.get("reads"):
        header["reads"] = list(item["reads"])
    if item.get("dependencies") or "resource" in item:
        saved = w._index().get("replay", {})
        if saved.get("policy") != policy_id(item):
            raise UserError(
                "Missing or changed network snapshot. Run cell workspace prepare NAME DIR with the same --network profile."
            )
        header.update(locks=saved["locks"], kinds=saved["kinds"])
        for d in header["kinds"]:
            data = w._get("deps", saved["blobs"][d])
            check(d, data)
            if len(blobs) + len(data) > LIMIT + 4 * 2000:
                raise ValueError("Replay exceeds quota")
            blobs.extend(frame(data))
    print(
        f"Offline replay: {len(header['kinds'])} artifacts, {len(header['fixtures'])} local fixtures."
        + ("" if item.get("reads") else " No live upstream."),
        file=sys.stderr,
    )
    return frame(json.dumps(header, ensure_ascii=False).encode()) + blobs
