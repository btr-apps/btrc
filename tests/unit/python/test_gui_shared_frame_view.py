"""Native shared frame delivery through the Library.GUI control."""

import contextlib
import os
import queue
import re
import shlex
import shutil
import struct
import subprocess
import threading
import time
from pathlib import Path

import pytest

from src.runtime.link_plan.native_plan import NativePlanBuilder
from tests.harness.toolchains import C_COMPILE_TIMEOUT, TOOL_TIMEOUT
from tests.unit.python.linux_provider_fixtures import build_provider_program, provider_environment, require_linux_reader
from tests.unit.python.native_import_fixtures import REPO, apple_environment
from tests.unit.python.native_import_fixtures import native_compile as native_compile
from tests.unit.python.native_import_fixtures import native_project as native_project


def wait_file(path, process):
    deadline = time.monotonic() + 12
    while not path.exists():
        if process.poll() is not None:
            pytest.fail(f"viewer exited early: {process.stderr.read()}")
        if time.monotonic() >= deadline:
            pytest.fail(f"viewer did not publish {path.name}")
        time.sleep(0.01)
    return path.read_text()


def read_output(process):
    lines = queue.Queue()

    def collect():
        for line in process.stdout:
            lines.put(line.strip())
        lines.put("<producer exited>")

    threading.Thread(target=collect, daemon=True).start()
    return lines


def send(process, lines, address, width, format_code, *, height=None):
    dimensions = "" if height is None else f" {height}"
    process.stdin.write(f"{address} {width} {format_code}{dimensions}\n")
    process.stdin.flush()
    return lines.get(timeout=10)


@pytest.mark.macos_gui
@pytest.mark.parametrize("sanitized", [False, True])
def test_shared_frame_receiver_releases_after_the_last_pixel_buffer(native_project, sanitized):
    """Send a real Mach message and check the held, queued, displayed and rejected frame lifetimes."""
    source, sdk, target = native_project
    env = {**apple_environment(), "BTRC_GUI_BACKGROUND": "1"}
    for key in ("NIX_CFLAGS_COMPILE", "NIX_LDFLAGS", "MACOSX_DEPLOYMENT_TARGET"):
        env.pop(key, None)
    receiver = source.parent / "receiver"
    flags = ["-fsanitize=address,undefined", "-fno-sanitize-recover=all"] if sanitized else []
    subprocess.run(
        [
            "/usr/bin/clang",
            "-isysroot",
            sdk,
            "-target",
            target,
            "-std=c11",
            "-Wall",
            "-Wextra",
            "-Werror",
            *flags,
            "-I",
            REPO / "src/stdlib/UI/Native/MacOS",
            REPO / "tests/native/gui/shared_frame_view/MacOSFrameReceiver.m",
            "-framework",
            "Foundation",
            "-framework",
            "IOSurface",
            "-framework",
            "CoreVideo",
            "-framework",
            "CoreMedia",
            "-lbsm",
            "-o",
            receiver,
        ],
        env=env,
        timeout=C_COMPILE_TIMEOUT,
        check=True,
    )
    result = subprocess.run([receiver], capture_output=True, text=True, env=env, timeout=15)
    assert result.returncode == 0, result.stderr
    assert result.stdout == "PASS: shared frame lifetime\n"
    assert result.stderr == ""


@pytest.mark.macos_gui
def test_shared_frame_view_checks_sender_format_and_session(native_project, native_compile, gui_provider_root):
    root = native_project[0].parent.parent / "frame-view"
    shutil.copytree(REPO / "tests/native/gui/shared_frame_view", root)
    plan = root / "Program.link.json"
    compiled = native_compile(root / "Main.btrc", plan_path=plan)
    assert compiled.successful, str(compiled.failure) + "\n" + "\n".join(map(str, compiled.diagnostics))
    generated = root / "Program.c"
    generated.write_text(compiled.c_source)
    env = apple_environment()

    def run(command, **kwargs):
        return subprocess.run(command, env=env, **kwargs)

    viewer = root / "viewer"
    NativePlanBuilder(runner=run).build(
        plan_path=plan, generated_c=generated, output=viewer, cc="/usr/bin/clang", cxx="/usr/bin/clang++"
    )
    sender = root / "sender"
    run(
        [
            "/usr/bin/clang",
            "-Wall",
            "-Wextra",
            "-Werror",
            root / "Producer.m",
            "-framework",
            "Foundation",
            "-framework",
            "CoreFoundation",
            "-framework",
            "IOSurface",
            "-o",
            sender,
        ],
        check=True,
    )
    exercise_viewer(root, env, viewer, [sender], "42475241", "52474241", check_8k=True)


