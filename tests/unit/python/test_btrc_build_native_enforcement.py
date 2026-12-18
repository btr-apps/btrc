"""`btrc-build` enforces the native boundary of a safe build.

Covers:
1. SDK source checks require a `btrc-native-justification:` first comment on
   every native file, except generated files and declared vendored trees.
2. The dynamic dependency audit: libraries loaded by name, `dlsym` targets,
   provider btrc literals and manifest libraries pass only when the
   first-party allowlist admits them. cuBLAS, NCCL and other third-party
   runtimes fail.
3. A build refuses native records from a package outside the SDK.
4. `btrc-build native-residue` lists the files a link plan compiles with
   language, lines and justification kind.
"""

from __future__ import annotations

import hashlib
import json
import subprocess
from pathlib import Path

import pytest

from tests.unit.python.test_btrc_build_cli import _compile_btrc_build, _run_cli, _write_text

JUSTIFIED = "/* btrc-native-justification: abi — declares the provider entry point the runtime calls. */\n"


@pytest.fixture(scope="module")
def btrc_build(tmp_path_factory: pytest.TempPathFactory) -> Path:
    return _compile_btrc_build(tmp_path_factory.mktemp("btrc-build-native-enforcement"))[0]


def _sdk(root: Path, files: dict[str, str]) -> Path:
    """An SDK workspace whose native_source_hash matches `files`."""

    for rel, text in files.items():
        _write_text(root / rel, text)
    native = sorted(rel for rel in files if not rel.endswith((".btrc", ".toml")))
    record = "".join(f"{hashlib.sha256((root / rel).read_bytes()).hexdigest()}  {rel}\n" for rel in native)
    digest = hashlib.sha256(record.encode()).hexdigest()
    _write_text(root / "btrc.toml", f'manifest-version = 1\n[checks]\nnative_source_hash = "{digest}"\n')
    return root


def _check(binary: Path, root: Path) -> subprocess.CompletedProcess[str]:
    return _run_cli(binary, ["check", "--sources"], cwd=root, extra_env={"BTRC_HOME": str(root / "src")})


def _output(result: subprocess.CompletedProcess[str]) -> str:
    return result.stdout + result.stderr


class TestJustification:
    def test_native_file_without_justification_fails(self, btrc_build: Path, tmp_path: Path) -> None:
        root = _sdk(tmp_path / "sdk", {"src/Provider.c": "int provider(void);\n"})
        result = _check(btrc_build, root)
        assert result.returncode != 0
        assert "src/Provider.c: the first comment must be 'btrc-native-justification:" in _output(result)

    @pytest.mark.parametrize(
        "header",
        [
            JUSTIFIED,
            "// btrc-native-justification: hardware - programs the device registers the driver maps.\n",
            "#include <stdint.h>\n/*\n * btrc-native-justification: bootstrap — the runtime needs this\n * before any btrc code can run.\n */\n",
        ],
    )
    def test_justified_native_file_passes(self, btrc_build: Path, tmp_path: Path, header: str) -> None:
        root = _sdk(tmp_path / "sdk", {"src/Provider.c": header + "int provider(void);\n"})
        result = _check(btrc_build, root)
        assert result.returncode == 0, _output(result)

    @pytest.mark.parametrize(
        ("header", "words"),
        [
            ("/* btrc-native-justification: convenience — easier in C. */\n", "unknown justification 'convenience'"),
            ("/* btrc-native-justification: abi */\n", "separate the 'abi' justification from its reason"),
            ("/* btrc-native-justification: abi — C. */\n", "give the 'abi' justification a one-sentence reason"),
            ("int early;\n" + JUSTIFIED, "the file has no leading comment"),
            ("/* Provider entry points. */\n" + JUSTIFIED, "the first comment must be"),
        ],
    )
    def test_malformed_justification_fails(self, btrc_build: Path, tmp_path: Path, header: str, words: str) -> None:
        root = _sdk(tmp_path / "sdk", {"src/Provider.c": header + "int provider(void);\n"})
        result = _check(btrc_build, root)
        assert result.returncode != 0
        assert words in _output(result)

    def test_scripts_use_their_own_comment_syntax(self, btrc_build: Path, tmp_path: Path) -> None:
        root = _sdk(
            tmp_path / "sdk",
            {
                "src/runtime/tool.py": "#!/usr/bin/env python3\n# btrc-native-justification: bootstrap — plans the link before btrc-build exists.\n",
                "src/stdlib/Web/Host.js": "// btrc-native-justification: abi — WebAssembly reaches the DOM only through JavaScript imports.\n",
            },
        )
        result = _check(btrc_build, root)
        assert result.returncode == 0, _output(result)

    def test_generated_and_vendored_files_are_exempt(self, btrc_build: Path, tmp_path: Path) -> None:
        root = _sdk(
            tmp_path / "sdk",
            {
                "src/stdlib/Core/Policy.generated.h": "#define BTRC_POLICY 1\n",
                "src/stdlib/GPU/Vulkan/khronos/vulkan_core.h": "#define VK_VERSION_1_0 1\n",
            },
        )
        result = _check(btrc_build, root)
        assert result.returncode == 0, _output(result)


