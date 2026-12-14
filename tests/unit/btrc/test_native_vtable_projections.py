"""Byte-identical parity, runtime null-guard, and @realtime tests for [[native.bindings.vtables]] (#365)."""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

import pytest

from src.runtime.link_plan.native_plan import NativePlanBuilder
from tests.harness.native import cross_target_environment
from tests.harness.toolchains import RUN_TIMEOUT, TRANSPILE_TIMEOUT
from tests.unit.btrc.test_native_packages import (
    REPO,
    _environment,
    _host_target,
    _manifest,
)


def _write_vtable_header(root: Path) -> None:
    (root / "VtableApi.h").write_text(
        "#include <stdbool.h>\n"
        "#include <stddef.h>\n"
        "#include <stdint.h>\n"
        "\n"
        "typedef int (*PFN_vkCmdDraw)(void* cmdBuf, uint32_t vertexCount, uint32_t instanceCount);\n"
        "typedef void (*PFN_vkResetPool)(void* pool);\n"
        "typedef struct VkDeviceDispatch {\n"
        "    PFN_vkCmdDraw cmdDraw;\n"
        "    PFN_vkResetPool resetPool;\n"
        "} VkDeviceDispatch;\n"
        "\n"
        "typedef struct ClapPlugin ClapPlugin;\n"
        "struct ClapPlugin {\n"
        "    const char* name;\n"
        "    bool (*init)(const ClapPlugin* plugin);\n"
        "    int (*process)(const ClapPlugin* plugin, float* samples, uint32_t frameCount);\n"
        "};\n"
        "\n"
        "typedef struct AudioPlugin AudioPlugin;\n"
        "typedef struct AudioPluginVTable {\n"
        "    int (*render)(AudioPlugin* self, float* out, uint32_t frames);\n"
        "    void (*reset)(AudioPlugin* self);\n"
        "} AudioPluginVTable;\n"
        "struct AudioPlugin {\n"
        "    const AudioPluginVTable* vtbl;\n"
        "    int gain;\n"
        "    int resets;\n"
        "};\n"
        "\n"
        "static int g_draw_total = 0;\n"
        "static int g_pool_resets = 0;\n"
        "static int impl_cmd_draw(void* cmdBuf, uint32_t vertexCount, uint32_t instanceCount) {\n"
        "    (void)cmdBuf;\n"
        "    g_draw_total += (int)(vertexCount * instanceCount);\n"
        "    return g_draw_total;\n"
        "}\n"
        "static void impl_reset_pool(void* pool) {\n"
        "    (void)pool;\n"
        "    g_pool_resets += 1;\n"
        "}\n"
        "static VkDeviceDispatch g_vk_dispatch = { impl_cmd_draw, impl_reset_pool };\n"
        "static VkDeviceDispatch g_vk_broken = { NULL, impl_reset_pool };\n"
        "static inline const VkDeviceDispatch* getVkDispatch(void) { return &g_vk_dispatch; }\n"
        "static inline const VkDeviceDispatch* getBrokenVkDispatch(void) { return &g_vk_broken; }\n"
        "static inline int getPoolResets(void) { return g_pool_resets; }\n"
        "\n"
        "static bool impl_clap_init(const ClapPlugin* plugin) {\n"
        "    return plugin != NULL && plugin->name != NULL && plugin->name[0] == 'B';\n"
        "}\n"
        "static int impl_clap_process(const ClapPlugin* plugin, float* samples, uint32_t frameCount) {\n"
        "    if (plugin == NULL || samples == NULL) { return -1; }\n"
        "    for (uint32_t i = 0; i < frameCount; i++) { samples[i] *= 2.0f; }\n"
        "    return (int)frameCount;\n"
        "}\n"
        'static const ClapPlugin g_clap = { "BtrSynth", impl_clap_init, impl_clap_process };\n'
        'static const ClapPlugin g_clap_broken = { "Broken", NULL, NULL };\n'
        "static inline const ClapPlugin* getClapPlugin(void) { return &g_clap; }\n"
        "static inline const ClapPlugin* getBrokenClapPlugin(void) { return &g_clap_broken; }\n"
        "\n"
        "static int impl_audio_render(AudioPlugin* self, float* out, uint32_t frames) {\n"
        "    for (uint32_t i = 0; i < frames; i++) { out[i] = (float)self->gain * (float)(i + 1u); }\n"
        "    return (int)frames;\n"
        "}\n"
        "static void impl_audio_reset(AudioPlugin* self) { self->resets += 1; }\n"
        "static const AudioPluginVTable g_audio_vtbl = { impl_audio_render, impl_audio_reset };\n"
        "static AudioPlugin g_audio = { &g_audio_vtbl, 3, 0 };\n"
        "static AudioPlugin g_audio_detached = { NULL, 3, 0 };\n"
        "static inline AudioPlugin* getAudioPlugin(void) { return &g_audio; }\n"
        "static inline AudioPlugin* getDetachedAudioPlugin(void) { return &g_audio_detached; }\n",
        encoding="utf-8",
    )


