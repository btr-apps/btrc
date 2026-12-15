"""Raw C declarations belong to their native header even when its importer is outside the current scope."""

from src.compiler.python.application.compiler import Compiler
from src.compiler.python.application.pipeline import CompilationPipeline
from src.compiler.python.application.results import CompilerOptions
from src.compiler.python.frontend import stage
from src.compiler.python.frontend.sources import StdlibRepository
from tests.harness.module_records import RecordingCache
from tests.harness.native import NativeBindingPackage
from tests.unit.python import test_modular_headers
from tests.unit.python.test_auxiliary_executables import compiler_environment
from tests.unit.python.test_modular_headers import _parse_modular, _run_compile


def test_native_typedef_outside_scoped_imports(compiler, request, tmp_path, monkeypatch):
    NativeBindingPackage.require_reader()
    library = tmp_path / "src" / "stdlib"
    library.mkdir(parents=True)
    if compiler != "python":
        compiler_environment(library)
        monkeypatch.setattr(test_modular_headers, "ROOT", tmp_path)
    (library / "DriverImports.h").write_text(
        "#pragma once\n#include <stddef.h>\nstatic inline int readCount(size_t count) { return (int)count; }\n"
    )
    (library / "btrc.toml").write_text(
        'manifest-version = 1\n[package]\nname = "btrc_stdlib_runtime"\nexports = ["Driver"]\n'
        '[[native.bindings]]\nmodule = "Driver"\nheader = "DriverImports.h"\n'
        'language = "c"\nstandard = "c11"\nsymbols = ["readCount"]\n'
    )
    (library / "Driver.btrc").write_text("int driverCount() { return readCount((size_t)1); }\n")
    layout = tmp_path / "Layout.btrc"
    layout.write_text("int create() { return 1; }\n")
    (tmp_path / "Workspace.btrc").write_text(
        'import "./Layout.btrc";\nstring label() { int value = create(); return f"Item {value}"; }\n'
    )
    main = tmp_path / "Main.btrc"
    main.write_text(
        'import "./Workspace.btrc";\nimport Library.Driver;\nint main() { string name = label(); return driverCount(); }\n'
    )
    shared = RecordingCache()

    def emit(label, store):
        if compiler == "python":
            pipeline = CompilationPipeline(frontend=stage.FrontendStage(StdlibRepository(directory=str(library))))
            options = CompilerOptions(
                include_stdlib=False,
                module_units=True,
                batch_runtime=True,
                units_prefix=str(tmp_path / "app"),
                profile=True,
            )
            result = Compiler(pipeline, shared if store == "reuse" else RecordingCache()).compile(
                main.read_text(), str(main), options
            )
            assert result.successful, (result.failure, result.diagnostics)
            return "\n".join(result.profile), (
                dict(zip(result.c_unit_names, result.c_units, strict=True)),
                result.c_headers,
                result.c_source,
            )
        proc, units, headers, primary = _run_compile(
            compiler,
            request,
            tmp_path,
            main.name,
            tmp_path / label,
            tmp_path / store,
            ["--no-stdlib", "--strict-imports", "--batch-runtime"],
        )
        assert proc.returncode == 0, proc.stderr
        return proc.stderr, (units, headers, primary)

    emit("cold", "reuse")
    layout.write_text("int create(int delta = 0) { return 1 + delta; }\n")
    log, scoped = emit("scoped", "reuse")
    _, clean = emit("clean", "fresh")
    analyzed, reused, _ = _parse_modular(log) or (None, None, None)
    assert (analyzed, reused) == (2, 2), log
    assert scoped == clean
    text = next(c for name, c in clean[0].items() if "unit-Workspace-" in name)
    assert "size_t" in text and "DriverImports.h" in text
    assert '#include "unit-Layout-' in text
    assert '#include "unit-Driver-' not in text