class TestDynamicDependencies:
    @pytest.mark.parametrize(
        ("body", "words"),
        [
            ('void* h = dlopen("libcublas.so.12", RTLD_NOW);\n', "is cuBLAS, a third-party runtime"),
            ('HMODULE h = LoadLibraryA("cublas64_12.dll");\n', "is cuBLAS, a third-party runtime"),
            ('void* f = dlsym(h, "ncclAllReduce");\n', "entry point 'ncclAllReduce' belongs to NCCL"),
            ('FARPROC f = GetProcAddress(h, "cublasSgemm_v2");\n', "belongs to cuBLAS"),
            ('void* h = dlopen("libsqlite3.so.0", RTLD_NOW);\n', "is SQLite, a third-party runtime"),
            ('void* h = dlopen("libvendorcodec.so", RTLD_NOW);\n', "is not a first-party system, GPU driver, platform SDK or toolkit library"),
        ],
    )
    def test_third_party_loads_fail(self, btrc_build: Path, tmp_path: Path, body: str, words: str) -> None:
        root = _sdk(tmp_path / "sdk", {"src/runtime/gpu/Loader.c": JUSTIFIED + body})
        result = _check(btrc_build, root)
        assert result.returncode != 0
        assert "runtime/gpu/Loader.c:2" in _output(result)
        assert words in _output(result)

    @pytest.mark.parametrize(
        "body",
        [
            'void* h = dlopen("libvulkan.so.1", RTLD_NOW);\n',
            'void* h = dlopen("libcuda.so.1", RTLD_NOW);\n',
            'HMODULE h = LoadLibraryW(L"user32.dll");\n',
            'void* h = dlopen("/usr/lib/libobjc.A.dylib", RTLD_NOW);\n',
            'id b = [NSBundle bundleWithPath:@"/System/Library/Frameworks/FSKit.framework"];\n',
            'snprintf(path, sizeof path, "%s/libbtrc-toolkit-%s.so", dir, name);\n',
            '/* dlopen("libcublas.so") in a comment is not a load. */\n',
        ],
    )
    def test_first_party_loads_pass(self, btrc_build: Path, tmp_path: Path, body: str) -> None:
        root = _sdk(tmp_path / "sdk", {"src/runtime/gpu/Loader.c": JUSTIFIED + body})
        result = _check(btrc_build, root)
        assert result.returncode == 0, _output(result)

    def test_included_header_is_audited(self, btrc_build: Path, tmp_path: Path) -> None:
        root = _sdk(
            tmp_path / "sdk",
            {
                "src/stdlib/GPU/Cuda/Cuda.c": JUSTIFIED + '#include "Blas.h"\n',
                "src/stdlib/GPU/Cuda/Blas.h": JUSTIFIED + 'static const char* blas = "libnccl.so.2";\n',
            },
        )
        result = _check(btrc_build, root)
        assert result.returncode != 0
        assert "stdlib/GPU/Cuda/Blas.h:2" in _output(result) and "NCCL" in _output(result)

    def test_android_bare_library_names_are_audited(self, btrc_build: Path, tmp_path: Path) -> None:
        good = JUSTIFIED + 'class Shim { static { System.loadLibrary("btrcprogram"); } }\n'
        bad = JUSTIFIED + 'class Shim { static { System.loadLibrary("cudnn"); } }\n'
        root = _sdk(tmp_path / "good", {"src/stdlib/UI/Android/Shim.java": good})
        assert _check(btrc_build, root).returncode == 0
        root = _sdk(tmp_path / "bad", {"src/stdlib/UI/Android/Shim.java": bad})
        result = _check(btrc_build, root)
        assert result.returncode != 0 and "is cuDNN, a third-party runtime" in _output(result)

    def test_provider_btrc_cannot_name_foreign_entry_points(self, btrc_build: Path, tmp_path: Path) -> None:
        provider = 'class Gemm {\n\tclass string entry() { return "cublasGemmEx"; }\n}\n'
        root = _sdk(tmp_path / "sdk", {"src/stdlib/GPU/Gemm.btrc": provider})
        result = _check(btrc_build, root)
        assert result.returncode != 0
        assert "stdlib/GPU/Gemm.btrc:2: entry point 'cublasGemmEx' belongs to cuBLAS" in _output(result)

    def test_provider_btrc_cannot_load_third_party_libraries(self, btrc_build: Path, tmp_path: Path) -> None:
        provider = 'class Blas {\n\tclass string path() { return "/opt/cuda/lib64/libcublasLt.so.12"; }\n}\n'
        root = _sdk(tmp_path / "sdk", {"src/stdlib/GPU/Blas.btrc": provider})
        result = _check(btrc_build, root)
        assert result.returncode != 0 and "is cuBLAS" in _output(result)

    @pytest.mark.parametrize(
        ("table", "name", "ok"),
        [
            ("native.libraries", "vulkan", True),
            ("native.libraries", "advapi32", True),
            ("native.frameworks", "Metal", True),
            ("native.pkg-config", "gtk4", True),
            ("native.libraries", "cublas", False),
            ("native.libraries", "nccl", False),
            ("native.libraries", "vncclient", False),
            ("native.pkg-config", "sdl2", False),
            ("native.frameworks", "Sparkle", False),
        ],
    )
    def test_manifest_libraries_are_audited(self, btrc_build: Path, tmp_path: Path, table: str, name: str, ok: bool) -> None:
        manifest = f'manifest-version = 1\n[package]\nname = "gpu"\n\n[[{table}]]\nname = "{name}"\n'
        root = _sdk(tmp_path / "sdk", {"src/stdlib/GPU/btrc.toml": manifest})
        result = _check(btrc_build, root)
        assert (result.returncode == 0) is ok, _output(result)
        if not ok:
            assert f"stdlib/GPU/btrc.toml: [[{table}]]" in _output(result)


