"""End-to-end compilation, headless layout, multi-repo discovery, undo/redo,
MCP, and session-trace tests for the `btrc-goals` native dashboard (`src/tools/goals/`).
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from tests.harness.toolchains import C_COMPILE_TIMEOUT, RUN_TIMEOUT, TRANSPILE_TIMEOUT
from tests.unit.python.telemetry_samples import telemetry_samples as telemetry_samples

REPO = Path(__file__).resolve().parents[3]
GOALS_PKG_DIR = REPO / "src" / "tools" / "goals"
GOALS_MAIN = GOALS_PKG_DIR / "Main.btrc"


def _repo_env(extra: dict[str, str] | None = None) -> dict[str, str]:
    env = os.environ.copy()
    env["PYTHONPATH"] = str(REPO)
    env["BTRC_HOME"] = str(REPO / "src")
    env["BTRC_GUI_BACKGROUND"] = "1"
    env["NO_COLOR"] = "1"
    if extra:
        env.update(extra)
    return env


def _compile_btrc_goals(output_dir: Path) -> tuple[Path, subprocess.CompletedProcess[str]]:
    output_dir.mkdir(parents=True, exist_ok=True)
    generated_c = output_dir / "btrc-goals.c"
    link_plan = output_dir / "btrc-goals.plan.json"
    binary = output_dir / ("btrc-goals.exe" if os.name == "nt" else "btrc-goals")
    env = _repo_env()

    transpile = subprocess.run(
        [
            sys.executable,
            "-m",
            "src.compiler.python.main",
            "--strict-imports",
            "--no-cache",
            "--emit-link-plan",
            str(link_plan),
            str(GOALS_MAIN),
            "-o",
            str(generated_c),
        ],
        cwd=REPO,
        env=env,
        capture_output=True,
        text=True,
        check=False,
        timeout=TRANSPILE_TIMEOUT,
    )
    assert transpile.returncode == 0, f"btrcpy failed:\n{transpile.stdout}\n{transpile.stderr}"

    link = subprocess.run(
        [
            sys.executable,
            "-P",
            "-m",
            "src.runtime.link_plan.native_plan",
            "--plan",
            str(link_plan),
            "--generated-c",
            str(generated_c),
            "--output",
            str(binary),
            "--compile-flag",
            "-Wall",
            "--compile-flag",
            "-Wextra",
        ],
        cwd=REPO,
        env=env,
        capture_output=True,
        text=True,
        check=False,
        timeout=C_COMPILE_TIMEOUT,
    )
    assert link.returncode == 0, f"btrc-native-plan failed:\n{link.stdout}\n{link.stderr}"
    assert binary.is_file()
    return binary, link


@pytest.fixture(scope="module")
def btrc_goals_compile(tmp_path_factory: pytest.TempPathFactory) -> tuple[Path, subprocess.CompletedProcess[str]]:
    return _compile_btrc_goals(tmp_path_factory.mktemp("btrc-goals-bin"))


@pytest.fixture(scope="module")
def btrc_goals_bin(btrc_goals_compile: tuple[Path, subprocess.CompletedProcess[str]]) -> Path:
    return btrc_goals_compile[0]


def _write_goals(path: Path, app: str, action: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        f"""schema = 1
app = "{app}"
version = "0.1.0"

[scale]
target = "1000 items"
items = 1000

[budget]
frame_ms = 8.33
first_frame_ms = 100.0
memory_mb = 512.0
zero_alloc_frame = true

[[goal]]
id = "core-flow"
title = "Core Workflow"
priority = "p0"
journeys = ["main-journey"]

[[journey]]
id = "main-journey"
title = "Main Journey"
actions = ["{action}"]
variants = ["default"]