def _vtable_manifest() -> str:
    return (
        '\n[[native.bindings]]\nmodule = "VtableApi"\nheader = "VtableApi.h"\n'
        'language = "c"\nstandard = "c11"\n'
        "symbols = [\n"
        '    "VkDeviceDispatch",\n'
        '    "ClapPlugin",\n'
        '    "AudioPlugin",\n'
        '    "getVkDispatch",\n'
        '    "getBrokenVkDispatch",\n'
        '    "getPoolResets",\n'
        '    "getClapPlugin",\n'
        '    "getBrokenClapPlugin",\n'
        '    "getAudioPlugin",\n'
        '    "getDetachedAudioPlugin",\n'
        "]\n"
        'realtime-safe = ["getVkDispatch", "getClapPlugin", "getAudioPlugin"]\n'
        "\n[native.bindings.vtables.VkDeviceOps]\n"
        'struct = "VkDeviceDispatch"\n'
        'realtime-safe = ["cmdDraw"]\n'
        "\n[native.bindings.vtables.ClapOps]\n"
        'struct = "ClapPlugin"\n'
        "self-index = 0\n"
        'realtime-safe = ["process"]\n'
        "\n[native.bindings.vtables.ClapOps.rename]\n"
        'init = "initialize"\n'
        "\n[native.bindings.vtables.AudioPluginOps]\n"
        'struct = "AudioPlugin"\n'
        'table-field = "vtbl"\n'
        "self-index = 0\n"
        'methods = ["render", "reset"]\n'
        'realtime-safe = ["render"]\n'
    )


