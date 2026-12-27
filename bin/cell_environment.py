"""Operator-side planning. Compose can select catalog entries, never grant access."""

import json
import re
from pathlib import Path

import cell_oci_cache
import cell_replay
from cell_store import read


def document(path):
    # Work on the operator side. No Docker, .env, interpolation or file includes.
    try:
        import yaml
    except ImportError:
        raise ValueError("Compose support requires PyYAML. Reinstall Cell.") from None
    try:
        raw = read(Path(path), 65536).decode("utf-8")
        if "$" in raw:
            raise ValueError("Compose interpolation is unsupported")
        # Limit nesting before constructing anything. Treat scalars as text.
        depth = 0
        for event in yaml.parse(raw, Loader=yaml.BaseLoader):
            if getattr(event, "anchor", None) or getattr(event, "tag", None):
                raise ValueError("Compose anchors, aliases and tags are unsupported")
            if isinstance(event, yaml.events.CollectionStartEvent):
                depth += 1
                if depth > 8:
                    raise ValueError("Compose nesting limit")
            if isinstance(event, yaml.events.CollectionEndEvent):
                depth -= 1

        class Strict(yaml.BaseLoader):
            def construct_mapping(self, node, deep=False):
                pairs = self.construct_pairs(node, deep=True)
                if any(type(k) is not str for k, _ in pairs) or len(dict(pairs)) != len(
                    pairs
                ):
                    raise ValueError("Expected unique Compose keys")
                return dict(pairs)

        return yaml.load(raw, Loader=Strict)
    except (OSError, UnicodeError, yaml.YAMLError, RecursionError, TypeError):
        raise ValueError(
            "Expected one regular UTF-8 Compose file up to 64 KiB"
        ) from None


def compose_groups(path, specs):
    doc = document(path)
    if not isinstance(doc, dict) or set(doc) - {"name", "services"}:
        raise ValueError("Compose supports only name and services")
    entries = doc.get("services")
    if not isinstance(entries, dict) or not 1 <= len(entries) <= 4:
        raise ValueError("Choose one to four Compose services")
    selected = {}
    graph = {}
    for key, service in entries.items():
        if not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_.-]{0,62}", key):
            raise ValueError("Invalid Compose service name")
        if not isinstance(service, dict) or set(service) - {
            "image",
            "depends_on",
            "expose",
        }:
            raise ValueError(
                "Compose services support only image, depends_on lists and expose. Configure storage and ports in the approved catalog."
            )
        image = service.get("image")
        if not isinstance(image, str) or ":" not in image.split("@")[0]:
            raise ValueError("Use a specific installed image tag")
        name, _, digest = cell_oci_cache.select(specs, image)
        spec = specs[name]
        if digest != spec["image"].split("@")[1]:
            raise ValueError("Compose requires the current approved digest")
        expose = service.get("expose", [])
        if not isinstance(expose, list) or any(
            not isinstance(p, str)
            or p.removesuffix("/tcp") not in {str(n) for n in spec["ports"]}
            for p in expose
        ):
            raise ValueError("Compose expose must match approved TCP ports")
        deps = service.get("depends_on", [])
        if (
            not isinstance(deps, list)
            or any(not isinstance(d, str) or d not in entries for d in deps)
            or len(set(deps)) != len(deps)
        ):
            raise ValueError("Expected distinct local depends_on names")
        graph[key] = deps
        selected[key] = name + "@" + digest
    groups = []
    while graph:
        ready = [k for k, deps in graph.items() if not any(d in graph for d in deps)]
        if not ready:
            raise ValueError("Cyclic Compose dependencies")
        groups.append([selected[k] for k in ready])
        for key in ready:
            del graph[key]
    if len(set(selected.values())) != len(selected):
        raise ValueError("A catalog service can only be selected once")
    return groups


def compose(path, specs):
    return [name for group in compose_groups(path, specs) for name in group]


def expand(argv, path, templates, *, batch=False):
    # The original argv has already passed argparse. Preserve opaque --exec arguments.
    groups = compose_groups(path, cell_oci_cache.catalog(templates)[0])
    flags = [arg for group in groups for name in group for arg in ("--service", name)]
    if batch and any(len(group) > 1 for group in groups):
        flags += ["--service-batches", "".join(str(len(group)) for group in groups)]
    for i, arg in enumerate(argv):
        if arg in ("--", "--exec"):
            break
        if arg == "--compose" and argv[i + 1 : i + 2] == [path]:
            return argv[:i] + flags + argv[i + 2 :]
        if arg == "--compose=" + path:
            return argv[:i] + flags + argv[i + 1 :]
    raise ValueError("Use --compose FILE before the worker command")


def plan(templates, args):
    specs, runtime = cell_oci_cache.catalog(templates)
    profile, names = cell_replay.select(templates, args, specs, runtime["selection"])
    rows = []
    for name in names:
        spec = specs[name]
        rows.append(
            dict(
                name=name,
                image=spec["image"],
                ports=spec["ports"],
                volumes=sorted(spec.get("volumes", {})),
                storage="workspace"
                if spec.get("volumes")
                and not args.incognito
                and not getattr(args, "temporary_services", False)
                else "temporary",
            )
        )
    return dict(
        profile=args.network or "isolated",
        worker="private_loopback",
        network_trace=getattr(args, "network_trace", False),
        services=rows,
        fixtures=sorted(profile.get("fixtures", {})),
        https_fixtures={
            name: dict(
                url=f"https://{row['host']}:{row['port']}",
                routes=[f"{r['method']} {r['path']}" for r in row["routes"]],
            )
            for name, row in profile.get("fixtures", {}).items()
            if "host" in row
        },
        dependencies=bool(profile.get("dependencies")),
        resource="resource" in profile,
        preview=args.preview,
        reads=cell_replay.read_summary(profile),
        incognito=args.incognito,
    )


def operator(cli, argv, args):
    if args.compose is not None:
        batch = (
            args.cmd in ("open", "run", "exec", "shell")
            and not args.services
            and not args.network
        )
        argv = expand(argv, args.compose, cli["TEMPLATES"], batch=batch)
        args = cli["parse"](argv.copy())
    if getattr(args, "plan", False):
        print(json.dumps(plan(cli["TEMPLATES"], args), indent=2))
        raise SystemExit(0)
    return argv, args
