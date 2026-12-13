"""The GUI conformance suite's Windows rows: cross-built on Linux or macOS, run on Windows.

On a host with the dev shell, the build tests compile the suite
(tests/native/gui/conformance) for windows-x86_64 and windows-aarch64
through both compilers, plain and under UBSan, the way the shell rows are
built (test_native_ui_shell_windows.py). With BTRC_WIN32_EVIDENCE_DIR set,
each row's executable, the toolkit module built beside it
(btrc-toolkit-winui.dll), and the suite's web bundle are copied into
gui-conformance-<target> there; WebView2 runs directly against the
system Evergreen runtime without shipping WebView2Loader.dll. On Windows, each
case of each published executable runs as its own process. The probe uses UI
Automation and targeted window messages in a private test session on
the win32-native runner or in the local guest (tests/targets/windows/vm.py).
"""

import os
import re
import shutil
import subprocess
import sys
import tomllib
from pathlib import Path

import pytest

from tests.harness.native import BinaryImports, DependencyAudit, NativeBindingPackage
from tests.unit.python import test_native_ui_shell_windows as shell
from tests.unit.python.native_ui_shell_fixtures import transpile

REPO = Path(__file__).resolve().parents[3]
SUITE = REPO / "tests/native/gui/conformance"
CASES = tomllib.loads((SUITE / "cases.toml").read_text(encoding="utf-8"))["case"]
NAMES = [case["name"] for case in CASES]
NEEDS = {case["name"]: case["needs"] for case in CASES if "needs" in case}
# What the Windows provider has of what a case may need: a web view, and no
# FreeType (a font face from a file is FreeType's, which the Windows SDK
# does not carry).
HAS = {"web", "modal", "wheel", "draw"}
WINDOWS_CASES = [name for name in NAMES if name not in NEEDS or NEEDS[name] in HAS]


def suite_name(frontend, target, sanitized):
    return f"gui-conformance-{shell.FRONTENDS[frontend]}-{target}{'-ubsan' if sanitized else ''}.exe"


def published(target):
    evidence = os.environ.get("BTRC_WIN32_EVIDENCE_DIR")
    return Path(evidence) / f"gui-conformance-{target}" if evidence else None


def test_windows_conformance_coverage():
    # The previous Windows selector also omitted the textured draw.
    assert "gpu.texture" in WINDOWS_CASES
    assert set(NAMES) - set(WINDOWS_CASES) == {"font.face"}


def test_windows_conformance_input_stays_in_the_application():
    source = (SUITE / "probes/windows/Win32Input.c").read_text(encoding="utf-8")
    forbidden = (
        "SendInput", "InjectSyntheticPointerInput", "InjectTouchInput", "SetCursorPos", "SetPhysicalCursorPos",
        "keybd_event", "mouse_event", "AttachThreadInput", "SetForegroundWindow", "BringWindowToTop",
    )
    assert not any(name in source for name in forbidden)
    assert "IUIAutomationElement_get_CurrentProcessId" in source
    assert "IUIAutomationElement_get_CurrentNativeWindowHandle" in source
    assert "BtrcWebBrowserProcess" in source