PUSHED_FRAMES = 300


@pytest.mark.macos_gui
def test_shared_frame_view_announces_each_frame_in_order(native_project, native_compile, gui_provider_root):
    """A second process publishes frames as fast as the port takes them. The viewer starts no
    timer and posts no work: it presents from frameAvailable alone, and checks the count and order."""
    root = native_project[0].parent.parent / "frame-push"
    shutil.copytree(REPO / "tests/native/gui/shared_frame_view", root)
    plan = root / "Program.link.json"
    compiled = native_compile(root / "PushMain.btrc", plan_path=plan)
    assert compiled.successful, str(compiled.failure) + "\n" + "\n".join(map(str, compiled.diagnostics))
    generated = root / "Program.c"
    generated.write_text(compiled.c_source)
    env = {**apple_environment(), "BTRC_GUI_BACKGROUND": "1"}

    def run(command, **kwargs):
        return subprocess.run(command, env=env, **kwargs)

    viewer = root / "viewer"
    NativePlanBuilder(runner=run).build(
        plan_path=plan, generated_c=generated, output=viewer, cc="/usr/bin/clang", cxx="/usr/bin/clang++"
    )
    sender = root / "sender"
    run(
        [
            "/usr/bin/clang",
            "-Wall",
            "-Wextra",
            "-Werror",
            root / "PushProducer.m",
            "-framework",
            "Foundation",
            "-framework",
            "CoreFoundation",
            "-framework",
            "IOSurface",
            "-o",
            sender,
        ],
        check=True,
    )
    with contextlib.ExitStack() as stack:
        producer = launch(stack, [sender], env)
        app = launch(stack, [viewer, root, str(producer.pid), str(PUSHED_FRAMES)], env)
        address = wait_file(root / "address", app)
        producer.stdin.write(f"{address} {PUSHED_FRAMES}\n")
        producer.stdin.flush()
        assert app.wait(timeout=30) == 0, app.stderr.read()
        assert (root / "verdict").read_text() == f"ok {PUSHED_FRAMES}"
        assert producer.wait(timeout=10) == 0, producer.stderr.read()
        assert re.fullmatch(rf"published {PUSHED_FRAMES} refused \d+", producer.stdout.read().strip())


@pytest.mark.macos_gui
def test_shared_frame_source_mirrors_across_multiple_views_and_windows(
    native_project, native_compile, gui_provider_root
):
    """One SharedFrameSource mirrors live IOSurface scanout across 4 views in 2 windows with zero copies."""
    root = native_project[0].parent.parent / "frame-mirror"
    shutil.copytree(REPO / "tests/native/gui/shared_frame_view", root)
    plan = root / "Program.link.json"
    compiled = native_compile(root / "MirrorSourceMain.btrc", plan_path=plan)
    assert compiled.successful, str(compiled.failure) + "\n" + "\n".join(map(str, compiled.diagnostics))
    generated = root / "Program.c"
    generated.write_text(compiled.c_source)
    env = {**apple_environment(), "BTRC_GUI_BACKGROUND": "1"}

    def run(command, **kwargs):
        return subprocess.run(command, env=env, **kwargs)

    viewer = root / "viewer"
    NativePlanBuilder(runner=run).build(
        plan_path=plan, generated_c=generated, output=viewer, cc="/usr/bin/clang", cxx="/usr/bin/clang++"
    )
    sender = root / "sender"
    run(
        [
            "/usr/bin/clang",
            "-Wall",
            "-Wextra",
            "-Werror",
            root / "Producer.m",
            "-framework",
            "Foundation",
            "-framework",
            "CoreFoundation",
            "-framework",
            "IOSurface",
            "-o",
            sender,
        ],
        check=True,
    )
    with contextlib.ExitStack() as stack:
        producer = launch(stack, [sender], env)
        lines = read_output(producer)
        app = launch(stack, [viewer, root, str(producer.pid)], env)
        address = wait_file(root / "address", app)
        assert send(producer, lines, address, 640, "42475241") == "sent"
        wait_file(root / "ready-2", app)
        assert send(producer, lines, address, 320, "42475241") == "sent"
        assert app.wait(timeout=30) == 0, app.stderr.read()
        assert (root / "verdict").read_text() == "ok"


