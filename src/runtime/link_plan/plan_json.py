"""Shared JSON limits, canonical encoding and validation for native plans and cache records."""

import json
import os
import re
import stat
from pathlib import Path

MAX_PLAN_BYTES = 8 * 1024 * 1024
SHA256_DIGEST = re.compile(r"[0-9a-f]{64}")


class NativePlanError(ValueError):
    """A plan or build input violated the closed adapter contract."""


class PlanJson:
    """Closed-schema reads of decoded native-plan JSON values."""

    @staticmethod
    def read_regular(path: Path) -> bytes:
        flags = os.O_RDONLY | getattr(os, "O_BINARY", 0) | getattr(os, "O_CLOEXEC", 0)
        flags |= getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
        try:
            descriptor = os.open(path, flags)
        except OSError as error:
            raise NativePlanError(f"cannot open native link plan {path}: {error}") from error
        try:
            if not stat.S_ISREG(os.fstat(descriptor).st_mode):
                raise NativePlanError(f"native link plan must be a regular file: {path}")
            with os.fdopen(descriptor, "rb") as stream:
                descriptor = -1
                encoded = stream.read(MAX_PLAN_BYTES + 1)
        finally:
            if descriptor >= 0:
                os.close(descriptor)
        if len(encoded) > MAX_PLAN_BYTES:
            raise NativePlanError(f"native link plan exceeds {MAX_PLAN_BYTES} bytes: {path}")
        return encoded

    @staticmethod
    def encoded(value: object) -> bytes:
        return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=True).encode("ascii")

    @staticmethod
    def unique_object(pairs: list[tuple[str, object]]) -> dict[str, object]:
        result: dict[str, object] = {}
        for key, value in pairs:
            if key in result:
                raise NativePlanError(f"native link plan duplicates JSON key {key!r}")
            result[key] = value
        return result

    @staticmethod
    def reject_constant(value: str) -> object:
        raise NativePlanError(f"native link plan contains invalid JSON constant {value!r}")

    @staticmethod
    def exact_mapping(value: object, fields: frozenset[str], context: str) -> dict[str, object]:
        if not isinstance(value, dict) or set(value) != fields:
            raise NativePlanError(f"{context} must contain exactly {', '.join(sorted(fields))}")
        return value

    @staticmethod
    def text(value: object, context: str, *, allow_empty: bool = False) -> str:
        if not isinstance(value, str) or (not allow_empty and not value):
            qualifier = "text" if allow_empty else "non-empty text"
            raise NativePlanError(f"{context} must be {qualifier}")
        if "\0" in value:
            raise NativePlanError(f"{context} must not contain NUL")
        return value

    @staticmethod
    def array(value: object, context: str) -> list[object]:
        if not isinstance(value, list):
            raise NativePlanError(f"{context} must be an array")
        return value