@pytest.mark.parametrize("sanitized", [False, True], ids=["plain", "ubsan"])
@pytest.mark.parametrize("target", sorted(shell.TARGETS))
@pytest.mark.parametrize("frontend", sorted(shell.FRONTENDS))
def test_windows_conformance_builds(tmp_path, request, monkeypatch, frontend, target, sanitized):
    if sys.platform == "win32":
        pytest.skip("cross-builds on a Linux or macOS host with the dev shell; Windows runs the published executables")
    NativeBindingPackage.require_reader()
    shell.cross_environment(target, monkeypatch)
    generated, plan = tmp_path / "Suite.c", tmp_path / "Suite.json"
    result = transpile(SUITE / "Main.btrc", generated, plan, frontend, request, shell.TARGETS[target][0])
    assert result.returncode == 0, result.stderr
    assert "warning:" not in result.stderr.lower(), result.stderr
    executable = shell.link(
        plan, generated, tmp_path / suite_name(frontend, target, sanitized), [], shell.UBSAN if sanitized else []
    )
    target_label = shell.TARGETS[target][0]
    assert DependencyAudit().binary_problems(executable, target_label) == []
    # The toolkit modules the plan builds beside the executable (winui).
    toolkits = sorted(executable.parent.glob("btrc-toolkit-*.dll"))
    assert [path.name for path in toolkits] == ["btrc-toolkit-winui.dll"]
    for module in toolkits:
        assert DependencyAudit().binary_problems(module, target_label) == []
    imports = {name.lower() for name in BinaryImports.read(executable)}
    assert "advapi32.dll" in imports and "webview2loader.dll" not in imports, sorted(imports)
    architecture = "x64" if target == "windows-x64" else "arm64"
    for artifact in (executable, *toolkits):
        binary = artifact.read_bytes()
        assert b"webview2loader" not in binary.lower()
        assert "webview2loader".encode("utf-16le") not in binary.lower()
        assert f"EBWebView\\{architecture}\\EmbeddedBrowserWebView.dll".encode("utf-16le") in binary
        assert b"CreateWebViewEnvironmentWithOptionsInternal" in binary
    directory = published(target)
    if directory is None:
        return
    directory.mkdir(parents=True, exist_ok=True)
    shutil.copy2(executable, directory / executable.name)
    for module in toolkits:
        # Every row of a target publishes a module of the same name: replace
        # it whole, so rows building at once never leave a mixed file.
        staged = directory / f"{module.name}.{os.getpid()}"
        shutil.copy2(module, staged)
        os.replace(staged, directory / module.name)
    stale_loader = directory / "WebView2Loader.dll"
    if stale_loader.exists():
        stale_loader.unlink()
    shutil.copytree(SUITE / "web", directory / "web", dirs_exist_ok=True)


def windows_suite(frontend, target, sanitized):
    if sys.platform != "win32":
        pytest.skip("requires Windows: windows.yml's win32-native job runs the executables the build tests publish")
    directory = published(target)
    if directory is None:
        pytest.skip("BTRC_WIN32_EVIDENCE_DIR names no published Windows conformance executables")
    directory = directory.resolve()
    assert not (directory / "WebView2Loader.dll").exists()
    executable = directory / suite_name(frontend, target, sanitized)
    assert executable.is_file(), sorted(path.name for path in directory.iterdir()) if directory.is_dir() else directory
    return executable, {
        **os.environ,
        "BTRC_UI_PRIVATE_SESSION": "1",
        "BTRC_GUI_BACKGROUND": "1",
        # A hosted runner cannot be watched: the probe says what it found.
        "BTRC_CONFORMANCE_TRACE": "1",
        "BTRC_CONFORMANCE_WEB": str(directory / "web"),
        "UBSAN_OPTIONS": "halt_on_error=1",
    }


def case_failure(executable, name, environment):
    result = shell.run_shell([str(executable), name], environment, 180)
    if result.returncode == 0 and f"CASE {name} PASS" in result.stdout:
        return ""
    toolkit = environment.get("BTRC_UI_TOOLKIT", "automatic")
    return f"{name} on {toolkit} ({executable.name})\n{result.stdout}{result.stderr}"


@pytest.mark.parametrize("sanitized", [False, True], ids=["plain", "ubsan"])
@pytest.mark.parametrize("target", sorted(shell.TARGETS))
@pytest.mark.parametrize("frontend", sorted(shell.FRONTENDS))
@pytest.mark.parametrize("name", WINDOWS_CASES)
def test_windows_conformance_case(name, frontend, target, sanitized):
    executable, environment = windows_suite(frontend, target, sanitized)
    failure = case_failure(executable, name, environment)
    assert not failure, failure


def toolkit_report(executable, environment, choice=""):
    """Runs toolkit.report with BTRC_UI_TOOLKIT set to `choice` ("" for none):
    the exit code, the output, and the TOOLKIT line's name and reason."""
    run = {key: value for key, value in environment.items() if key != "BTRC_UI_TOOLKIT"}
    if choice:
        run["BTRC_UI_TOOLKIT"] = choice
    result = shell.run_shell([str(executable), "toolkit.report"], run, 180)
    output = result.stdout + result.stderr
    line = re.search(r"^TOOLKIT (\w+): (.*)$", result.stdout, flags=re.M)
    return result.returncode, output, (line.group(1), line.group(2).strip()) if line else None


def windows_report_environment():
    environment = {key: value for key, value in os.environ.items() if key != "BTRC_UI_TOOLKIT"}
    environment.update({"BTRC_UI_PRIVATE_SESSION": "1", "BTRC_CONFORMANCE_TRACE": "1", "BTRC_GUI_BACKGROUND": "1"})
    return environment


