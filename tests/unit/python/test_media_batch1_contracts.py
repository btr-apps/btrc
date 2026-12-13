"""Batch 1 contracts: shared TaskScheduler, mixed-axis prefilter resize, EXIF thumbnail decode, lock-free stream pin, and router steady-state fast path."""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from tests.harness.toolchains import HOST_C_COMPILERS

ROOT = Path(__file__).resolve().parents[3]
FIXTURE = ROOT / "tests" / "unit" / "btrc" / "fixtures" / "MediaBatch1Contracts.btrc"


def _clean_env() -> dict[str, str]:
    return {
        key: value
        for key, value in os.environ.items()
        if key not in {"SDKROOT", "DEVELOPER_DIR"}
    }


def _build_from_plan(
    plan_path: Path, generated_c: Path, output: Path, *, sanitize: bool
) -> None:
    plan = json.loads(plan_path.read_text())
    env = _clean_env()
    includes = [f"-I{directory}" for directory in plan.get("include-directories", [])]
    defines: list[str] = []
    for item in plan.get("defines", []):
        if isinstance(item, dict):
            name = item["name"]
            value = item.get("value")
            defines.append(f"-D{name}={value}" if value else f"-D{name}")
        else:
            defines.append(f"-D{item}")
    san_flags = (
        [
            "-fsanitize=address,undefined",
            "-fno-sanitize-recover=all",
            "-fno-omit-frame-pointer",
        ]
        if sanitize
        else []
    )
    c_compiler = (
        "/usr/bin/clang"
        if sys.platform == "darwin"
        else (HOST_C_COMPILERS[0] if HOST_C_COMPILERS else "cc")
    )
    cxx_compiler = "/usr/bin/clang++" if sys.platform == "darwin" else "c++"
    units = [
        {"path": str(generated_c), "language": "c", "standard": "c11"},
        *plan.get("units", []),
    ]
    objects: list[str] = []
    for index, unit in enumerate(units):
        src = Path(unit["path"])
        lang = unit.get("language", "c")
        std = unit.get("standard") or ("c11" if lang in ("c", "objc") else "c++17")
        compiler = cxx_compiler if lang in ("cpp", "c++", "objcxx") else c_compiler
        extra = (
            ["-fobjc-arc"]
            if lang in ("objc", "objcxx") or src.suffix in (".m", ".mm")
            else []
        )
        obj = output.parent / f"batch1_{index}.o"
        built = subprocess.run(
            [
                compiler,
                f"-std={std}",
                "-O2",
                *san_flags,
                "-c",
                *extra,
                *includes,
                *defines,
                str(src),
                "-o",
                str(obj),
            ],
            cwd=ROOT,
            env=env,
            capture_output=True,
            text=True,
            timeout=120,
        )
        assert built.returncode == 0, f"{src}:\n{built.stderr}"
        objects.append(str(obj))
    frameworks: list[str] = []
    for fw in plan.get("frameworks", []):
        name = fw if isinstance(fw, str) else fw["name"]
        frameworks.extend(["-framework", name])
    linker = (
        cxx_compiler
        if plan.get("linker-language") in ("cpp", "c++", "objcxx")
        else c_compiler
    )
    linked = subprocess.run(
        [
            linker,
            *san_flags,
            *objects,
            *frameworks,
            "-pthread",
            "-lm",
            "-o",
            str(output),
        ],
        cwd=ROOT,
        env=env,
        capture_output=True,
        text=True,
        timeout=120,
    )
    assert linked.returncode == 0, linked.stderr


@pytest.mark.skipif(not HOST_C_COMPILERS, reason="requires a C compiler")
@pytest.mark.parametrize("sanitize", [False, True])
def test_media_batch1_contracts(tmp_path: Path, sanitize: bool) -> None:
    generated = tmp_path / "MediaBatch1Contracts.c"
    plan = tmp_path / "MediaBatch1Contracts.json"
    executable = tmp_path / (
        "MediaBatch1Contracts-san" if sanitize else "MediaBatch1Contracts"
    )
    transpiled = subprocess.run(
        [
            sys.executable,
            "-m",
            "src.compiler.python.main",
            "--no-cache",
            str(FIXTURE),
            "--emit-link-plan",
            str(plan),
            "-o",
            str(generated),
        ],
        cwd=ROOT,
        capture_output=True,
        text=True,
        timeout=120,
    )
    assert transpiled.returncode == 0, transpiled.stderr
    _build_from_plan(plan, generated, executable, sanitize=sanitize)
    (tmp_path / "take.bin").write_bytes(b"PCM!" + bytes([0, 128, 192]) * 64)
    ran = subprocess.run(
        [str(executable)],
        cwd=tmp_path,
        env=_clean_env(),
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert ran.returncode == 0, ran.stdout + ran.stderr
    assert ran.stdout == "PASS MediaBatch1Contracts\n"
    assert ran.stderr == ""