def test_direct_self_passing_and_indirect_vtables_parity_and_execution(
    semantic_btrcc: Path, tmp_path: Path
) -> None:
    root = tmp_path / "project"
    _manifest(root, "vtableProjections", native=_vtable_manifest())
    _write_vtable_header(root)
    (root / "src/VtableApi.btrc").write_text("", encoding="utf-8")
    source = root / "src/Main.btrc"
    source.write_text(
        "import ./VtableApi.btrc;\n"
        "\n"
        "@realtime int runRealtimeAudioAndGpu() {\n"
        "    const VkDeviceDispatch* vk = getVkDispatch();\n"
        "    if (VkDeviceOps.cmdDraw(vk, null, 6u, 2u) != 12) { return 1; }\n"
        "    const ClapPlugin* clap = getClapPlugin();\n"
        "    float buf[4] = {1.0f, 2.0f, 3.0f, 4.0f};\n"
        "    if (ClapOps.process(clap, buf, 4u) != 4) { return 2; }\n"
        "    if (buf[0] != 2.0f || buf[3] != 8.0f) { return 3; }\n"
        "    AudioPlugin* audio = getAudioPlugin();\n"
        "    float out[3] = {0.0f, 0.0f, 0.0f};\n"
        "    if (AudioPluginOps.render(audio, out, 3u) != 3) { return 4; }\n"
        "    if (out[0] != 3.0f || out[2] != 9.0f) { return 5; }\n"
        "    return 0;\n"
        "}\n"
        "\n"
        "int main() {\n"
        "    int rt = runRealtimeAudioAndGpu();\n"
        "    if (rt != 0) { return rt; }\n"
        "    const VkDeviceDispatch* vk = getVkDispatch();\n"
        "    if (vk->cmdDraw(null, 3u, 1u) != 15) { return 10; }\n"
        "    VkDeviceOps.resetPool(vk, null);\n"
        "    if (getPoolResets() != 1) { return 11; }\n"
        "    const ClapPlugin* clap = getClapPlugin();\n"
        "    if (!ClapOps.initialize(clap)) { return 12; }\n"
        "    AudioPlugin* audio = getAudioPlugin();\n"
        "    AudioPluginOps.reset(audio);\n"
        "    if (audio->resets != 1) { return 13; }\n"
        "    return 0;\n"
        "}\n",
        encoding="utf-8",
    )

    target = _host_target()
    environment = cross_target_environment(tmp_path, target, _environment())
    for name, command in (
        ("reference", [sys.executable, "-m", "src.compiler.python.main"]),
        ("selfhost", [str(semantic_btrcc)]),
    ):
        plan = tmp_path / f"{name}.json"
        generated = tmp_path / f"{name}.c"
        result = subprocess.run(
            [
                *command,
                "--no-stdlib",
                "--no-cache",
                "--target",
                target,
                "--emit-link-plan",
                str(plan),
                str(source),
                "-o",
                str(generated),
            ],
            cwd=REPO,
            capture_output=True,
            timeout=TRANSPILE_TIMEOUT,
            env=environment,
        )
        assert result.returncode == 0, result.stderr.decode("utf-8", errors="replace")
    plan = tmp_path / "selfhost.json"
    generated = tmp_path / "selfhost.c"
    assert plan.read_bytes() == (tmp_path / "reference.json").read_bytes()
    assert generated.read_bytes() == (tmp_path / "reference.c").read_bytes()

    executable = tmp_path / "vtable_exec"
    NativePlanBuilder().build(plan_path=plan, generated_c=generated, output=executable)
    completed = subprocess.run(
        [str(executable)], capture_output=True, timeout=RUN_TIMEOUT
    )
    assert completed.returncode == 0, completed.stderr


@pytest.mark.parametrize(
    ("program_body", "expected_stderr"),
    [
        pytest.param(
            "int main() { const ClapPlugin* p = null; return ClapOps.initialize(p) ? 0 : 1; }\n",
            "Native vtable ClapOps.init: null receiver",
            id="null-receiver-aborts",
        ),
        pytest.param(
            "int main() { AudioPlugin* a = getDetachedAudioPlugin(); AudioPluginOps.reset(a); return 0; }\n",
            "Native vtable AudioPluginOps.reset: null vtable",
            id="null-indirect-vtable-aborts",
        ),
        pytest.param(
            "int main() { const ClapPlugin* p = getBrokenClapPlugin(); return ClapOps.initialize(p) ? 0 : 1; }\n",
            "Native vtable ClapOps.init: null slot",
            id="null-slot-aborts",
        ),
        pytest.param(
            "@realtime int crash(const VkDeviceDispatch* d) { return VkDeviceOps.cmdDraw(d, null, 1u, 1u); }\n"
            "int main() { return crash(getBrokenVkDispatch()); }\n",
            "",
            id="realtime-null-slot-traps-silently",
        ),
    ],
)
def test_native_vtable_runtime_null_guards(
    semantic_btrcc: Path, tmp_path: Path, program_body: str, expected_stderr: str
) -> None:
    root = tmp_path / "project"
    _manifest(root, "vtableGuards", native=_vtable_manifest())
    _write_vtable_header(root)
    (root / "src/VtableApi.btrc").write_text("", encoding="utf-8")
    source = root / "src/Main.btrc"
    source.write_text("import ./VtableApi.btrc;\n" + program_body, encoding="utf-8")

    target = _host_target()
    environment = cross_target_environment(tmp_path, target, _environment())
    plan = tmp_path / "selfhost.json"
    generated = tmp_path / "selfhost.c"
    result = subprocess.run(
        [
            str(semantic_btrcc),
            "--no-stdlib",
            "--no-cache",
            "--target",
            target,
            "--emit-link-plan",
            str(plan),
            str(source),
            "-o",
            str(generated),
        ],
        cwd=REPO,
        capture_output=True,
        timeout=TRANSPILE_TIMEOUT,
        env=environment,
    )
    assert result.returncode == 0, result.stderr.decode("utf-8", errors="replace")
    executable = tmp_path / "vtable_guard"
    NativePlanBuilder().build(plan_path=plan, generated_c=generated, output=executable)
    ran = subprocess.run(
        [str(executable)], capture_output=True, text=True, timeout=RUN_TIMEOUT
    )
    assert ran.returncode != 0
    if expected_stderr:
        assert expected_stderr in ran.stderr
    else:
        assert ran.stderr == ""