@pytest.mark.parametrize("toolkit", ["win32", "winui"])
@pytest.mark.parametrize("sanitized", [False, True], ids=["plain", "ubsan"])
@pytest.mark.parametrize("target", sorted(shell.TARGETS))
@pytest.mark.parametrize("frontend", sorted(shell.FRONTENDS))
def test_windows_forced_toolkit(frontend, target, sanitized, toolkit):
    """Qualify each toolkit on WARP in a guest with the Windows App Runtime.

    A forced toolkit must start. Report every failing case in the row so
    control, capture and web failures can be compared between providers.
    """
    executable, environment = windows_suite(frontend, target, sanitized)
    environment.update({"BTRC_UI_TOOLKIT": toolkit, "BTRC_GPU_BACKEND": "d3d12", "BTRC_GPU_D3D12_WARP": "1"})
    code, output, chosen = toolkit_report(executable, environment, toolkit)
    assert code == 0 and "CASE toolkit.report PASS" in output, f"{toolkit} failed to start in {executable.name}\n{output}"
    assert chosen == (toolkit, f"BTRC_UI_TOOLKIT={toolkit}"), output
    failures = []
    for name in WINDOWS_CASES:
        if name == "toolkit.report":
            continue
        failure = case_failure(executable, name, environment)
        if failure:
            failures.append(failure)
    assert not failures, "\n".join(failures)


@pytest.mark.parametrize("target", sorted(shell.TARGETS))
@pytest.mark.parametrize("frontend", sorted(shell.FRONTENDS))
def test_windows_winui_starts_or_says_why(frontend, target):
    """BTRC_UI_TOOLKIT=winui starts WinUI or refuses with the probe's reason,
    and with no choice made the program starts on what that says: WinUI when
    it starts, win32 with WinUI's reason when it does not. The probe takes
    the start's path, so the two never disagree."""
    if sys.platform != "win32":
        pytest.skip("requires Windows: windows.yml's win32-native job runs the executables the build tests publish")
    directory = published(target)
    if directory is None:
        pytest.skip("BTRC_WIN32_EVIDENCE_DIR names no published Windows conformance executables")
    executable = directory.resolve() / suite_name(frontend, target, False)
    assert (executable.parent / "btrc-toolkit-winui.dll").is_file()
    environment = windows_report_environment()
    code, output, chosen = toolkit_report(executable, environment)
    assert code == 0 and "CASE toolkit.report PASS" in output and chosen is not None, output
    linked_code, linked, linked_chosen = toolkit_report(executable, environment, "win32")
    assert linked_code == 0 and "CASE toolkit.report PASS" in linked, linked
    assert linked_chosen == ("win32", "BTRC_UI_TOOLKIT=win32"), linked
    forced_code, forced, forced_chosen = toolkit_report(executable, environment, "winui")
    if forced_code != 0:
        assert "BTRC_UI_TOOLKIT=winui: winui cannot start here: " in forced, forced
        assert chosen[0] == "win32" and "(winui: winui cannot start here: " in chosen[1], output
    else:
        assert "CASE toolkit.report PASS" in forced and forced_chosen == ("winui", "BTRC_UI_TOOLKIT=winui"), forced
        assert chosen[0] == "winui", output


@pytest.mark.parametrize("target", sorted(shell.TARGETS))
@pytest.mark.parametrize("frontend", sorted(shell.FRONTENDS))
def test_windows_winui_falls_back_when_xaml_cannot_start(tmp_path, frontend, target):
    """A program whose resources.pri is broken cannot give XAML the WinUI
    control styles: WinUI's probe fails at XAML's start, so with no choice
    made the program starts on win32 with that reason, and
    BTRC_UI_TOOLKIT=winui refuses with it."""
    if sys.platform != "win32":
        pytest.skip("requires Windows: windows.yml's win32-native job runs the executables the build tests publish")
    directory = published(target)
    if directory is None:
        pytest.skip("BTRC_WIN32_EVIDENCE_DIR names no published Windows conformance executables")
    name = suite_name(frontend, target, False)
    for file in (name, "btrc-toolkit-winui.dll"):
        shutil.copy2(directory.resolve() / file, tmp_path / file)
    (tmp_path / "resources.pri").write_bytes(b"Z" * 4096)
    environment = windows_report_environment()
    code, output, chosen = toolkit_report(tmp_path / name, environment)
    assert code == 0 and "CASE toolkit.report PASS" in output, output
    assert chosen is not None and chosen[0] == "win32", output
    assert chosen[1].startswith("automatic: fallback (winui: winui cannot start here: "), output
    forced_code, forced, _ = toolkit_report(tmp_path / name, environment, "winui")
    assert forced_code != 0 and "BTRC_UI_TOOLKIT=winui: winui cannot start here: " in forced, forced


