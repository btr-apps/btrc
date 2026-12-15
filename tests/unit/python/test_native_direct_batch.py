"""Direct object probes share current file observations only within one batch."""

from __future__ import annotations

import os
import subprocess
from collections import Counter

import pytest

from src.runtime.link_plan.native_plan import _ObjectCache


@pytest.fixture
def inputs(tmp_path, monkeypatch):
    monkeypatch.setenv("BTRC_NATIVE_DIRECT_RECORDS", "1")
    objects = _ObjectCache(tmp_path / "objects", subprocess.run, target="host")
    direct = objects._direct
    direct.directory.mkdir()
    header = tmp_path / "shared.h"
    sdk = tmp_path / "sdk.h"
    shadow = tmp_path / "shadow.h"
    header.write_text("one")
    sdk.write_text("sdk")
    digest = objects._file_digest(header)
    identity = direct._identity(str(sdk))
    reads = Counter()
    observe = direct._digest
    identify = direct._identity

    def read(path):
        reads[str(path)] += 1
        return observe(path)

    def inspect(path):
        reads[path] += 1
        return identify(path)

    monkeypatch.setattr(direct, "_digest", read)
    monkeypatch.setattr(direct, "_identity", inspect)
    monkeypatch.setattr(objects, "_direct_lookup", lambda command: command[0])

    def record(name, *, expected=digest, stored=identity):
        key = name * 64
        obj = objects.directory / f"{key}.o"
        manifest = objects.directory / f"{key}.json"
        obj.write_bytes(b"object")
        manifest.write_bytes(b"{}")
        direct._publish(
            f"set-{name}.json",
            {"schema": direct.SCHEMA, "name": name, "files": [[str(sdk), stored]], "places": []},
        )
        direct._publish(
            f"{name}.json",
            {
                "schema": direct.SCHEMA,
                "lookup": name,
                "key": key,
                "object": objects._file_digest(obj),
                "manifest": objects._file_digest(manifest),
                "files": [[str(header), expected]],
                "places": [[str(shadow), "absent"]],
                "set": name,
            },
        )
        return ([name], tmp_path / f"{name}.c")

    return objects, record, header, sdk, shadow, reads


def test_shared_inputs_are_compared_with_each_record(inputs):
    objects, record, header, sdk, shadow, reads = inputs
    commands = [record("a"), record("b", expected="0" * 64), record("c", stored=[]), record("d")]
    probes = objects._direct_find(commands, jobs=2)
    assert [probe.key if probe else None for probe in probes] == ["a" * 64, None, None, "d" * 64]
    assert reads[str(header)] == reads[str(sdk)] == 1
    sdk.write_text("changed")
    assert all(probe is None for probe in objects._direct_find(commands, jobs=2))
    assert reads[str(header)] == reads[str(sdk)] == 2
    commands = [record("e", stored=objects._direct._identity(str(sdk)))]
    assert all(objects._direct_find(commands, jobs=2))
    shadow.touch()
    assert all(probe is None for probe in objects._direct_find(commands, jobs=2))


def test_change_while_reading_records_invalidates_each_dependent(inputs, monkeypatch):
    objects, record, header, sdk, _, reads = inputs
    commands = [record("a"), record("b")]
    read = objects._direct._read_json

    def edit_before_last_record(path):
        if path.name == "b.json":
            stamp = header.stat()
            header.write_text("two")
            os.utime(header, ns=(stamp.st_atime_ns, stamp.st_mtime_ns))
        return read(path)

    monkeypatch.setattr(objects._direct, "_read_json", edit_before_last_record)
    assert objects._direct_find(commands, jobs=1) == [None, None]
    assert reads[str(header)] == 1
    assert reads[str(sdk)] == 0