[[action]]
id = "{action}"
title = "Primary Action"
command = "{action}"
kind = "edit"
undoable = true
""",
        encoding="utf-8",
    )


def test_btrc_goals_compiles_cleanly_and_is_formatted(
    btrc_goals_compile: tuple[Path, subprocess.CompletedProcess[str]],
) -> None:
    binary, link = btrc_goals_compile
    assert "warning:" not in link.stderr.lower(), link.stderr

    fmt = subprocess.run(
        [sys.executable, "-m", "src.tools.formatter", "check", "--diff", str(GOALS_PKG_DIR)],
        cwd=REPO,
        env=_repo_env(),
        capture_output=True,
        text=True,
        check=False,
        timeout=RUN_TIMEOUT,
    )
    assert fmt.returncode == 0, f"btrc-format check failed:\n{fmt.stdout}\n{fmt.stderr}"

    help_res = subprocess.run(
        [str(binary), "--help"],
        cwd=REPO,
        env=_repo_env(),
        capture_output=True,
        text=True,
        check=False,
        timeout=RUN_TIMEOUT,
    )
    assert help_res.returncode == 0
    assert "--headless-verify" in help_res.stdout


def test_btrc_goals_headless_verify_multi_repo_and_single_repo(
    btrc_goals_bin: Path, tmp_path: Path, telemetry_samples: Path
) -> None:
    projects = tmp_path / "Projects"
    _write_goals(projects / "org-alpha" / "photoapp" / "goals.toml", "photoapp", "photo.rate")
    _write_goals(projects / "org-beta" / "dawapp" / "goals.toml", "dawapp", "track.add")
    # Ignored build/ directory must never be discovered as a repo.
    _write_goals(projects / "build" / "ignored" / "goals.toml", "ignored", "noop.run")

    db_path = tmp_path / "telemetry.btrc-events"
    shutil.copyfile(telemetry_samples / "photo.btrc-events", db_path)

    multi = subprocess.run(
        [str(btrc_goals_bin), "--headless-verify", "--save-roundtrip", "--json", "--db", str(db_path), str(projects)],
        cwd=tmp_path,
        env=_repo_env(),
        capture_output=True,
        text=True,
        check=False,
        timeout=RUN_TIMEOUT,
    )
    assert multi.returncode == 0, f"headless-verify failed:\n{multi.stdout}\n{multi.stderr}"
    data = json.loads(multi.stdout)
    assert data["ok"] is True
    assert data["repoCount"] == 2
    assert data["repos"] == ["org-alpha/photoapp", "org-beta/dawapp"]
    assert data["editRoundTripOk"] is True
    assert data["undoRedoOk"] is True
    assert data["saveDiskOk"] is True
    assert data["mcpOk"] is True
    assert data["sessionTabOk"] is True
    assert data["layout"]["passed"] is True
    assert len(data["layout"]["viewports"]) == 3
    for vp in data["layout"]["viewports"]:
        assert vp["passed"] is True, vp
        assert vp["overlaps"] == 0
        assert vp["outOfBounds"] == 0
        assert vp["hitTargetViolations"] == 0
        assert vp["truncations"] == 0
    assert data["sessionCount"] == 1
    assert data["activeTrace"]["sessionId"] == "s-photo-1"
    assert data["activeTrace"]["eventCount"] == 3
    assert data["activeTrace"]["errorCount"] == 1
    assert data["activeTrace"]["hitchCount"] == 1

    # Single-repo mode also discovers direct goals.toml cleanly.
    single = subprocess.run(
        [
            str(btrc_goals_bin),
            "--headless-verify",
            "--json",
            "--db",
            str(db_path),
            str(projects / "org-alpha" / "photoapp"),
        ],
        cwd=tmp_path,
        env=_repo_env(),
        capture_output=True,
        text=True,
        check=False,
        timeout=RUN_TIMEOUT,
    )
    assert single.returncode == 0, single.stderr
    single_data = json.loads(single.stdout)
    assert single_data["ok"] is True
    assert single_data["repoCount"] == 1
    assert single_data["repos"] == ["photoapp"]
