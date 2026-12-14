"""Byte-identical parity and execution tests for [[native.bindings]] macro/alias/enum/wrapper projections (#365)."""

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


def _write_kvm_vk_header(root: Path) -> None:
    (root / "KvmVkApi.h").write_text(
        "#include <stddef.h>\n"
        "#include <stdint.h>\n"
        "\n"
        "#define _IOC(dir, type, nr, size) \\\n"
        "    (((unsigned long)(dir) << 30) | ((unsigned long)(type) << 8) | \\\n"
        "     ((unsigned long)(nr)) | ((unsigned long)(size) << 16))\n"
        "#define _IO(type, nr) _IOC(0U, (type), (nr), 0U)\n"
        "#define _IOR(type, nr, sz) _IOC(2U, (type), (nr), sizeof(sz))\n"
        "#define _IOW(type, nr, sz) _IOC(1U, (type), (nr), sizeof(sz))\n"
        "#define _IOWR(type, nr, sz) _IOC(3U, (type), (nr), sizeof(sz))\n"
        "\n"
        "struct kvm_userspace_memory_region {\n"
        "    uint32_t slot;\n"
        "    uint32_t flags;\n"
        "    uint64_t guest_phys_addr;\n"
        "    uint64_t memory_size;\n"
        "    uint64_t userspace_addr;\n"
        "};\n"
        "\n"
        "#define KVMIO 0xAE\n"
        "#define KVM_GET_API_VERSION _IO(KVMIO, 0x00)\n"
        "#define KVM_RUN _IO(KVMIO, 0x80)\n"
        "#define KVM_SET_USER_MEMORY_REGION _IOW(KVMIO, 0x46, struct kvm_userspace_memory_region)\n"
        "#define KVM_REGION_ALIGN _Alignof(struct kvm_userspace_memory_region)\n"
        "#define KVM_TAG_BYTES sizeof(char[16])\n"
        '#define KVM_EXT_NAME "kvm_user_mem"\n'
        "#define KVM_MAP_FAILED ((void*)-1)\n"
        "\n"
        "#define PROT_READ 0x1u\n"
        "#define PROT_WRITE 0x2u\n"
        "#define PROT_EXEC 0x4u\n"
        "\n"
        "#define VK_WHOLE_SIZE (~0ULL)\n"
        '#define VK_LAYER_NAME "VK_LAYER_btrc"\n'
        "#define VK_BAD_PTR ((void*)-2)\n"
        "#define VK_NEG_ERR (-42)\n"
        "#define VK_MIN_I64 (-9223372036854775807LL - 1LL)\n"
        "\n"
        "#define VK_MAKE_API_VERSION(variant, major, minor, patch) \\\n"
        "    ((((uint32_t)(variant)) << 29U) | (((uint32_t)(major)) << 22U) | \\\n"
        "     (((uint32_t)(minor)) << 12U) | ((uint32_t)(patch)))\n"
        "#define SET_REGION_FLAG(reg, bit) ((reg)->flags |= (bit))\n"
        "\n"
        "static int g_kvm_counter = 7;\n"
        "static inline int kvm_open_device(const char* name) {\n"
        "    const char* expect = KVM_EXT_NAME;\n"
        "    for (size_t i = 0; ; i++) {\n"
        "        if (name[i] != expect[i]) { return -1; }\n"
        "        if (name[i] == '\\0') { return 42; }\n"
        "    }\n"
        "}\n"
        "static inline int kvm_apply_ioctl(int fd, unsigned long cmd, const struct kvm_userspace_memory_region* r) {\n"
        "    if (fd != 42 || cmd != KVM_SET_USER_MEMORY_REGION) { return -1; }\n"
        "    return (r->slot == 1u && r->flags == 0x10u && r->memory_size == 4096ULL) ? 0 : -2;\n"
        "}\n"
        "static inline int kvm_read_counter(void) { return g_kvm_counter; }\n",
        encoding="utf-8",
    )


