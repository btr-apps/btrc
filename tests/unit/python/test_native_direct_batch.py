"""Direct object probes share current file observations only within one batch."""

from __future__ import annotations

import hashlib
import json
import os
import pickle
import subprocess
import threading
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest

from src.runtime.link_plan.direct_records import CacheProbe, SharedQueries
from src.runtime.link_plan.native_plan import (
    NativeCompileResult,
    NativePlanBuilder,
    NativePlanError,
    _EmittedInputs,
    _ObjectCache,
)
from src.runtime.link_plan.plan_json import PlanJson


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

    def record(name, *, expected=digest, stored=identity, extra=()):
        key = name * 64
        obj = objects.directory / f"{key}.o"
        manifest = objects.directory / f"{key}.json"
        obj.write_bytes(b"object")
        manifest.write_bytes(b"{}")
        direct._publish(
            f"set-{key}.json",
            {"schema": direct.SCHEMA, "name": key, "files": [[str(sdk), stored]], "places": []},
        )
        direct._publish(
            f"{name}.json",
            {
                "schema": direct.SCHEMA,
                "lookup": name,
                "key": key,
                "object": objects._file_digest(obj),
                "manifest": objects._file_digest(manifest),
                "files": [[str(header), expected], *extra],
                "places": [[str(shadow), "absent"]],
                "set": key,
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


def test_emitted_revisions_keep_independent_validated_lookups(tmp_path, monkeypatch):
    source = tmp_path / "unit.c"
    header = tmp_path / "shared.h"
    header.write_text("first")
    output = tmp_path / "unit.o"
    command = ["cc", "-c", str(source), "-o", str(output)]
    monkeypatch.setenv("BTRC_NATIVE_DIRECT_RECORDS", "1")
    monkeypatch.setenv("BTRC_NATIVE_OBSERVED_COMPILES", "0")

    def probe(*, legacy=False, sdk=False):
        scanned = _EmittedInputs.read([source], 1, hot=False, cacheable=True)
        cache = _ObjectCache(
            tmp_path / "objects", subprocess.run, target="host", inputs=None if legacy else scanned.digests, read_only=sdk
        )
        monkeypatch.setattr(cache, "_direct_lookup", lambda _: "command")
        monkeypatch.setattr(cache._direct, "recordable_search", lambda *_: {"angle": [], "quote": [], "missing": []})
        [found] = cache._direct_find([(command, source)], jobs=1, restore_only=sdk)
        return cache, found

    def publish(cache, *, expected=1):
        manifest = {"dependencies": [{"path": str(p), "sha256": cache._file_digest(p)} for p in (source, header)]}
        key = hashlib.sha256(PlanJson.encoded(manifest)).hexdigest()
        cache._manifests[key] = manifest
        output.write_bytes(key.encode())
        unit = NativeCompileResult(str(source), command, str(output), cache_key=key, preprocessing_status="observed")
        cache.publish_unit(unit, output)
        assert cache.remember([unit], jobs=1) == expected
        return key

    source.write_text("seed")
    cache, found = probe(legacy=True)
    assert found is None
    previous = publish(cache)
    assert probe(sdk=True)[1].key == previous
    keys = {}
    for body in ("left", "next"):
        source.write_text(body)
        cache, found = probe()
        assert found is None
        keys[body] = publish(cache)
    source.write_text("left")
    cache, restored = probe()
    assert restored.key == keys["left"]
    # A replacement after the scan cannot publish over the earlier revision.
    source.write_text("race")
    publish(cache, expected=0)
    source.write_text("left")
    assert probe(sdk=True)[1].key == keys["left"]
    header.write_text("other")
    assert probe()[1] is None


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


def test_distinct_headers_run_in_parallel_but_shared_paths_are_read_once(inputs, monkeypatch, tmp_path):
    objects, record, header, sdk, _, reads = inputs
    independent = tmp_path / "independent.h"
    independent.write_text("other")
    extra = [[str(independent), objects._file_digest(independent)]]
    commands = [record("a"), record("b", extra=extra), record("c", extra=extra)]
    rendezvous = threading.Barrier(2, timeout=10)
    read = objects._direct._digest

    def observe(path):
        if path in (header, independent):
            rendezvous.wait()
        return read(path)

    with monkeypatch.context() as parallel:
        parallel.setattr(objects._direct, "_digest", observe)
        results = objects._direct_find(commands, jobs=2)
    assert [probe.key for probe in results] == [name * 64 for name in "abc"]
    assert reads[str(header)] == reads[str(independent)] == reads[str(sdk)] == 1
    independent.unlink()
    assert objects._direct_find(commands, jobs=1) == [results[0], None, None]


def test_all_records_are_read_before_any_include_place_is_accepted(inputs, monkeypatch):
    objects, record, _, _, shadow, _ = inputs
    commands = [record("a"), record("b")]
    read = objects._direct._read_json

    def add_shadow(path):
        if path.name == "b.json":
            shadow.touch()
        return read(path)

    monkeypatch.setattr(objects._direct, "_read_json", add_shadow)
    assert objects._direct_find(commands, jobs=1) == [None, None]


def test_bad_unit_or_sdk_record_does_not_discard_other_inputs(inputs):
    objects, record, _, _, _, _ = inputs
    commands = [record("a"), record("b"), record("c"), record("d")]
    directory = objects._direct.directory
    for name, field, broken in (
        ("a.json", "files", [["missing-expectation"]]),
        ("b.json", "places", [[[], "absent"]]),
        ("set-" + "c" * 64 + ".json", "files", None),
    ):
        path = directory / name
        payload = json.loads(path.read_bytes())
        payload[field] = broken
        path.write_text(json.dumps(payload))
    results = objects._direct_find(commands, jobs=2)
    assert results[:3] == [None, None, None]
    assert results[3].key == "d" * 64


def test_driver_queries_share_only_matching_inputs_and_completed_answers():
    queries = SharedQueries()
    first = ("clang", "-x", "c")
    second = ("clang", "-x", "c++")
    calls = Counter()
    entered = threading.Barrier(2, timeout=10)

    def lookup(key):
        def probe():
            calls[key] += 1
            entered.wait()
            return None if key == first else "C++"

        return queries.resolve(key, probe)

    with ThreadPoolExecutor(max_workers=3) as pool:
        assert list(pool.map(lookup, [first, first, second])) == [None, None, "C++"]
    assert calls == {first: 1, second: 1}
    worker = pickle.loads(pickle.dumps(queries))
    assert worker.resolve(first, lambda: pytest.fail("repeated driver query")) is None
    assert worker.resolve(second, lambda: pytest.fail("repeated driver query")) == "C++"


def test_failed_driver_query_releases_waiters_for_retry():
    queries = SharedQueries()
    command = ("clang", "--version")

    def unavailable():
        raise OSError("driver unavailable")

    with pytest.raises(OSError):
        queries.resolve(command, unavailable)
    assert queries.resolve(command, lambda: "recovered") == "recovered"


def test_compile_order_prioritizes_real_misses_and_skips_cached_source_stats(tmp_path, monkeypatch):
    cache = _ObjectCache(tmp_path / "objects", subprocess.run, target="host")
    commands = []
    for name in ("direct", "leaf", "stored", "large", "tie"):
        source = tmp_path / name
        source.write_text(name if name == "large" else "x")
        commands.append((["cc"], source, tmp_path / f"{name}.o"))
    (cache.directory / "stored.o").touch()
    probes = [CacheProbe(key="ready", object_digest="digest"), None, CacheProbe(key="stored"), None, None]
    original = type(tmp_path).stat

    def stat(path, *args, **kwargs):
        assert path.name not in {"direct", "stored", "ready.o"}
        return original(path, *args, **kwargs)

    monkeypatch.setattr(type(tmp_path), "stat", stat)
    assert NativePlanBuilder._compile_order(commands, probes, cache) == ([3, 1, 4, 0, 2], 3)


def test_parallel_publication_shares_headers_and_preserves_worker_digests(tmp_path, monkeypatch):
    cache = _ObjectCache(tmp_path / "objects", subprocess.run, target="host")
    header = tmp_path / "common.h"
    header.write_text("int answer(void);\n")
    units = []
    for name in ("left", "right", "changed", "damaged"):
        source = tmp_path / f"{name}.c"
        source.write_text('#include "common.h"\n')
        output = source.with_suffix(".o")
        output.write_text(name)
        command = ["cc", "-c", str(source), "-o", str(output)]
        inputs = {
            "dependencies": [{"path": str(path), "sha256": cache._file_digest(path)} for path in (header, source)]
        }
        key = hashlib.sha256(PlanJson.encoded(inputs)).hexdigest()
        cache._lookups[tuple(command)] = name
        worker = pickle.loads(pickle.dumps(cache))
        worker._manifests[key] = inputs
        unit = NativeCompileResult(str(source), command, str(output), cache_key=key)
        worker.publish_unit(unit, output)
        worker.clear_unit()
        units.append(pickle.loads(pickle.dumps(unit)))
        assert units[-1].object_digest == cache._file_digest(output)
    assert not cache._manifests
    for unit, field in zip(units[2:], ("inputs", "object-sha256"), strict=True):
        path = cache.directory / f"{unit.cache_key}.json"
        data = json.loads(path.read_bytes())
        data[field] = {"dependencies": []} if field == "inputs" else "0" * 64
        path.write_bytes(PlanJson.encoded(data))

    entered = threading.Barrier(2, timeout=10)
    reads = Counter()
    read = Path.read_bytes

    def inspect(path):
        reads[path] += 1
        if path.suffix == ".c":
            entered.wait()
        return read(path)

    monkeypatch.setattr(Path, "read_bytes", inspect)
    monkeypatch.setattr(cache._direct, "recordable_search", lambda *_: {"angle": [], "quote": [], "missing": []})
    assert cache.remember([units[0], *units], jobs=2) == 2
    assert reads[header] == 1
    for name, unit in zip(("left", "right"), units[:2], strict=True):
        candidate = cache._direct.candidate(name)
        assert candidate.object_digest == unit.object_digest and candidate.key == unit.cache_key
    assert not cache._direct.recorded("changed")
    assert not cache._direct.recorded("damaged")


@pytest.mark.parametrize("read_error", [False, True])
def test_failed_restore_detaches_before_another_compile(tmp_path, monkeypatch, read_error):
    cache = _ObjectCache(tmp_path / "cache", subprocess.run, target="host")
    key = "a" * 64
    cached = cache.directory / f"{key}.o"
    cached.write_bytes(b"original")
    (cache.directory / f"{key}.json").write_bytes(b"{}")
    destination = tmp_path / "entry.o"

    if read_error:
        def fail(_):
            raise OSError("interrupted read")

        monkeypatch.setattr(cache, "_file_digest", fail)
    status = cache.restore(key, destination, "0" * 64)
    assert status == ("unreadable-entry" if read_error else "object-checksum-mismatch")
    assert not destination.exists()
    destination.write_bytes(b"replacement")
    assert cached.read_bytes() == b"original"


def test_restoring_over_an_existing_link_leaves_the_previous_object_alone(tmp_path):
    cache = _ObjectCache(tmp_path / "cache", subprocess.run, target="host")
    key = "f" * 64
    old = cache.directory / "previous.o"
    old.write_bytes(b"old")
    destination = tmp_path / "entry.o"
    os.link(old, destination)
    cached = cache.directory / f"{key}.o"
    cached.write_bytes(b"new")
    (cache.directory / f"{key}.json").write_bytes(b"{}")
    assert cache.restore(key, destination, cache._file_digest(cached)) == "hit"
    assert old.read_bytes() == b"old"
    assert destination.read_bytes() == b"new"


@pytest.mark.parametrize("jobs", [1, 2])
def test_native_diagnostics_and_outputs_follow_the_plan_even_when_large_units_start_first(tmp_path, monkeypatch, jobs):
    builder = NativePlanBuilder()
    commands = [
        (["cc", name], tmp_path / f"{name}.c", tmp_path / f"{name}.o") for name in ("first", "large", "cached")
    ]
    prepared = [None, None, CacheProbe(key="ready")]
    priority = [1, 0, 2]
    second = threading.Event()

    def compile_unit(cache, command, source, output, probe, prelude):
        name = command[-1]
        if name == "large":
            second.set()
        if jobs > 1 and name == "first":
            assert second.wait(timeout=10)
        return NativeCompileResult(name, command, str(output))

    monkeypatch.setattr(builder, "_compile", compile_unit)
    results = builder._compile_units(commands, prepared, {}, None, priority, jobs)
    assert [unit.source for unit in results] == ["first", "large", "cached"]
    second.clear()

    def diagnose(*args):
        result = compile_unit(*args)
        raise NativePlanError(result.source)

    monkeypatch.setattr(builder, "_compile", diagnose)
    with pytest.raises(NativePlanError, match=r"^first$"):
        builder._compile_units(commands, prepared, {}, None, priority, jobs)
