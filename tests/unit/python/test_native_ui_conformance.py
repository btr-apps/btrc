"""The GUI conformance suite (tests/native/gui/conformance), one test per case.

The suite is one portable BTRC program over the public GUI facade, with a
per-platform probe for the input a person gives a window. This driver builds
it through each compiler, plain and sanitized, and runs every case of
cases.toml in its own process on the session's display. Run it inside
.github/ci/headless-session.sh --x11 or --wayland: the probe sends real input
through the display server, and those sessions are private ones that take it.
"""

import fcntl
import os
import re
import subprocess
import sys
import tomllib
from pathlib import Path
from urllib.parse import quote

import pytest

from tests.harness.native import BinaryImports, DependencyAudit, ProviderSources
from tests.harness.skips import linux_display_error
from tests.harness.toolchains import C_COMPILE_TIMEOUT, TOOL_TIMEOUT
from tests.unit.python.linux_provider_fixtures import (
    TARGET,
    build_provider_program,
    provider_environment,
    require_linux_reader,
)
from tests.unit.python.test_dbus_runtime import private_bus

REPO = Path(__file__).resolve().parents[3]
SUITE = REPO / "tests/native/gui/conformance"
CASES = tomllib.loads((SUITE / "cases.toml").read_text())["case"]
NAMES = [case["name"] for case in CASES]
# What a case needs of a provider beyond the frozen contract, and what this
# platform's provider has.
NEEDS = {case["name"]: case["needs"] for case in CASES if "needs" in case}
HAS = {"web", "freetype", "modal", "wheel"}
LINUX_ONLY = "requires Linux: the GUI conformance suite's Linux rows"
SESSION = os.environ.get("BTRC_UI_SESSION") or (
    "wayland" if os.environ.get("WAYLAND_DISPLAY") or os.environ.get("GDK_BACKEND") == "wayland" else "x11"
)
# The toolkit the suite holds to account: BTRC_UI_TOOLKIT, strict, or the automatic choice.
TOOLKIT = os.environ.get("BTRC_UI_TOOLKIT", "")
# Catalog operations no case exercises yet, each with what stands in the way.
UNCOVERED = tomllib.loads((SUITE / "cases.toml").read_text(encoding="utf-8"))["uncovered"]


class ConformancePrograms:
    """One build per compiler and sanitizer mode for the whole run: parallel
    workers share them, and whichever needs one first builds it."""

    def __init__(self, directories):
        base = directories.getbasetemp()
        # Each xdist worker has its own base directory under the run's one.
        self.shared = (base.parent if os.environ.get("PYTEST_XDIST_WORKER") else base) / "conformance"
        self.font_file = None

    def program(self, request, frontend, sanitized):
        """The suite's program for this compiler and mode, built by one worker only."""
        mode = "sanitized" if sanitized else "plain"
        directory = self.shared / f"{frontend}-{mode}"
        directory.mkdir(parents=True, exist_ok=True)
        result = directory / "result"
        # Objects outlive the run, so the toolkit modules and the runtime are
        # compiled again only when what they read changes.
        objects = request.config.cache.mkdir(f"native-ui-conformance-objects-{mode}")
        with open(directory / "lock", "w") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            if not result.exists():
                program = build_provider_program(
                    SUITE / "Main.btrc", directory, frontend, sanitized, request, object_cache=objects
                )
                result.write_text(str(program))
        return Path(result.read_text())

    def run(self, request, frontend, sanitized, argument, **extra_environment):
        if sys.platform != "linux":
            pytest.skip(LINUX_ONLY)
        require_linux_reader()
        if error := linux_display_error():
            pytest.skip(error)
        return subprocess.run(
            [str(self.program(request, frontend, sanitized)), argument],
            capture_output=True,
            text=True,
            timeout=120,
            env=provider_environment(
                sanitized,
                UBSAN_OPTIONS="halt_on_error=1",
                BTRC_CONFORMANCE_FONT=self.font(),
                BTRC_CONFORMANCE_WEB=str(SUITE / "web"),
                # WebKit's own sandbox needs user namespaces a CI container does not give it.
                WEBKIT_DISABLE_SANDBOX_THIS_IS_DANGEROUS="1",
                **extra_environment,
            ),
        )

    def font(self):
        """A font file this host has, for the font face case."""
        if self.font_file is None:
            self.font_file = subprocess.check_output(
                ["fc-match", "--format=%{file}", "sans"], text=True, timeout=TOOL_TIMEOUT, stderr=subprocess.DEVNULL
            )
        return self.font_file