def test_ioctl_sizeof_enum_namespaces_rename_and_macro_wrappers_parity_and_execution(
    semantic_btrcc: Path, tmp_path: Path
) -> None:
    root = tmp_path / "project"
    _manifest(
        root,
        "macroProjections",
        native=(
            '\n[[native.bindings]]\nmodule = "KvmVkApi"\nheader = "KvmVkApi.h"\n'
            'language = "c"\nstandard = "c11"\n'
            "symbols = [\n"
            '    "kvm_userspace_memory_region",\n'
            '    "KVM_GET_API_VERSION",\n'
            '    "KVM_RUN",\n'
            '    "KVM_SET_USER_MEMORY_REGION",\n'
            '    "KVM_REGION_ALIGN",\n'
            '    "KVM_TAG_BYTES",\n'
            '    "KVM_EXT_NAME",\n'
            '    "KVM_MAP_FAILED",\n'
            '    "PROT_READ",\n'
            '    "PROT_WRITE",\n'
            '    "PROT_EXEC",\n'
            '    "VK_WHOLE_SIZE",\n'
            '    "VK_LAYER_NAME",\n'
            '    "VK_BAD_PTR",\n'
            '    "VK_NEG_ERR",\n'
            '    "VK_MIN_I64",\n'
            '    "g_kvm_counter",\n'
            '    "kvm_open_device",\n'
            '    "kvm_apply_ioctl",\n'
            '    "kvm_read_counter",\n'
            "]\n"
            'strip-prefix = "kvm_"\n'
            'realtime-safe = ["kvm_apply_ioctl", "kvm_read_counter"]\n'
            "\n[native.bindings.rename]\n"
            'kvm_open_device = "openDevice"\n'
            'kvm_apply_ioctl = "applyIoctl"\n'
            'VK_WHOLE_SIZE = "wholeSize"\n'
            'KVM_MAP_FAILED = "mapFailed"\n'
            'KVM_EXT_NAME = "extName"\n'
            'g_kvm_counter = "deviceCounter"\n'
            "\n[native.bindings.enums.KvmIoctl]\n"
            'symbols = ["KVM_GET_API_VERSION", "KVM_RUN", "KVM_SET_USER_MEMORY_REGION", "KVM_REGION_ALIGN", "KVM_TAG_BYTES"]\n'
            'strip-prefix = "KVM_"\n'
            'style = "camelCase"\n'
            "\n[native.bindings.enums.KvmIoctl.rename]\n"
            'KVM_RUN = "runVcpu"\n'
            "\n[native.bindings.enums.ProtFlags]\n"
            'symbols = ["PROT_READ", "PROT_WRITE", "PROT_EXEC"]\n'
            'strip-prefix = "PROT_"\n'
            'style = "preserve"\n'
            "\n[native.bindings.enums.VkConst]\n"
            'symbols = ["VK_LAYER_NAME", "VK_BAD_PTR", "VK_NEG_ERR", "VK_MIN_I64"]\n'
            'strip-prefix = "VK_"\n'
            'style = "camelCase"\n'
            "\n[native.bindings.macro-wrappers.makeApiVersion]\n"
            'macro = "VK_MAKE_API_VERSION"\n'
            'params = ["uint32_t variant", "uint32_t major", "uint32_t minor", "uint32_t patch"]\n'
            'returns = "uint32_t"\n'
            "realtime-safe = true\n"
            "\n[native.bindings.macro-wrappers.setRegionFlag]\n"
            'macro = "SET_REGION_FLAG"\n'
            'params = ["struct kvm_userspace_memory_region* reg", "uint32_t bit"]\n'
            'returns = "void"\n'
            "realtime-safe = true\n"
        ),
    )
    _write_kvm_vk_header(root)
    (root / "src/KvmVkApi.btrc").write_text("", encoding="utf-8")
    source = root / "src/Main.btrc"
    source.write_text(
        "import ./KvmVkApi.btrc;\n"
        "\n"
        "@realtime int verifyRealtime(int fd) {\n"
        "    if (KvmIoctl.setUserMemoryRegion != 0x4020AE46UL) { return 1; }\n"
        "    if (KvmIoctl.runVcpu != 0x0000AE80UL) { return 2; }\n"
        "    if (KvmIoctl.getApiVersion != 0x0000AE00UL) { return 3; }\n"
        "    if (KvmIoctl.regionAlign != 8UL) { return 4; }\n"
        "    if (KvmIoctl.tagBytes != 16UL) { return 5; }\n"
        "    if ((ProtFlags.READ | ProtFlags.WRITE | ProtFlags.EXEC) != 7u) { return 6; }\n"
        "    if (wholeSize != 18446744073709551615ULL) { return 7; }\n"
        "    if (VkConst.negErr != -42) { return 8; }\n"
        "    if (VkConst.minI64 != (-9223372036854775807LL - 1LL)) { return 9; }\n"
        "    if (VkConst.layerName == null || VkConst.badPtr == null) { return 10; }\n"
        "    if (mapFailed == null || extName == null) { return 11; }\n"
        "    uint32_t ver = makeApiVersion(0u, 1u, 3u, 275u);\n"
        "    if (ver != ((1u << 22u) | (3u << 12u) | 275u)) { return 12; }\n"
        "    struct kvm_userspace_memory_region region;\n"
        "    region.slot = 1u;\n"
        "    region.flags = 0u;\n"
        "    region.guest_phys_addr = 0x1000ULL;\n"
        "    region.memory_size = 4096ULL;\n"
        "    region.userspace_addr = 0x2000ULL;\n"
        "    setRegionFlag(&region, 0x10u);\n"
        "    if (applyIoctl(fd, KvmIoctl.setUserMemoryRegion, &region) != 0) { return 13; }\n"
        "    deviceCounter = 19;\n"
        "    if (read_counter() != 19) { return 14; }\n"
        "    return 0;\n"
        "}\n"
        "\n"
        "int main() {\n"
        "    int fd = openDevice(extName);\n"
        "    if (fd != 42) { return 20; }\n"
        "    return verifyRealtime(fd);\n"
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

    executable = tmp_path / "macro_proj"
    NativePlanBuilder().build(plan_path=plan, generated_c=generated, output=executable)
    completed = subprocess.run(
        [str(executable)], capture_output=True, timeout=RUN_TIMEOUT
    )
    assert completed.returncode == 0, completed.stderr


@pytest.mark.parametrize(
    ("extra_toml", "program_body", "expected"),
    [
        pytest.param(
            '\n[native.bindings.enums.Bad]\nsymbols = ["kvm_read_counter"]\n',
            "int main() { return 0; }\n",
            "requires selected C constants",
            id="enums-non-constant",
        ),
        pytest.param(
            '\n[native.bindings.enums.Bad]\nsymbols = ["PROT_READ"]\nstyle = "PascalCase"\n',
            "int main() { return 0; }\n",
            "style must be 'preserve' or 'camelCase'",
            id="enums-bad-style",
        ),
        pytest.param(
            '\n[native.bindings.enums.One]\nsymbols = ["PROT_READ"]\n'
            '\n[native.bindings.enums.Two]\nsymbols = ["PROT_READ"]\n',
            "int main() { return 0; }\n",
            "belongs to multiple namespaces",
            id="enums-duplicate-symbol",
        ),
        pytest.param(
            '\n[native.bindings.rename]\nPROT_READ = "protRead"\n'
            '\n[native.bindings.enums.Prot]\nsymbols = ["PROT_READ"]\n',
            "int main() { return 0; }\n",
            "cannot also appear in top-level rename",
            id="enums-conflicts-rename",
        ),
        pytest.param(
            '\n[native.bindings.rename]\nkvm_userspace_memory_region = "KvmRegion"\n',
            "int main() { return 0; }\n",
            "rename applies only to selected C functions, constants, and globals",
            id="rename-struct-rejected",
        ),
        pytest.param(
            '\n[native.bindings.macro-wrappers.badFn]\nmacro = "VK_MAKE_API_VERSION"\nreturns = "NoSuchType"\n',
            "int main() { return 0; }\n",
            "unsupported C type 'NoSuchType'",
            id="macro-wrapper-bad-type",
        ),
        pytest.param(
            '\n[native.bindings.macro-wrappers.nonRtVer]\nmacro = "VK_MAKE_API_VERSION"\n'
            'params = ["uint32_t a", "uint32_t b", "uint32_t c", "uint32_t d"]\n'
            'returns = "uint32_t"\nrealtime-safe = false\n',
            "@realtime uint32_t bad() { return nonRtVer(0u, 1u, 0u, 0u); }\nint main() { return (int)bad(); }\n",
            "@realtime",
            id="macro-wrapper-non-realtime-from-realtime",
        ),
    ],
)
def test_native_macro_projection_validation_parity(
    semantic_btrcc: Path,
    tmp_path: Path,
    extra_toml: str,
    program_body: str,
    expected: str,
) -> None:
    root = tmp_path / "project"
    _manifest(
        root,
        "macroReject",
        native=(
            '\n[[native.bindings]]\nmodule = "KvmVkApi"\nheader = "KvmVkApi.h"\n'
            'language = "c"\nstandard = "c11"\n'
            'symbols = ["kvm_userspace_memory_region", "PROT_READ", "kvm_read_counter"]\n'
            + extra_toml
        ),
    )
    _write_kvm_vk_header(root)
    (root / "src/KvmVkApi.btrc").write_text("", encoding="utf-8")
    source = root / "src/Main.btrc"
    source.write_text("import ./KvmVkApi.btrc;\n" + program_body, encoding="utf-8")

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