@pytest.mark.parametrize("target", sorted(shell.TARGETS))
@pytest.mark.parametrize("frontend", sorted(shell.FRONTENDS))
def test_windows_winui_starts_or_says_why(frontend, target):
    """BTRC_UI_TOOLKIT=winui starts WinUI or refuses with the probe's reason;
    with no choice made, a machine without the Windows App Runtime runs on
    win32."""
    if sys.platform != "win32":
        pytest.skip("requires Windows: windows.yml's win32-native job runs the executables the build tests publish")
    directory = published(target)
    if directory is None:
        pytest.skip("BTRC_WIN32_EVIDENCE_DIR names no published Windows conformance executables")
    executable = directory.resolve() / suite_name(frontend, target, False)
    assert (executable.parent / "btrc-toolkit-winui.dll").is_file()
    environment = {key: value for key, value in os.environ.items() if key != "BTRC_UI_TOOLKIT"}
    environment.update({"BTRC_UI_PRIVATE_SESSION": "1", "BTRC_CONFORMANCE_TRACE": "1"})
    automatic = shell.run_shell([str(executable), "toolkit.report"], environment, 180)
    assert automatic.returncode == 0 and "CASE toolkit.report PASS" in automatic.stdout, (
        automatic.stdout + automatic.stderr
    )
    forced = shell.run_shell([str(executable), "toolkit.report"], {**environment, "BTRC_UI_TOOLKIT": "winui"}, 180)
    output = forced.stdout + forced.stderr
    if forced.returncode != 0:
        assert "BTRC_UI_TOOLKIT=winui: winui cannot start here: " in output, output
    else:
        assert "CASE toolkit.report PASS" in output, output


@pytest.mark.parametrize("target", sorted(shell.TARGETS))
@pytest.mark.parametrize("frontend", sorted(shell.FRONTENDS))
def test_windows_shared_frame_builds(tmp_path, request, monkeypatch, frontend, target):
    if sys.platform == "win32":
        pytest.skip("cross-builds on a Linux or macOS host with the dev shell; Windows runs the published executables")
    NativeBindingPackage.require_reader()
    shell.cross_environment(target, monkeypatch)
    source = SUITE.parent / "shared_frame_view"
    generated, plan = tmp_path / "Viewer.c", tmp_path / "Viewer.json"
    result = transpile(source / "Main.btrc", generated, plan, frontend, request, shell.TARGETS[target][0])
    assert result.returncode == 0, result.stderr
    executable = shell.link(plan, generated, tmp_path / f"frame-view-{frontend}.exe", [])
    assert DependencyAudit().binary_problems(executable, shell.TARGETS[target][0]) == []
    sender = tmp_path / "frame-producer.exe"
    subprocess.run(
        [
            "zig",
            "cc",
            "-target",
            f"{shell.TARGETS[target][2]}-windows-gnu",
            "-std=c11",
            "-O1",
            "-Wall",
            "-Wextra",
            "-Werror",
            str(source / "ProducerWindows.c"),
            "-ldxguid",
            "-ld3d11",
            "-ldxgi",
            "-lgdi32",
            "-lole32",
            "-o",
            str(sender),
        ],
        check=True,
        timeout=180,
    )
    directory = published(target)
    if directory:
        directory.mkdir(parents=True, exist_ok=True)
        for path in (executable, sender):
            shutil.copy2(path, directory / path.name)


@pytest.mark.parametrize("target", sorted(shell.TARGETS))
@pytest.mark.parametrize("frontend", sorted(shell.FRONTENDS))
def test_windows_shared_frame_case(tmp_path, frontend, target):
    if sys.platform != "win32":
        pytest.skip("requires Windows: windows.yml's win32-native job runs the executables the build tests publish")
    from tests.unit.python.test_gui_shared_frame_view import exercise_viewer

    directory = published(target)
    assert directory, "BTRC_WIN32_EVIDENCE_DIR must contain the cross-built viewer and producer"
    directory = directory.resolve()
    exercise_viewer(
        tmp_path,
        os.environ,
        directory / f"frame-view-{frontend}.exe",
        [directory / "frame-producer.exe"],
        "1",
        "0",
        verify_dxgi=True,
    )
