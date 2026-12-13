"""The flake's `lib`: the package builder, the sources helper, the VM test and the testkit package.

The two flake checks build and run them (`build-package` in ci.yml's release
job, `vm-test` in its own job, which needs KVM). What can be read without Nix
is checked here: the package holds what it exports, a scenario reaches it by
one name, and the VM check is a job a machine of the owner's reproduces.
"""

from __future__ import annotations

import re
import sys
import tomllib
from pathlib import Path

REPO = Path(__file__).resolve().parents[3]
if str(REPO / ".github" / "ci") not in sys.path:
    sys.path.insert(0, str(REPO / ".github" / "ci"))

from local import LocalJobs
from tiers import TierManifest

LIBRARY = REPO / "nix" / "lib"
TESTKIT = REPO / "src" / "tools" / "testkit"
FLAKE = (REPO / "flake.nix").read_text(encoding="utf-8")
IMPORT = re.compile(r"^import\s+([^;\s]+)\s*;?\s*$", re.MULTILINE)


def _imports(source: Path) -> list[str]:
    return IMPORT.findall(source.read_text(encoding="utf-8"))


def test_the_testkit_exports_every_module_it_holds() -> None:
    manifest = tomllib.loads((TESTKIT / "btrc.toml").read_text(encoding="utf-8"))
    modules = sorted(source.stem for source in TESTKIT.glob("*.btrc"))

    assert manifest["package"]["exports"] == modules
    assert {"Check", "TestDirectory", "CommandLog", "OwnedProcess", "Lab", "Guest", "Framebuffer"} <= set(modules)
    # The one native header belongs to the module that reads the screen.
    assert [(binding["module"], binding["header"]) for binding in manifest["native"]["bindings"]] == [
        ("Framebuffer", "vnc.h")
    ]
    assert (TESTKIT / "vnc.h").is_file()


def test_the_testkit_is_one_package_that_reaches_only_itself_and_the_stdlib() -> None:
    for source in sorted(TESTKIT.glob("*.btrc")):
        for name in _imports(source):
            if name.startswith("Library."):
                continue
            assert re.fullmatch(r"\./[A-Z][A-Za-z0-9]*\.btrc", name), f"{source.name} imports {name}"
            assert (TESTKIT / name).is_file(), f"{source.name} imports {name}"


def test_a_scenario_imports_the_testkit_by_its_package_name() -> None:
    scenario = REPO / "tests/native/vm_test/Reboot.btrc"
    helper = (LIBRARY / "with-testkit.nix").read_text(encoding="utf-8")

    assert "testkit.Lab" in _imports(scenario)
    assert not [name for name in _imports(scenario) if name.startswith(".")]
    # The name a scenario writes is the dependency the placed manifest declares.
    assert 'testkit = { path = "${at}" }' in helper
    assert 'at ? "testkit"' in helper
    assert "cp -r ${../../src/tools/testkit}" in helper


def test_the_flake_offers_the_builder_the_sources_and_the_vm_test() -> None:
    library = FLAKE.split("\n      lib = {\n", 1)[1].split("\n      };\n", 1)[0]

    for function, file in (
        ("buildPackageWith", "build-package.nix"),
        ("sources", "sources.nix"),
        ("withTestkit", "with-testkit.nix"),
        ("vmTest", "vm-test.nix"),
    ):
        assert re.search(rf"\b{function} = ", library), function
        assert f"./nix/lib/{file}" in library, file
        assert (LIBRARY / file).is_file()
    assert "buildPackage = pkgs: self.lib.buildPackageWith { inherit pkgs; };" in library
    assert "testkit = ./src/tools/testkit;" in library
    # The compiler and the plan builder are this flake's own, for the system that builds.
    assert library.count("self.packages.${pkgs.stdenv.buildPlatform.system}.") == 2


