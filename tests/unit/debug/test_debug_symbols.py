"""The DAP and offline stack traces must present the same btrc names."""

import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from src.compiler.python.analyzer.types import TypeIdentity
from src.compiler.python.syntax.ast.generated import TypeExpr
from src.devex.debug.backend.lldb import LldbSession
from src.devex.debug.backend.symbols import LinuxTrace, MethodSymbol, TraceFrame

SOURCE = Path(__file__).resolve().parents[2] / "native/debug/TracePoint.btrc"


def test_lldb_and_linux_share_source_names_and_keep_native_coordinates():
    session = object.__new__(LldbSession)
    file = SimpleNamespace(GetDirectory=lambda: str(SOURCE.parent), GetFilename=lambda: SOURCE.name)
    location = SimpleNamespace(GetFileSpec=lambda: file, GetLine=lambda: 5, GetColumn=lambda: 10)
    frame = SimpleNamespace(GetFunctionName=lambda: "Trace_Point_read_value", GetLineEntry=lambda: location)
    session.process = SimpleNamespace(GetThreadByID=lambda thread: [frame])
    session._frames = {}
    session._next_id = 1
    assert session.stack_frames(1) == [
        {
            "id": 1,
            "name": "Trace_Point.read_value",
            "line": 5,
            "column": 10,
            "source": {"name": SOURCE.name, "path": str(SOURCE)},
        }
    ]
    saved = TraceFrame(0x1010, frame.GetFunctionName(), str(SOURCE), 5, 10)
    assert str(saved) == f"0x1010 Trace_Point.read_value at {SOURCE}:5:10"


def test_method_lookup_uses_real_declarations_and_refreshes_after_an_edit(tmp_path):
    path = tmp_path / "Program.btrc"
    name = "Trace_Point_read_value"
    assert MethodSymbol.display(name, str(path), 5) == name
    path.write_text(SOURCE.read_text() + f"int {name}() {{ return 1; }}\n")
    assert MethodSymbol.display(name, str(path), 4) == "Trace_Point.read_value"
    assert MethodSymbol.display(name, str(path), 8) == name
    assert MethodSymbol.display(name, str(path.with_suffix(".c")), 5) == name
    assert MethodSymbol.display(name, str(path), 0) == name
    path.write_text(SOURCE.read_text().replace("read_value", "different"))
    assert MethodSymbol.display(name, str(path), 5) == name
    path.write_text("/* class Trace_Point { class int read_value() {} } */\n")
    assert MethodSymbol.display(name, str(path), 1) == name
    path.write_text("class Trace_Point {")
    assert MethodSymbol.display(name, str(path), 1) == name


def test_generic_names_follow_the_compilers_specialization_spelling(tmp_path):
    path = tmp_path / "Generic.btrc"
    path.write_text(
        "class Box<T> {\n"
        "    public int amount() { return 1; }\n"
        "    public U pick<U>(U item) { return item; }\n"
        "}\n"
    )
    identity = TypeIdentity()
    integer = TypeExpr(base="int")
    nested = TypeExpr(base="Vector", generic_args=[integer])
    for element in (integer, nested):
        klass = identity.specialization_symbol("Box", [element])
        method = identity.method_instance_symbol("Box", [element], "pick", [element])
        assert MethodSymbol.display(f"{klass}_amount", str(path), 2) == "Box.amount"
        assert MethodSymbol.display(method, str(path), 3) == "Box.pick"
        assert MethodSymbol.display(method, str(path), 2) == method


def test_llvm_reports_all_inline_frames_for_one_instruction_and_keeps_unknown_pcs(monkeypatch):
    def symbolizer(*args):
        assert args == ("llvm-symbolizer", "--output-style=JSON", "--inlines", f"--obj={SOURCE}", "0x10", "0x31")
        return json.dumps(
            [
                {
                    "Address": "0x10",
                    "Symbol": [
                        {"FunctionName": "inner", "FileName": "x.btrc", "Line": 2, "Column": 17},
                        {"FunctionName": "main", "FileName": "x.btrc", "Line": 9, "Column": 5},
                    ],
                },
                {"Address": "0x31", "Symbol": []},
            ]
        )

    monkeypatch.setattr("shutil.which", lambda name: name)
    monkeypatch.setattr(LinuxTrace, "_run", staticmethod(symbolizer))
    assert LinuxTrace.resolve(SOURCE, [0x1011, 0x1032], load_bias=0x1000, return_addresses=True) == [
        TraceFrame(0x10, "inner", "x.btrc", 2, 17),
        TraceFrame(0x10, "main", "x.btrc", 9, 5),
        TraceFrame(0x31, "??", "", 0, 0),
    ]


def test_gnu_fallback_leaves_fault_pc_intact_and_never_fabricates_a_column(monkeypatch):
    def addr2line(*args):
        assert args == ("addr2line", "-a", "-f", "-i", "-e", str(SOURCE), "0x10", "0x30")
        return "0x10\ninner\nx:y.btrc:2 (discriminator 3)\nmain\nx:y.btrc:9\n0x30\n??\n??:?\n"

    monkeypatch.setattr("shutil.which", lambda name: None)
    monkeypatch.setattr(LinuxTrace, "_run", staticmethod(addr2line))
    assert LinuxTrace.resolve(SOURCE, [0x10, 0x30]) == [
        TraceFrame(0x10, "inner", "x:y.btrc", 2, 0),
        TraceFrame(0x10, "main", "x:y.btrc", 9, 0),
        TraceFrame(0x30, "??", "??", 0, 0),
    ]


@pytest.mark.parametrize("addresses", [[], [0], [1 << 65], [1] * 257])
def test_invalid_return_addresses_do_not_launch_tools(addresses):
    with pytest.raises(ValueError):
        LinuxTrace.resolve(SOURCE, addresses, return_addresses=True)
