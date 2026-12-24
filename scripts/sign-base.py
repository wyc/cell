"""Sign a reviewed local base manifest offline. Keep the private key off the Cell host."""

import argparse
import base64
import getpass
import hashlib
import json
from pathlib import Path
import sys
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from cryptography.hazmat.primitives.serialization import load_pem_private_key


def encode(data):
    return json.dumps(
        data, separators=(",", ":"), ensure_ascii=False, allow_nan=False
    ).encode()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("manifest", type=Path)
    parser.add_argument("private_key", type=Path)
    parser.add_argument(
        "--workers",
        action="store_true",
        help="sign the exact reviewed workbench-images.json instead of a base manifest",
    )
    args = parser.parse_args()
    raw = args.manifest.read_bytes()
    doc = json.loads(raw)
    if args.workers:
        if (
            not isinstance(doc, dict)
            or not doc
            or not all(
                isinstance(entry, dict)
                and len(index) == 64
                and "arm64" in entry
                and "amd64" in entry
                for index, entry in doc.items()
            )
        ):
            sys.exit("Expected a reviewed worker registry")
        doc = dict(format="cell-workers-v1", sha256=hashlib.sha256(raw).hexdigest())
    elif (
        not isinstance(doc, dict)
        or set(doc) != {"format", "image", "runtime"}
        or doc["format"] != "cell-local-base-v1"
        or raw.strip() != encode(doc)
    ):
        sys.exit("Expected an unmodified Cell base manifest")
    pem = args.private_key.read_bytes()
    password = None
    if b"ENCRYPTED PRIVATE KEY" in pem:
        if not sys.stdin.isatty():
            sys.exit("A terminal is required for the signing key password")
        password = getpass.getpass("Key password: ").encode()
    key = load_pem_private_key(pem, password)
    if not isinstance(key, Ed25519PrivateKey):
        sys.exit("Use an Ed25519 signing key")
    print(
        encode(
            dict(**doc, sig=base64.b64encode(key.sign(encode(doc))).decode())
        ).decode()
    )


if __name__ == "__main__":
    main()