def test_the_builder_takes_the_arguments_its_callers_pass() -> None:
    builder = (LIBRARY / "build-package.nix").read_text(encoding="utf-8")
    arguments = builder.split("{ pkgs, btrcpy, btrc-native-plan ? null }:\n", 1)[1].split("}:", 1)[0]

    assert arguments.startswith("{ name, src, programs, buildInputs ? []")
    for optional in (
        "buildInputs",
        "runtimeInputs",
        "linkFlags",
        "linkPlan",
        "nativeBuildInputs",
        "env",
        "wrapperArgs",
        "postInstall",
    ):
        assert f"{optional} ? " in arguments, optional
    assert "linkPlan ? (btrc-native-plan != null && linkFlags == [])" in arguments


def test_both_checks_are_built_and_the_vm_check_is_a_local_job() -> None:
    checks = FLAKE.split("\n      checks = eachSystem", 1)[1]
    linux_only = checks.split("lib.optionalAttrs pkgs.stdenv.hostPlatform.isLinux", 1)[1]

    assert "build-package = let" in checks.split("lib.optionalAttrs pkgs.stdenv.hostPlatform.isLinux", 1)[0]
    assert "vm-test = self.lib.vmTest pkgs {" in linux_only

    entries = {entry.job: entry for entry in LocalJobs(TierManifest.load()).entries() if entry.workflow == "ci.yml"}
    job = entries["vm-test"]
    assert job.platform == "linux-x86_64" and job.name == "CI / vm-test"
    # The hosted runner's KVM permission step is provisioning; the job is the build.
    assert job.steps == ("nix build .#checks.x86_64-linux.vm-test --no-link --print-build-logs",)


