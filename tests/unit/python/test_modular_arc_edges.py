"""Scoped ARC edge stores use the same runtime type candidates as a complete compilation."""

from __future__ import annotations

from tests.unit.python.test_modular_headers import _parse_modular, _run_compile


def test_runtime_visitor_outside_owner_imports(compiler, request, tmp_path):
    """A downstream class may have a visitor without belonging to a retain cycle."""
    src = tmp_path / "src"
    src.mkdir()
    (src / "Api.btrc").write_text(
        "interface Listener { int value(); }\n"
        "interface ChildListener extends Listener { int extra(); }\n"
        "class Base { public Base() {} }\n"
        "class Payload { public Payload() {} }\n"
        "class Container { public Payload value; public Container(Payload p) { self.value = p; } }\n"
    )
    owner = src / "Owner.btrc"
    text = (
        'import "./Api.btrc";\n'
        "class Owner {\n"
        "    public Listener callback;\n"
        "    public Base base;\n"
        "    public Payload plain;\n"
        "    public Container known;\n"
        "    public Owner(Listener callback, Base base, Payload plain) {\n"
        "        self.callback = callback; self.base = base; self.plain = plain; self.known = Container(plain);\n"
        "    }\n"
        "    public int value() { return 1; }\n"
        "}\n"
    )
    owner.write_text(text)
    (src / "Main.btrc").write_text(
        'import "./Api.btrc";\n'
        'import "./Owner.btrc";\n'
        "class Worker extends Base implements ChildListener {\n"
        "    public Payload payload;\n"
        "    public Worker(Payload p) { self.payload = p; }\n"
        "    public int value() { return 3; }\n"
        "    public int extra() { return 4; }\n"
        "}\n"
        "int main() { Payload p = Payload(); Worker w = Worker(p); Owner o = Owner(w, w, p); return o.value(); }\n"
    )

    def emit(label, cache):
        result, units, headers, primary = _run_compile(
            compiler,
            request,
            src,
            "Main.btrc",
            tmp_path / label,
            tmp_path / cache,
            ["--strict-imports", "--no-stdlib", "--batch-runtime"],
        )
        assert result.returncode == 0, result.stderr
        return result.stderr, (units, headers, primary)

    emit("cold", "reuse")
    owner.write_text(text.replace("return 1;", "return 2;"))
    log, scoped = emit("scoped", "reuse")
    assert _parse_modular(log) == (1, 2, 1), log
    _, clean = emit("clean", "fresh")
    unit = next(code for name, code in clean[0].items() if name.startswith("program.unit-Owner-"))
    for field in ("callback", "base", "plain"):
        stores = [line for line in unit.splitlines() if "__btrc_arc_replace_edge" in line and f"->{field})" in line]
        assert len(stores) == 2, stores
        assert all(("__btrc_arc_replace_edge_acyclic(" in line) == (field == "plain") for line in stores), stores
    assert scoped == clean

    # Disconnect just the base class. The owner has no import pointing back
    # to Worker, yet its base slot must now regain the acyclic fast path.
    main = src / "Main.btrc"
    main.write_text(
        main.read_text().replace("Worker extends Base", "Worker").replace("Owner(w, w, p)", "Owner(w, Base(), p)")
    )
    _, removed = emit("removed", "reuse")
    _, rebuilt = emit("rebuilt", "new")
    assert removed == rebuilt
    revised = next(code for name, code in removed[0].items() if name.startswith("program.unit-Owner-"))
    assert any("__btrc_arc_replace_edge_acyclic(" in line and "->base)" in line for line in revised.splitlines())
    assert any("__btrc_arc_replace_edge(" in line and "->callback)" in line for line in revised.splitlines())
