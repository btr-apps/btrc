"""Two unrelated app processes consume one ABI provider and generated adapter."""

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from src.runtime.link_plan.native_plan import NativePlanBuilder
from tests.harness.toolchains import RUN_TIMEOUT, TOOL_TIMEOUT
from tests.unit.python.test_native_plan_builder import generated_plan


@pytest.mark.parametrize(
    "source",
    [
        '#include "../value.h"\n',
        '#if __has_include("local.h")\n#endif\n',
        '#define HEADER <stdio.h>\n#include HEADER\n',
        'const char *origin = __FILE__;\n',
        'const char *origin = __FI\\\nLE__;\n',
        'const char *origin = __BASE_FILE__;\n',
        'const char *date = __DATE__;\n',
    ],
)
def test_generated_adapter_with_directory_or_time_inputs_stays_local(source):
    assert not NativePlanBuilder._portable_adapter(source.encode())


@pytest.mark.skipif(os.name != "posix", reason="shared native objects require POSIX ownership")
def test_two_apps_share_only_their_common_provider_inputs(tmp_path):
    package = tmp_path / "sdk"
    package.mkdir()
    provider = package / "provider.c"
    (package / "route.h").write_text('#include "Level.h"\n')
    provider.write_text('#include "route.h"\nint level(void) { return LEVEL; }\n')
    meter = package / "meter.c"
    meter.write_text('#include "Meter.h"\nint meter(void) { return METER; }\n')
    shared = tmp_path / "modules"

    def build(app, *, level=1, offset=2, scale=3, root=shared):
        work = tmp_path / app
        work.mkdir()
        plan = generated_plan(f"int offset(void) {{ return {offset}; }}\n")
        plan["packages"] = [{"dependencies": {}, "name": "Audio", "root": str(package)}]
        plan["units"] = [
            {"package": "Audio", "path": str(path), "language": "c", "standard": "c11"}
            for path in (meter, provider)
        ]
        plan["generated-headers"] = [
            {"name": "Level", "package": "Audio", "source": f"#define LEVEL {level}\n"},
            {"name": "Meter", "package": "Audio", "source": f"#define METER {scale}\n"},
        ]
        (work / "plan.json").write_text(json.dumps(plan))
        (work / "program.c").write_text(
            "int level(void); int offset(void); int meter(void);\n"
            "int main(void) { return level() + offset() + meter(); }\n"
        )
        env = {
            **os.environ,
            "PYTHONPATH": str(Path(__file__).resolve().parents[3]),
            "BTRC_MODULE_CACHE_DIR": str(root),
            "BTRC_NATIVE_DIRECT_RECORDS": "1",
            "BTRC_NATIVE_OBSERVED_COMPILES": "0",
        }
        env.pop("BTRC_POPULATE_STDLIB_OBJECTS", None)
        env.pop("CPATH", None)
        proc = subprocess.run(
            [
                sys.executable,
                "-m",
                "src.runtime.link_plan.native_plan",
                "--plan",
                str(work / "plan.json"),
                "--generated-c",
                str(work / "program.c"),
                "--output",
                str(work / "run"),
                "--object-cache",
                str(work / "objects"),
                "--report-json",
                str(work / "report.json"),
            ],
            cwd=work,
            env=env,
            capture_output=True,
            text=True,
            timeout=TOOL_TIMEOUT,
        )
        assert proc.returncode == 0, proc.stderr
        result = subprocess.run([str(work / "run")], timeout=RUN_TIMEOUT)
        assert result.returncode == level + offset + scale
        rows = json.loads((work / "report.json").read_text())["units"]
        assert rows[0]["cache_status"] != "hit"
        return {Path(row["source"]).name: row["cache_status"] == "hit" for row in rows[1:]}

    cold = {"provider.c": False, "meter.c": False, "adapter-Adapter.source": False}
    warm = dict.fromkeys(cold, True)
    assert build("one") == cold
    assert build("two") == warm
    # A private ABI edit invalidates its transitive reader through route.h.
    # Both native sources still compile against the same complete directory.
    assert build("abi", level=4) == {**warm, "provider.c": False}
    assert build("body", level=4, offset=3) == {**warm, "adapter-Adapter.source": False}
    assert build("meter", level=4, scale=6) == {**warm, "meter.c": False}
    assert build("clean", level=4, offset=3, root=tmp_path / "empty") == cold
    assert build("revert") == warm

    # A hint is optional. Damage can cost an extra compile, never a stale hit.
    hints = list((shared / "native-objects-v1/direct-v1").glob("abi-*.json"))
    assert hints
    for hint in hints:
        hint.write_bytes(b"{")
    assert build("damaged", level=7, scale=9) == {**cold, "adapter-Adapter.source": True}