class TestBuildPath:
    def test_build_refuses_native_records_outside_the_sdk(self, btrc_build: Path, tmp_path: Path) -> None:
        """A library workspace that compiles its own native source fails after compile, before link.

        An application manifest is refused by the compiler already; a plain
        library workspace is not, so the dependency audit is what stops it.
        """

        ws = tmp_path / "vendor"
        _write_text(
            ws / "btrc.toml",
            'manifest-version = 1\n[package]\nname = "vendor"\nexports = []\n\n'
            '[[native.sources]]\npath = "gain.c"\nlanguage = "c"\nstandard = "c11"\nmodules = ["Gain"]\n\n'
            '[workspace]\nbuild_dir = "build"\n\n[lib.gain]\nentry = "Gain.btrc"\n',
        )
        _write_text(ws / "Gain.btrc", '@export("gain_unity")\n@noThrow\nint unity() { return 1; }\n')
        _write_text(ws / "gain.c", JUSTIFIED + "int vendor_gain(void) { return 1; }\n")
        result = _run_cli(btrc_build, ["build", "gain"], cwd=ws)
        assert result.returncode != 0
        assert "(dependency audit)" in _output(result)
        assert "package 'vendor'" in _output(result)
        assert "move native bindings and providers into the SDK" in _output(result)
        assert not any((ws / "build").rglob("*gain*.dylib")) and not any((ws / "build").rglob("*gain*.so"))


class TestNativeResidue:
    def test_inventory_lists_plan_files_with_justification(self, btrc_build: Path, tmp_path: Path) -> None:
        sdk = tmp_path / "sdk" / "src"
        package = sdk / "stdlib" / "Audio"
        _write_text(package / "Host.c", JUSTIFIED + "int host(void) {\n\treturn 0;\n}\n")
        _write_text(package / "Host.h", "int host(void);\n")
        _write_text(package / "Policy.generated.h", "#define POLICY 1\n")
        plan = {
            "packages": [{"dependencies": [], "name": "audio", "root": str(package)}],
            "units": [{"language": "c", "package": "audio", "path": str(package / "Host.c"), "standard": "c11"}],
            "headers": [
                {"package": "audio", "path": str(package / "Host.h")},
                {"package": "audio", "path": str(package / "Policy.generated.h")},
            ],
            "generated-units": [
                {"language": "c", "memory-management": "manual", "name": "adapter", "source": "int a;\nint b;\n", "standard": "c11"}
            ],
        }
        plan_path = tmp_path / "app.link.json"
        plan_path.write_text(json.dumps(plan), encoding="utf-8")
        result = _run_cli(
            btrc_build,
            ["native-residue", "--plan", str(plan_path), "--json"],
            cwd=tmp_path,
            extra_env={"BTRC_HOME": str(sdk)},
        )
        assert result.returncode == 0, _output(result)
        rows = {row["path"]: row for row in json.loads(result.stdout)}
        assert rows["stdlib/Audio/Host.c"] == {
            "justification": "abi",
            "language": "c",
            "lines": 4,
            "path": "stdlib/Audio/Host.c",
            "role": "unit",
        }
        assert rows["stdlib/Audio/Host.h"]["justification"] == "missing"
        assert rows["stdlib/Audio/Policy.generated.h"]["justification"] == "generated"
        assert rows["<generated adapter>"]["justification"] == "generated"

        table = _run_cli(
            btrc_build, ["native-residue", "--plan", str(plan_path)], cwd=tmp_path, extra_env={"BTRC_HOME": str(sdk)}
        )
        assert table.returncode == 0, _output(table)
        assert "By justification:" in table.stdout and "missing" in table.stdout