@pytest.fixture(scope="module")
def programs(tmp_path_factory):
    return ConformancePrograms(tmp_path_factory)


@pytest.mark.linux_gui
@pytest.mark.parametrize("frontend", ["python", "selfhost"])
def test_plain_linux_gui_without_webkit(tmp_path, request, frontend):
    if sys.platform != "linux":
        pytest.skip(LINUX_ONLY)
    require_linux_reader()
    if error := linux_display_error():
        pytest.skip(error)
    program = build_provider_program(
        REPO / "tests/native/gui/plain/NativeControls.btrc", tmp_path, frontend, False, request
    )
    imports = BinaryImports.read(program)
    assert all("webkit" not in library.lower() for library in imports), imports
    assert DependencyAudit().binary_problems(program, TARGET) == []
    result = subprocess.run([program], env=provider_environment(False), capture_output=True, text=True, timeout=120)
    assert result.returncode == 0 and "PASS native controls" in result.stdout, result.stderr


def run_toolkit_program(programs, request, tmp_path, toolkit, name, *arguments, linker=(), private_wayland=False):
    """Builds tests/native/gui/toolkit/<name>.c against the dispatcher and the
    probe's input, then runs it with the toolkit module built beside the
    suite's program. Skips where the host cannot."""
    if sys.platform != "linux":
        pytest.skip(LINUX_ONLY)
    if error := linux_display_error():
        pytest.skip(error)
    if SESSION != "wayland":
        pytest.skip("the toolkit programs drive a Wayland session")
    modules = programs.program(request, "python", False).parent
    if not (modules / f"libbtrc-toolkit-{toolkit}.so").exists():
        pytest.skip(f"this host has no packages for the {toolkit} module")
    if name == "ToolkitFrames":
        linker = frame_target(tmp_path, toolkit)
    native = REPO / "src/stdlib/UI/Native"
    probes = SUITE / "probes"
    wayland = subprocess.run(
        ["pkg-config", "--cflags", "--libs", "wayland-client"],
        capture_output=True,
        text=True,
        timeout=TOOL_TIMEOUT,
        check=True,
    ).stdout.split()
    program = tmp_path / name
    shim_sources = ProviderSources.of(
        "linux-x86_64", "UI/Native/Shim/ShimToolkits.btrc", "UI/Native/Shim/ShimAccessibility.btrc"
    ).sources
    probe_sources = ProviderSources.fixture(SUITE, "linux-x86_64", "ShellInput.btrc", "WaylandInput.btrc").sources
    sources = [REPO / f"tests/native/gui/toolkit/{name}.c", *shim_sources, *probe_sources]
    # FakeToolkit.h defines every family, and the linked-in table here uses few.
    flags = ["-std=c11", "-Wall", "-Wextra", "-Werror", "-Wno-unused-parameter", "-Wno-unused-variable"]
    flags += ["-D_GNU_SOURCE", "-DBTRC_SHIM_DISPATCHED=1"]
    includes = [f"-I{native}", f"-I{REPO / 'tests/native/gui/toolkit'}", f"-I{probes / 'shim'}"]
    subprocess.run(
        ["cc", *flags, *includes, *sources, "-o", program, *wayland, *linker, "-ldl", "-lm", "-lpthread"],
        check=True,
        timeout=C_COMPILE_TIMEOUT,
    )
    command = [program, toolkit, *arguments]
    environment = {**os.environ, "BTRC_UI_TOOLKIT_PATH": str(modules), "BTRC_GUI_BACKGROUND": "1"}
    if private_wayland:
        # Give this one client a fresh compositor, socket directory and bus.
        for key in (
            "DISPLAY",
            "WAYLAND_DISPLAY",
            "WAYLAND_SOCKET",
            "WAYLAND_DEBUG",
            "XDG_RUNTIME_DIR",
            "QT_QPA_PLATFORM",
        ):
            environment.pop(key, None)
        session = REPO / ".github/ci/headless-session.sh"
        command = [session, "--wayland", "--", "env", "WAYLAND_DEBUG=client", "timeout", "60", *command]
    return subprocess.run(command, capture_output=True, text=True, timeout=180, env=environment)