@pytest.mark.linux_gui
@pytest.mark.parametrize("frontend", ["python", "selfhost"])
def test_linux_shared_frame_view_announces_each_frame_in_order(tmp_path, request, frontend):
    require_linux_reader()
    sources = [("/dev/udmabuf", []), ("/dev/dma_heap/system", ["system"])]
    available = [args for device, args in sources if os.access(device, os.R_OK | os.W_OK)]
    if not os.environ.get("WAYLAND_DISPLAY") or not available:
        pytest.skip("requires Wayland and udmabuf or the Linux system DMA heap")
    source = REPO / "tests/native/gui/shared_frame_view"
    viewer = build_provider_program(source / "PushMain.btrc", tmp_path, frontend, False, request)
    sender = tmp_path / "kernel-producer"
    subprocess.run(
        ["cc", "-std=c11", "-Wall", "-Wextra", "-Werror", source / "ProducerLinuxKernel.c", "-o", sender],
        check=True,
        timeout=C_COMPILE_TIMEOUT,
    )
    frames = 24
    for args in available:
        folder = tmp_path / ("system" if args else "udmabuf")
        folder.mkdir()
        with contextlib.ExitStack() as stack:
            env = provider_environment(False)
            producer = launch(stack, [sender, *args], env)
            lines = read_output(producer)
            app = launch(stack, [viewer, folder, str(producer.pid), str(frames)], env)
            address = wait_file(folder / "address", app)
            for index in range(frames):
                assert send(producer, lines, address, 64 + 2 * index, "1") == "sent"
            assert send(producer, lines, address, 32, "1") == "sent"
            assert app.wait(timeout=30) == 0, app.stderr.read()
            assert (folder / "verdict").read_text() == f"ok {frames}"


@pytest.mark.linux_gui
@pytest.mark.parametrize("frontend", ["python", "selfhost"])
def test_linux_shared_frame_view(tmp_path, request, frontend):
    require_linux_reader()
    sources = [("/dev/udmabuf", []), ("/dev/dma_heap/system", ["system"])]
    available = [args for device, args in sources if os.access(device, os.R_OK | os.W_OK)]
    if not os.environ.get("WAYLAND_DISPLAY") or not available:
        pytest.skip("requires Wayland and udmabuf or the Linux system DMA heap")
    source = REPO / "tests/native/gui/shared_frame_view"
    viewer = build_provider_program(source / "Main.btrc", tmp_path, frontend, False, request)
    sender = tmp_path / "kernel-producer"
    subprocess.run(
        ["cc", "-std=c11", "-Wall", "-Wextra", "-Werror", source / "ProducerLinuxKernel.c", "-o", sender],
        check=True,
        timeout=C_COMPILE_TIMEOUT,
    )
    for args in available:
        folder = tmp_path / ("system" if args else "udmabuf")
        folder.mkdir()
        exercise_viewer(folder, provider_environment(False), viewer, [sender, *args], "1", "0")


