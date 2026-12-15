"""Executable section GC for plans that carry the modular compiler's complete root set."""

from __future__ import annotations

import json
import shutil
import subprocess
import sys
from dataclasses import replace
from pathlib import Path

import pytest

from src.compiler.python.frontend.packages import NativeLinkPlan, PackageTarget
from src.runtime.link_plan.native_plan import ModularSections, NativePlanBuilder, NativePlanError, NativePlanReader
from tests.harness.toolchains import TOOL_TIMEOUT, host_c_compiler


def test_module_roots_require_an_explicit_complete_plan(tmp_path: Path) -> None:
    prefix = str(tmp_path / "source")
    names = ("unit-1",)
    sources = ("int publicData = 1;\n",)
    (tmp_path / "source.unit-1.c").write_text(sources[0])
    path = tmp_path / "plan.json"
    empty = NativeLinkPlan.empty()
    packed = empty.with_emitted_units(prefix, names, sources)
    for roots in (None, (), ("publicData",)):
        plan = replace(packed, module_roots=roots)
        encoded = plan.canonical_json()
        assert ("module-roots" in plan.as_dict()) == (roots is not None)
        assert empty.with_cached_artifacts(encoded, names, prefix, sources) == plan
        path.write_text(encoded)
        assert NativePlanReader().read(path).module_roots == roots

    for malformed in (["b", "a"], ["a", "a"], ["a,-lbad"], ["-flag"], [1], None):
        payload = {**packed.as_dict(), "module-roots": malformed}
        text = json.dumps(payload, sort_keys=True, separators=(",", ":")) + "\n"
        path.write_text(text)
        assert empty.with_cached_artifacts(text, names, prefix, sources) is None
        with pytest.raises(NativePlanError):
            NativePlanReader().read(path)

    for payload in (packed.as_dict(), empty.as_dict()):
        payload.pop("emitted-unit-digests", None)
        payload["module-roots"] = []
        path.write_text(json.dumps(payload, sort_keys=True, separators=(",", ":")) + "\n")
        with pytest.raises(NativePlanError, match="module-roots requires"):
            NativePlanReader().read(path)


def test_section_flags_follow_target_and_final_output(tmp_path: Path) -> None:
    prefix = str(tmp_path / "source")
    (tmp_path / "source.unit-1.c").write_text("int state;\n")
    path = tmp_path / "plan.json"
    sections = ("-ffunction-sections", "-fdata-sections")
    macho = ModularSections(link_flags=("-Wl,-dead_strip", "-Wl,-u,_api", "-Wl,-u,_state"))
    gnu = ModularSections(sections, ("-Wl,--gc-sections", "-Wl,-u,api", "-Wl,-u,state"))
    msvc = ModularSections(sections, ("-Wl,/OPT:REF", "-Wl,/INCLUDE:api", "-Wl,/INCLUDE:state"))
    for target, expected in (
        ("macos-aarch64", macho),
        ("ios-aarch64", macho),
        ("linux-x86_64", gnu),
        ("android-aarch64", gnu),
        ("windows-x86_64", gnu),
        ("windows-aarch64-msvc", msvc),
        ("web-wasm32", ModularSections()),
    ):
        frontend = NativeLinkPlan(PackageTarget.parse(target), exports=("api",), module_roots=("state",))
        path.write_text(frontend.with_emitted_units(prefix, 1, ("int state;\n",)).canonical_json())
        plan = NativePlanReader().read(path)
        assert ModularSections.for_output(plan, "executable") == expected
        for kind in ("static", "shared"):
            assert ModularSections.for_output(plan, kind) == ModularSections()
        assert ModularSections.for_output(replace(plan, module_roots=None), "executable") == ModularSections()


def test_modular_link_retains_data_exports_and_live_tables(tmp_path: Path) -> None:
    """Root-only changes relink cached objects. Static archives keep code for future clients."""
    cc = host_c_compiler()
    nm = shutil.which("nm")
    ar = shutil.which("ar")
    if not cc or not nm or not ar or sys.platform not in {"darwin", "linux"}:
        pytest.skip("needs a Mach-O or ELF host with a C compiler, nm and ar")
    main = tmp_path / "main.c"
    main.write_text(
        """struct ArcType { int (*destroy)(void); };
extern const struct ArcType __btrc_arc_type_Value;
int run(void);
int main(void) { return run() + __btrc_arc_type_Value.destroy() == 42 ? 0 : 1; }
"""
    )
    module = tmp_path / "main.unit-1.c"
    module.write_text(
        """int appState = 19;
int unusedState = 37;
int unusedBody(void) { return unusedState; }
int api(void) { return 11; }
static int initialized;
__attribute__((constructor)) static void start(void) { initialized = 40; }
__attribute__((weak)) int hook(void) { return 2; }
static int release(void) { return hook(); }
struct ArcType { int (*destroy)(void); };
const struct ArcType __btrc_arc_type_Value = {release};
int run(void) { return initialized; }
"""
    )
    path = tmp_path / "plan.json"
    plan = NativeLinkPlan(PackageTarget.parse(None), exports=("api",), module_roots=("appState",))
    plan = plan.with_emitted_units(str(tmp_path / "main"), 1, (module.read_text(),))
    path.write_text(plan.canonical_json())
    builder = NativePlanBuilder()
    output = tmp_path / "example"
    options = dict(plan_path=path, generated_c=main, object_cache=tmp_path / "cache", optimization=0, jobs=1, cc=cc)

    def symbols(file: Path) -> set[str]:
        result = subprocess.run([nm, "-g", str(file)], capture_output=True, text=True, timeout=TOOL_TIMEOUT, check=True)
        return {line.split()[-1].removeprefix("_") for line in result.stdout.splitlines() if line.strip()}

    first = builder.build(output=output, **options)
    subprocess.run([output], check=True, timeout=TOOL_TIMEOUT)
    names = symbols(output)
    assert {"appState", "api", "hook"} <= names
    assert not {"unusedState", "unusedBody"} & names
    warm = builder.build(output=output, **options)
    if first.link_cache_status == "stored":
        assert warm.links == 0

    path.write_text(replace(plan, module_roots=("appState", "unusedState")).canonical_json())
    changed = builder.build(output=output, **options)
    assert changed.links > 0
    retained = "-Wl,-u,_unusedState" if sys.platform == "darwin" else "-Wl,-u,unusedState"
    assert retained not in first.link_command and retained in changed.link_command
    if warm.as_dict()["compiled_units"] == 0:
        assert changed.as_dict()["compiled_units"] == 0
    updated = symbols(output)
    assert "unusedState" in updated and "unusedBody" not in updated
    library = tmp_path / "libexample.a"
    archive = builder.build_library(output=library, ar=ar, **options)
    assert archive.link_command[:2] == [ar, "rcs"]
    assert {"unusedBody", "unusedState"} <= symbols(library)