def frame_target(tmp_path, toolkit):
    """Link a window-local hit test into the fixture. No input is sent to the seat."""
    if toolkit == "gtk":
        compiler, standard, source, packages = "cc", "-std=c11", "GtkFrameTarget.c", ["gtk4", "libadwaita-1"]
    else:
        compiler, standard, source, packages = "c++", "-std=c++20", "QtFrameTarget.cpp", ["Qt6Widgets"]

    def flags(option):
        return subprocess.check_output(["pkg-config", option, *packages], text=True, timeout=TOOL_TIMEOUT).split()

    target = tmp_path / "target.o"
    includes = [f"-I{REPO / 'src/stdlib/UI/Native'}", *flags("--cflags")]
    probe = REPO / "tests/native/gui/toolkit" / source
    subprocess.run(
        [compiler, standard, "-Wall", "-Wextra", "-Werror", "-fPIC", *includes, "-c", probe, "-o", target],
        timeout=C_COMPILE_TIMEOUT,
        check=True,
    )
    libraries = flags("--libs")
    if toolkit == "qt":
        libraries.append("-lstdc++")
    return [target, *libraries]


@pytest.mark.linux_gui
@pytest.mark.parametrize("toolkit", ["gtk", "qt"])
def test_linux_toolkit_composite_views(programs, request, tmp_path, toolkit):
    """Each Linux toolkit module's composite views (Shim/ShimViews.h), taken
    through the dispatcher by tests/native/gui/toolkit/ToolkitViews.c with
    the probe's real input. The modules are the ones built beside the suite's
    program."""
    result = run_toolkit_program(programs, request, tmp_path, toolkit, "ToolkitViews")
    assert result.returncode == 0, result.stdout + result.stderr
    assert result.stdout.count("PASS") == 10, result.stdout


@pytest.mark.linux_gui
@pytest.mark.parametrize("toolkit", ["gtk", "qt"])
def test_linux_toolkit_local_views(programs, request, tmp_path, toolkit):
    """Exercise viewports, appearance and the GPU capture fallback without driving the seat."""
    if os.environ.get("BTRC_UI_PRIVATE_SESSION") != "1" or SESSION != "wayland":
        pytest.skip("the local views need the private Wayland session")
    result = run_toolkit_program(programs, request, tmp_path, toolkit, "ToolkitViews", "local")
    assert result.returncode == 0, result.stdout + result.stderr
    assert result.stdout.count("PASS") == 3, result.stdout


@pytest.mark.linux_gui
@pytest.mark.parametrize("toolkit", ["gtk", "qt"])
def test_linux_toolkit_touchpad_gestures(programs, request, tmp_path, toolkit):
    """Touchpad scrolling with its phases and momentum, pinches and swipes
    (and holds, which Qt does not report), given to each toolkit module as
    its own Wayland listeners would get them, by
    tests/native/gui/toolkit/ToolkitGestures.c."""
    result = run_toolkit_program(programs, request, tmp_path, toolkit, "ToolkitGestures", linker=["-rdynamic"])
    assert result.returncode == 0, result.stdout + result.stderr
    assert result.stdout.count("PASS") == (4 if toolkit == "gtk" else 3), result.stdout


@pytest.mark.linux_gui
@pytest.mark.parametrize("toolkit", ["gtk", "qt"])
def test_linux_toolkit_wayland_frames(programs, request, tmp_path, toolkit):
    """Observe idle commits and the composite pixels of a toolkit window and its GPU child."""
    if os.environ.get("BTRC_UI_PRIVATE_SESSION") != "1" or SESSION != "wayland":
        pytest.skip("the compositor probe needs the private Wayland session")
    shots = [tmp_path / f"{stage}.ppm" for stage in ("full", "partial", "restored")]
    result = run_toolkit_program(
        programs, request, tmp_path, toolkit, "ToolkitFrames", "visibility", *shots, private_wayland=True
    )
    assert result.returncode == 0, result.stdout + result.stderr
    before, idle, layout, _ = re.split(r"BTRC_(?:IDLE_BEGIN|LAYOUT_BEGIN|LAYOUT_END)\n", result.stderr)
    commit = re.compile(r"wl_surface[#@]\d+\.commit\(")
    assert commit.search(before), "the Wayland trace did not record the first frame"
    assert not commit.search(idle), idle
    assert not commit.search(layout), layout

    # Find the window's marker at (150, 165) inside the compositor crop.
    marker = bytes((242, 206, 37))
    inset = bytes((42, 155, 170))
    background = bytes((166, 53, 170))
    first = bytes((48, 96, 192))
    second = bytes((192, 96, 48))
    for path, left, right, top in (
        (shots[0], first, first, inset),
        (shots[1], second, background, inset),
        (shots[2], background, background, marker),
    ):
        ppm = path.read_bytes()
        header = re.match(rb"P6\s+(\d+)\s+(\d+)\s+255\s", ppm)
        assert header, path
        width, height = map(int, header.groups())
        assert (width, height) == (640, 352), path
        pixels = ppm[header.end() :]
        assert len(pixels) == width * height * 3, path
        start = pixels.find(marker * 100)
        assert start >= 0 and start % 3 == 0, path
        origin = start - 3 * (165 * width + 150)
        middle = origin + 3 * (205 * width + 190)
        assert pixels[middle : middle + 3] == top, path
        for y in (332, 380, 415):
            row = origin + 3 * (y * width + 150)
            assert pixels[row : row + 3 * 500] == left * 250 + right * 250, (path, y)