def compile_gpu_producer(source, sender):
    flags = subprocess.check_output(
        ["pkg-config", "--cflags", "--libs", "egl", "glesv2", "gbm"], text=True, timeout=TOOL_TIMEOUT
    )
    subprocess.run(
        [
            "cc",
            "-std=c11",
            "-Wall",
            "-Wextra",
            "-Werror",
            source / "ProducerLinux.c",
            *shlex.split(flags),
            "-o",
            sender,
        ],
        check=True,
        timeout=C_COMPILE_TIMEOUT,
    )


@pytest.mark.linux_gui
@pytest.mark.parametrize("frontend", ["python", "selfhost"])
@pytest.mark.parametrize("case", ["session", "capture", "driver"])
def test_wayland_preview_shared_frame_view(tmp_path, request, frontend, case):
    from tests.unit.python.test_wayland_public_preview import build_app

    # build_app asks for the same reader; asking first names the platform, not a device, off Linux.
    require_linux_reader()
    sources = [("/dev/udmabuf", []), ("/dev/dma_heap/system", ["system"])]
    available = [args for device, args in sources if os.access(device, os.R_OK | os.W_OK)]
    if not os.environ.get("WAYLAND_DISPLAY") or not available:
        pytest.skip("requires Wayland and udmabuf or the Linux system DMA heap")
    if not shutil.which("grim"):
        pytest.skip("requires grim for the independent compositor pixel capture")
    source = REPO / "tests/native/gui/shared_frame_view"
    gpu_producer = tmp_path / "egl-producer"
    if case == "driver":
        nodes = sorted(Path("/dev/dri").glob("renderD*"))
        if (
            not nodes
            or subprocess.run(["pkg-config", "--exists", "egl", "glesv2", "gbm"], timeout=TOOL_TIMEOUT).returncode
        ):
            pytest.skip("the GPU producer requires a render node and EGL/GBM development files")
        compile_gpu_producer(source, gpu_producer)
    fixture = "Main.btrc" if case == "session" else "WaylandSharedFrameCapture.btrc"
    viewer = build_app(frontend, source / fixture, tmp_path, request)
    sender = tmp_path / "sender"
    subprocess.run(
        ["cc", "-std=c11", "-Wall", "-Wextra", "-Werror", source / "ProducerLinuxKernel.c", "-o", sender],
        check=True,
        timeout=C_COMPILE_TIMEOUT,
    )
    for args in available:
        folder = tmp_path / ("system" if args else "udmabuf")
        folder.mkdir()
        if case == "session":
            exercise_viewer(folder, os.environ.copy(), viewer, [sender, *args], "1", "0", observe=observe_shared_pixels)
        else:
            with contextlib.ExitStack() as stack:
                command = [sender, *args]
                if case == "driver":
                    command = [sender, folder.name, gpu_producer, nodes[0]]
                producer = launch(stack, command, os.environ)
                lines = read_output(producer)
                app = launch(stack, [viewer, folder, str(producer.pid)], os.environ)
                address = wait_file(folder / "address", app)
                assert send(producer, lines, address, 640, "1") == "sent"
                (folder / "sent").touch()
                wait_file(folder / "shown", app)
                observe_shared_pixels()
                if case == "driver":
                    assert send(producer, lines, address, 320, "1") == "sent"
                    (folder / "reject").touch()
                (folder / "observe-overlay").touch()
                wait_file(folder / "mixed", app)
                # A compositor that imports the driver's buffers shows the frame on a child
                # surface; the viewer checks its own capture of it and adds no overlay to compare.
                if not (folder / "direct").exists():
                    observe_shared_pixels(mixed=True)
                if case == "capture":
                    assert send(producer, lines, address, 320, "1") == "sent"
                    (folder / "alpha").touch()
                    wait_file(folder / "blended", app)
                    observe_shared_pixels(mixed=True, red=128)
                    assert send(producer, lines, address, 320, "2") == "sent"
                    (folder / "damage").touch()
                    wait_file(folder / "damaged", app)
                    observe_shared_pixels(mixed=True, red=128, damaged=True)
                    (folder / "check-damage").touch()
                    wait_file(folder / "checked-damage", app)
                (folder / "finish").touch()
                assert app.wait(timeout=5) == 0, app.stderr.read()