def test_framebuffer_ocr_inverts_dark_colored_buttons_and_falls_back(tmp_path: Path) -> None:
    """Regression test for btr-apps/btrc#313: dark-mode red/blue buttons OCR via 2x 255-min(R,G,B)."""
    import os
    import shutil
    import subprocess
    import sys

    import pytest

    if os.name != "posix":
        pytest.skip("POSIX mock OCR script test")

    # Prepare a consumer project importing btrc_testkit's FramebufferOcr (no libvncclient needed).
    proj = tmp_path / "ocr-probe"
    shutil.copytree(TESTKIT, proj / "testkit")
    (proj / "btrc.toml").write_text(
        """manifest-version = 1

[package]
name = "ocr_probe"

[dependencies]
testkit = { path = "testkit" }
""",
        encoding="utf-8",
    )

    # Fake OCR tool: misses button text on dark RGB PPM, recognizes it on bright inverted 2x PPM.
    fake_ocr = tmp_path / "fake-tesseract"
    fake_ocr.write_text(
        f"""#!{sys.executable}
import sys
from pathlib import Path

ppm = Path(sys.argv[1]).read_bytes()
# Parse P6 header: magic, width height, maxval
parts = []
idx = 0
while len(parts) < 4:
    while ppm[idx:idx + 1] in (b" ", b"\\t", b"\\r", b"\\n"):
        idx += 1
    if ppm[idx:idx + 1] == b"#":
        idx = ppm.index(b"\\n", idx) + 1
        continue
    end = idx
    while end < len(ppm) and ppm[end:end + 1] not in (b" ", b"\\t", b"\\r", b"\\n"):
        end += 1
    parts.append(ppm[idx:end].decode("ascii"))
    idx = end
idx += 1  # single whitespace after maxval
w, h = int(parts[1]), int(parts[2])
pixels = ppm[idx:]
# Compute average red/green/blue mean luminance on the frame.
bright_pixels = sum(1 for i in range(0, len(pixels), 3) if pixels[i] > 180 and pixels[i + 1] > 180 and pixels[i + 2] > 180)
dark_pixels = sum(1 for i in range(0, len(pixels), 3) if pixels[i] < 20 and pixels[i + 1] < 20 and pixels[i + 2] < 20)
if w == 64 and h == 32 and bright_pixels > (w * h) // 2 and dark_pixels > 0:
    print("Block Always Allow Allow Once")
else:
    print("header text only")
""",
        encoding="utf-8",
    )
    fake_ocr.chmod(0o755)

    raw_ppm = tmp_path / "frame.ppm"
    program = proj / "Main.btrc"
    program.write_text(
        f"""import Library.Media.Image.Pixels;
import Library.System.FileSystem;
import testkit.FramebufferOcr;

int main() {{
\tvar frame = Image(32, 16);
\t// Dark GTK4/libadwaita window background (#1E1E1E).
\tframe.fill(RGBA(0x1E, 0x1E, 0x1E, 255));
\t// Destructive red button (#D6362E) with white text pixels.
\tframe.fillRect(2, 4, 8, 8, RGBA(0xD6, 0x36, 0x2E, 255));
\tframe.fillRect(4, 6, 4, 4, RGBA(255, 255, 255, 255));
\t// Neutral dark button (#3A3A3E) with white text pixels.
\tframe.fillRect(12, 4, 8, 8, RGBA(0x3A, 0x3A, 0x3E, 255));
\tframe.fillRect(14, 6, 4, 4, RGBA(255, 255, 255, 255));
\t// Primary blue button (#0A84FF) with white text pixels.
\tframe.fillRect(22, 4, 8, 8, RGBA(0x0A, 0x84, 0xFF, 255));
\tframe.fillRect(24, 6, 4, 4, RGBA(255, 255, 255, 255));

\tvar dark = FramebufferOcr.prepareDarkText(frame);
\tif (dark.width != 64 || dark.height != 32) {{ return 1; }}
\t// Dark surface (#1E1E1E, min=30 -> 225) becomes bright paper.
\tif (dark.pixel(0, 0).red < 220) {{ return 2; }}
\t// Red button (#D6362E, min=46 -> 209) becomes bright paper.
\tif (dark.pixel(5, 9).red < 200) {{ return 3; }}
\t// Blue button (#0A84FF, min=10 -> 245) becomes bright paper.
\tif (dark.pixel(45, 9).red < 240) {{ return 4; }}
\t// White text (#FFFFFF, min=255 -> 0) becomes black ink on all three buttons.
\tif (dark.pixel(11, 15).red > 5) {{ return 5; }}
\tif (dark.pixel(31, 15).red > 5) {{ return 6; }}
\tif (dark.pixel(51, 15).red > 5) {{ return 7; }}

\tif (!ImageIO.savePpm(frame, "{raw_ppm.as_posix()}")) {{ return 8; }}
\tstring out = FramebufferOcr.readText(frame, "{raw_ppm.as_posix()}", "Allow Once", "{fake_ocr.as_posix()}");
\tif (!out.contains("Allow Once")) {{ return 9; }}
\tif (FileSystem.exists(FramebufferOcr.darkPassPath("{raw_ppm.as_posix()}"))) {{ return 10; }}
\treturn 0;
}}
""",
        encoding="utf-8",
    )

    generated_c = tmp_path / "ocr_probe.c"
    plan = tmp_path / "ocr_probe.plan.json"
    binary = tmp_path / "ocr_probe"
    env = {**os.environ, "PYTHONPATH": str(REPO), "BTRC_HOME": str(REPO / "src")}

    transpile = subprocess.run(
        [
            sys.executable,
            "-m",
            "src.compiler.python.main",
            "--strict-imports",
            "--no-cache",
            "--emit-link-plan",
            str(plan),
            str(program),
            "-o",
            str(generated_c),
        ],
        cwd=REPO,
        env=env,
        capture_output=True,
        text=True,
        check=False,
        timeout=120,
    )
    assert transpile.returncode == 0, f"{transpile.stdout}\n{transpile.stderr}"

    link = subprocess.run(
        [
            sys.executable,
            "-P",
            "-m",
            "src.runtime.link_plan.native_plan",
            "--plan",
            str(plan),
            "--generated-c",
            str(generated_c),
            "--output",
            str(binary),
        ],
        cwd=REPO,
        env=env,
        capture_output=True,
        text=True,
        check=False,
        timeout=120,
    )
    assert link.returncode == 0, f"{link.stdout}\n{link.stderr}"

    ran = subprocess.run([str(binary)], capture_output=True, text=True, check=False, timeout=30)
    assert ran.returncode == 0, f"exit={ran.returncode}\n{ran.stdout}\n{ran.stderr}"
