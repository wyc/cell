"""Shared installation and CLI name checks with no third-party dependencies."""

import re
import sys

RESERVED = "models recovery backup restore checkpoint trust inspect test-vm test-network test-privacy test-isolation quota erase purge purge-receipts test-egress new ls list base doctor show allow export verify open run rm destroy stop shim snap roll renew expire rotate import credential cleanup help bin share home lima keys logs archive state cells workspace workspaces chats bundle".split()


def vm_name(label):
    """Keep disposable Lima instances outside the namespace of named cells."""
    if label.startswith("_private-"):
        generation = label.removeprefix("_private-")
        if not re.fullmatch("[0-9a-f]{20}", generation):
            raise ValueError("invalid disposable VM identifier")
        return "cellp-" + generation
    return "cell-" + label


def validate_label(label):
    if (
        not isinstance(label, str)
        or not re.fullmatch("[A-Za-z0-9][A-Za-z0-9_.-]{0,47}", label)
        or label.casefold() in RESERVED
        or ".." in label
        or label.endswith(".")
    ):
        raise ValueError(
            "invalid or reserved name. Use 1 to 48 ASCII letters, digits, dots, "
            "underscores or hyphens. Start with a letter or digit and avoid "
            "consecutive or trailing dots."
        )
    return label


if __name__ == "__main__":
    try:
        validate_label(sys.argv[1])
    except ValueError as exc:
        sys.exit(str(exc))