def observe_shared_pixels(mixed=False, red=255, damaged=False):
    deadline = time.monotonic() + 5
    upper_patch = lower_patch = 0
    while time.monotonic() < deadline:
        ppm = subprocess.check_output(["grim", "-t", "ppm", "-"], timeout=5)
        header = re.match(rb"P6\s+(\d+)\s+(\d+)\s+255\s", ppm)
        assert header
        width, height = map(int, header.groups())
        pixels = memoryview(ppm)[header.end() :]
        assert len(pixels) == width * height * 3
        reds = blues = greens = red_y = blue_y = 0
        upper_patch = lower_patch = 0
        for i, (r, g, b) in enumerate(struct.iter_unpack("BBB", pixels)):
            if (r, g, b) == (red, 0, 0):
                reds += 1
                red_y += i // width
            elif (r, g, b) == (0, 0, 255):
                blues += 1
                blue_y += i // width
            elif (r, g, b) == (0, 255, 0):
                greens += 1
            elif damaged and (r, g, b) == (51, 204, 102):
                upper_patch += 1
            elif damaged and (r, g, b) == (209, 58, 185):
                lower_patch += 1
        if red_y * blues < blue_y * reds and (not damaged or min(upper_patch, lower_patch) >= 110):
            if mixed and reds >= 24000 and greens >= 18500 and blues >= 12500:
                return
            if not mixed and min(reds, blues) >= 80000:
                return
        time.sleep(0.05)
    if damaged:
        pytest.fail(f"shared-frame changed rectangle pixel counts were {upper_patch} and {lower_patch}")
    pytest.fail("shared-frame pixels did not show the producer's red upper and blue lower halves")


def launch(stack, argv, env):
    proc = subprocess.Popen(
        argv, env=env, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True
    )
    stack.enter_context(proc)
    stack.callback(lambda: proc.kill() if proc.poll() is None else None)
    return proc


def exercise_viewer(root, env, viewer, sender, valid, invalid, *, verify_dxgi=False, observe=None, check_8k=False):
    with contextlib.ExitStack() as stack:
        producer = launch(stack, sender, env)
        stranger = launch(stack, sender, env)
        outputs = {peer: read_output(peer) for peer in (producer, stranger)}
        app = launch(stack, [viewer, root, str(producer.pid)], env)
        expected_frames = []
        first = wait_file(root / "first", app)
        address = first
        for step, (peer, width, fourcc) in enumerate(
            [
                (stranger, 640, valid),
                (producer, 640, invalid),
                (producer, 640, valid),
                (producer, 320, valid),
                (producer, 320, valid),
            ]
        ):
            if step == 4:
                (root / "reconnect").touch()
                address = wait_file(root / "second", app)
                assert address != first
                assert send(producer, outputs[producer], first, width, fourcc) == "closed"
            assert send(peer, outputs[peer], address, width, fourcc) == "sent"
            (root / f"sent-{step}").touch()
            wait_file(root / f"done-{step}", app)
            if verify_dxgi:
                assert outputs[peer].get(timeout=5) == ("accepted" if step >= 2 else "rejected")
                if step >= 2:
                    expected_frames.append(f"dxgi {width} {width // 2} ff0000 0000ff")
            if step == 2 and observe:
                observe()
        if check_8k:
            assert send(producer, outputs[producer], address, 7680, valid, height=4320) == "sent"
            (root / "sent-5").touch()
            wait_file(root / "done-5", app)
        (root / "finish").touch()
        assert app.wait(timeout=5) == 0, app.stderr.read()
        if verify_dxgi:
            frames = [line for line in app.stdout.read().splitlines() if line.startswith("dxgi ")]
            assert frames == expected_frames, app.stderr.read()
        assert send(producer, outputs[producer], address, 320, valid) == "closed"