@pytest.mark.parametrize(
    ("extra_toml", "program_body", "expected"),
    [
        pytest.param(
            "",
            "@realtime void bad() { const VkDeviceDispatch* d = getVkDispatch(); VkDeviceOps.resetPool(d, null); }\n"
            "int main() { bad(); return 0; }\n",
            "@realtime",
            id="non-realtime-vtable-slot-rejected-in-realtime",
        ),
        pytest.param(
            "",
            "int main() { const AudioPlugin* a = getAudioPlugin(); AudioPluginOps.reset(a); return 0; }\n",
            "const",
            id="const-receiver-rejected-for-mutating-vtable-slot",
        ),
        pytest.param(
            '\n[native.bindings.vtables.BadOps]\nstruct = "ClapPlugin"\nself-index = 9\n',
            "int main() { return 0; }\n",
            "self-index 9 out of range",
            id="self-index-out-of-range",
        ),
        pytest.param(
            '\n[native.bindings.vtables.BadOps]\nstruct = "ClapPlugin"\nmethods = ["noSuchSlot"]\n',
            "int main() { return 0; }\n",
            "unknown function-pointer slot 'noSuchSlot'",
            id="unknown-vtable-slot",
        ),
        pytest.param(
            '\n[native.bindings.vtables.BadOps]\nstruct = "AudioPlugin"\ntable-field = "missingField"\n',
            "int main() { return 0; }\n",
            "unknown table-field 'missingField'",
            id="unknown-table-field",
        ),
    ],
)
def test_native_vtable_validation_parity(
    semantic_btrcc: Path,
    tmp_path: Path,
    extra_toml: str,
    program_body: str,
    expected: str,
) -> None:
    root = tmp_path / "project"
    _manifest(root, "vtableReject", native=_vtable_manifest() + extra_toml)
    _write_vtable_header(root)
    (root / "src/VtableApi.btrc").write_text("", encoding="utf-8")
    source = root / "src/Main.btrc"
    source.write_text("import ./VtableApi.btrc;\n" + program_body, encoding="utf-8")

    target = _host_target()
    environment = cross_target_environment(tmp_path, target, _environment())
    for name, command in (
        ("reference", [sys.executable, "-m", "src.compiler.python.main"]),
        ("selfhost", [str(semantic_btrcc)]),
    ):
        result = subprocess.run(
            [
                *command,
                "--no-stdlib",
                "--no-cache",
                "--target",
                target,
                str(source),
                "-o",
                str(tmp_path / f"{name}.c"),
            ],
            cwd=REPO,
            capture_output=True,
            text=True,
            timeout=TRANSPILE_TIMEOUT,
            env=environment,
        )
        assert result.returncode != 0, f"{name} unexpectedly succeeded"
        assert expected in result.stderr, (
            f"{name} stderr did not contain {expected!r}: {result.stderr}"
        )
