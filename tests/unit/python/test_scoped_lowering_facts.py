"""Preparing program facts must leave each shard's declarations private to its lowering session."""

from __future__ import annotations

from tests.unit.python.test_modular_headers import _parse_modular, _run_compile


def test_scoped_lowering_does_not_publish_an_imported_span(compiler, tmp_path, request):
    """Visiting an imported method for error analysis must not add its Span layout to a consumer."""
    source = tmp_path / "src"
    source.mkdir()
    (source / "Meter.btrc").write_text(
        "class Meter {\n"
        "    public Meter() {}\n"
        "    public int channels() { return 2; }\n"
        "    public int samples(Span<float> frames) { return (int)frames.length(); }\n"
        "}\n"
    )
    consumer = source / "Consumer.btrc"
    consumer.write_text('import "./Meter.btrc";\nint width() { return (new Meter()).channels() + 1; }\n')
    (source / "Main.btrc").write_text('import "./Consumer.btrc";\nint main() { return width(); }\n')

    def emit(label, cache):
        proc, units, headers, primary = _run_compile(
            compiler,
            request,
            source,
            "Main.btrc",
            tmp_path / label,
            tmp_path / cache,
            ["--strict-imports", "--no-stdlib"],
        )
        assert proc.returncode == 0, proc.stderr
        return (units, headers, primary), proc.stderr

    cold, _ = emit("cold", "reuse")
    owners = [name for name, text in cold[1].items() if "struct btrc_Span_float {" in text]
    assert len(owners) == 1 and owners[0].startswith("unit-Meter-")
    consumer.write_text(consumer.read_text().replace("+ 1", "+ 3"))
    edited, timing = emit("edited", "reuse")
    assert _parse_modular(timing) == (1, 2, 1), timing
    assert edited[0] != cold[0]
    assert edited[1] == cold[1]
    clean, _ = emit("fresh", "clean")
    assert edited == clean