@pytest.mark.linux_gui
@pytest.mark.parametrize("sanitized", [False, True], ids=["plain", "sanitized"])
@pytest.mark.parametrize("frontend", ["python", "selfhost"])
@pytest.mark.parametrize("name", [name for name in NAMES if name not in NEEDS or NEEDS[name] in HAS])
def test_linux_conformance_case(programs, request, name, frontend, sanitized, tmp_path):
    if sys.platform == "linux" and name == "picker.directory" and os.environ.get("BTRC_UI_PRIVATE_SESSION") == "1":
        # ModalProbe expects a missing chooser here. A private session bus can
        # still start the host's portal from its service directories. Give
        # this case a real bus without service discovery. test_linux_portal_picker
        # exercises the other path with a desktop portal peer.
        config = tmp_path / "no-portal.conf"
        runtime = quote(os.environ["XDG_RUNTIME_DIR"])
        config.write_text(
            f"<busconfig><type>session</type><listen>unix:tmpdir={runtime}</listen><auth>EXTERNAL</auth>"
            '<policy context="default"><allow own="*"/><allow send_destination="*"/>'
            '<allow receive_sender="*"/></policy></busconfig>'
        )
        with private_bus(config) as address:
            result = programs.run(request, frontend, sanitized, name, DBUS_SESSION_BUS_ADDRESS=address)
    else:
        result = programs.run(request, frontend, sanitized, name)
    toolkit = f", {TOOLKIT}" if TOOLKIT else ""
    report = f"{name} on linux-{SESSION} ({frontend}, {'sanitized' if sanitized else 'plain'}{toolkit})\n"
    report += result.stdout + result.stderr
    assert result.returncode == 0, report
    assert "ERROR: AddressSanitizer" not in result.stderr and "runtime error:" not in result.stderr, report
    assert result.stdout.splitlines()[-2:] == [f"CASE {name} PASS", "CONFORMANCE ran=1 failed=0"], report


@pytest.mark.linux_gui
@pytest.mark.parametrize("frontend", ["python", "selfhost"])
def test_wayland_window_and_subtree_capture_without_gpu(programs, request, frontend, tmp_path):
    if SESSION != "wayland":
        pytest.skip("software capture before GPU selection is a Wayland provider capability")
    require_linux_reader()
    if error := linux_display_error():
        pytest.skip(error)
    # The driver loads the system Vulkan library by soname. Supply a guard
    # loader in its explicit search directory and prove a GPU request hits it.
    guard = tmp_path / "libvulkan.so.1"
    subprocess.run(
        ["cc", "-shared", "-fPIC", "-std=c11", "-Werror", "-x", "c", "-", "-o", guard],
        input="#include <stdio.h>\n#include <stdlib.h>\n"
        "void (*vkGetInstanceProcAddr(void *instance, const char *name))(void) {"
        ' (void)instance; (void)name; fputs("GPU allocation intercepted\\n", stderr); _Exit(91); }\n',
        text=True,
        check=True,
        timeout=C_COMPILE_TIMEOUT,
    )
    for case in ("window.state", "capture.subtree"):
        result = programs.run(request, frontend, False, case, BTRC_VULKAN_LOADER=str(tmp_path))
        assert result.returncode == 0, result.stdout + result.stderr
        assert result.stdout.splitlines()[-2:] == [f"CASE {case} PASS", "CONFORMANCE ran=1 failed=0"]
    requested = programs.run(request, frontend, False, "gpu.frame", BTRC_VULKAN_LOADER=str(tmp_path))
    assert requested.returncode == 91 and "GPU allocation intercepted" in requested.stderr, (
        requested.stdout + requested.stderr
    )


@pytest.mark.linux_gui
def test_the_program_lists_exactly_the_recorded_cases(programs, request):
    listed = programs.run(request, "python", False, "--list")
    assert listed.returncode == 0, listed.stderr
    assert sorted(listed.stdout.split()) == sorted(NAMES)
    assert len(set(NAMES)) == len(NAMES)
