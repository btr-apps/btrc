"""Ownership of source that must remain safe even under an external opt-in."""

from __future__ import annotations

import os
from pathlib import Path
import tomllib


def _protected_manifest(path: Path, applications_only: bool) -> bool:
    try:
        with path.open("rb") as stream:
            manifest = tomllib.load(stream)
    except FileNotFoundError:
        return False
    except (OSError, ValueError, RecursionError):
        # An unreadable owner cannot authorize an unsafe compilation.
        return True

    package = manifest.get("package", {})
    checks = manifest.get("checks", {})
    if not isinstance(package, dict) or not isinstance(checks, dict):
        return True
    name = package.get("name", "")
    sdk = name in ("btrc", "btrc_stdlib_runtime") or "native_source_hash" in checks
    return (
        not isinstance(name, str)
        or (sdk and not applications_only)
        or "bin" in manifest
        or "bundle" in manifest
        or checks.get("btrc_only", False) is not False
        or checks.get("pure_btrc", False) is not False
    )


def protected_source(source: str | None, *, applications_only: bool = False) -> bool:
    """An inner package cannot opt out of an enclosing application or SDK."""
    if not source or (source.startswith("<") and source.endswith(">")):
        return False
    try:
        # A link can point into a protected tree or take a source out of one.
        # Resolve the original spelling before collapsing any '..' after a link.
        lexical = Path(os.path.abspath(source))
        canonical = Path(source).resolve()
        directories = dict.fromkeys((*lexical.parents, *canonical.parents))
        return any(_protected_manifest(directory / "btrc.toml", applications_only) for directory in directories)
    except (OSError, ValueError, RuntimeError):
        return True
