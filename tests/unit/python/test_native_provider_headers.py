"""Scoped native header dependencies in the executable builder."""

import json
import subprocess
from pathlib import Path

import pytest

from src.compiler.python.frontend.packages import NativeLinkPlan, PackageTarget
from src.runtime.link_plan.native_plan import NativePlanBuilder, NativePlanError, NativePlanReader
from tests.harness.toolchains import RUN_TIMEOUT


@pytest.fixture
def providers(tmp_path):
    include = tmp_path / "protocol" / "include"
    include.mkdir(parents=True)
    header = include / "Transport.h"
    header.write_text("#define TRANSPORT_VERSION 5\n")
    plan = NativeLinkPlan(PackageTarget.parse(None)).as_dict()
    for name in ("engine", "host", "other"):
        directory = tmp_path / name
        directory.mkdir()
        source = directory / f"{name}.c"
        reads = name != "other"
        source.write_text(
            ("#include <Transport.h>\n" if reads else "")
            + f"int {name}(void) {{ return {'TRANSPORT_VERSION' if reads else '0'}; }}\n"
        )
        edges = {"abi": "protocol"} if reads else {}
        plan["packages"].append({"name": name, "root": str(directory), "dependencies": edges})
        plan["units"].append({"package": name, "language": "c", "path": str(source), "standard": "c11"})
        if reads:
            plan["headers"].append({"package": "protocol", "path": str(header), "consumer": name})
    plan["packages"].append({"name": "protocol", "root": str(include.parent), "dependencies": {}})
    return plan, header


def write_plan(path, plan):
    path.write_text(json.dumps(plan, ensure_ascii=False, sort_keys=True, separators=(",", ":")) + "\n")
    return path


def test_header_paths_never_become_global(tmp_path, providers):
    plan, header = providers
    parsed = NativePlanReader().read(write_plan(tmp_path / "all.json", plan))
    assert not parsed.include_directories
    assert parsed.provider_includes("engine") == parsed.provider_includes("host") == [f"-I{header.parent}"]
    assert not parsed.provider_includes("other")


def test_legacy_plan_keeps_unscoped_header_shape(tmp_path, providers):
    plan, _ = providers
    host = PackageTarget.parse(None)
    del plan["toolchain"]
    plan.update(schema=1, target={"arch": host.architecture, "os": host.operating_system})
    path = tmp_path / "legacy.json"
    with pytest.raises(NativePlanError, match="must contain exactly package, path"):
        NativePlanReader().read(write_plan(path, plan))
    header = plan["headers"][0]
    del header["consumer"]
    plan["headers"] = [header]
    assert not NativePlanReader().read(write_plan(path, plan)).provider_headers


def test_scoped_directory_requires_the_full_set_per_consumer(tmp_path, providers):
    plan, header = providers
    sibling = header.with_name("Version.inc")
    sibling.touch()
    path = tmp_path / "both.json"
    plan["headers"].append(dict(plan["headers"][0], path=str(sibling)))
    with pytest.raises(NativePlanError, match="unrequested entries for host"):
        NativePlanReader().read(write_plan(path, plan))
    plan["headers"].append(dict(plan["headers"][1], path=str(sibling)))
    parsed = NativePlanReader().read(write_plan(path, plan))
    assert parsed.provider_includes("engine") == parsed.provider_includes("host") == [f"-I{header.parent}"]


def test_separate_executables_track_their_provider_inputs(tmp_path, providers):
    plan, header = providers

    def build(name):
        payload = dict(plan)
        payload["packages"] = [
            row for row in plan["packages"] if row["name"] == name or (name != "other" and row["name"] == "protocol")
        ]
        payload["headers"] = [row for row in plan["headers"] if row["consumer"] == name]
        payload["units"] = [row for row in plan["units"] if row["package"] == name]
        folder = tmp_path / name
        source = folder / "main.c"
        if not source.exists():
            source.write_text(
                f'#include <stdio.h>\nint {name}(void);\nint main(void) {{ printf("%d", {name}()); return 0; }}\n'
            )
        output = folder / "program"
        report = NativePlanBuilder().build(
            plan_path=write_plan(folder / "plan.json", payload),
            generated_c=source,
            output=output,
            object_cache=tmp_path / "cache",
        )
        result = subprocess.run([str(output)], check=True, capture_output=True, text=True, timeout=RUN_TIMEOUT)
        units = {Path(unit.source).name: unit for unit in report.units}
        flag = f"-I{header.parent}"
        assert flag not in units["main.c"].command
        native = units[f"{name}.c"]
        assert (flag in native.command) == (name != "other")
        return result.stdout, native.cache_status

    for provider in ("engine", "host", "other"):
        assert build(provider)[0] == ("0" if provider == "other" else "5")
    header.write_text("#define TRANSPORT_VERSION 6\n")
    for provider in ("engine", "host"):
        version, status = build(provider)
        assert version == "6" and status != "hit"
    assert build("other") == ("0", "hit")


@pytest.mark.parametrize(
    ("fault", "message"),
    [
        ("no-edge", "direct dependency"),
        ("wrong-owner", "escapes package root"),
        ("no-unit", "native consumer"),
        ("implementation", "header-only"),
        ("global", "private to one package"),
        ("ordinary", "private to one package"),
        ("sibling", "unrequested entries"),
        ("nested", "nested package"),
        ("ambiguous", "ambiguous provider header"),
        ("traversal", "canonical provider header"),
        ("duplicate", "duplicates"),
        ("order", "sorted"),
    ],
)
def test_invalid_provider_visibility(tmp_path, providers, fault, message):
    plan, header = providers
    first = plan["headers"][0]
    if fault == "no-edge":
        plan["packages"][0]["dependencies"].clear()
    elif fault == "wrong-owner":
        first["package"] = "other"
    elif fault == "no-unit":
        plan["units"].pop(0)
    elif fault == "implementation":
        plan["packages"][-1]["dependencies"]["extra"] = "other"
    elif fault == "global":
        plan["include-directories"].append({"package": "protocol", "path": str(header.parent)})
    elif fault == "ordinary":
        plan["headers"].insert(0, {"package": "protocol", "path": str(header)})
    elif fault == "nested":
        (header.parent / "btrc.toml").touch()
    elif fault == "sibling":
        (header.parent / "Other.h").touch()
    elif fault == "ambiguous":
        second = header.parent.parent / "second" / header.name
        second.parent.mkdir()
        second.touch()
        plan["headers"].append(dict(first, path=str(second)))
    elif fault == "traversal":
        plan["headers"][-1]["path"] = str(header.parent / ".." / "include" / header.name)
    elif fault == "duplicate":
        plan["headers"].insert(0, first)
    elif fault == "order":
        plan["headers"].reverse()
    with pytest.raises(NativePlanError, match=message):
        NativePlanReader().read(write_plan(tmp_path / "invalid.json", plan))
