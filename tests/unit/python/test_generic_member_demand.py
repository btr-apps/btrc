"""A generic field read must not publish a same-named method prototype."""

from tests.unit.python.test_module_units import _compile_and_run_module_frontends


def test_generic_field_reads_preserve_only_called_methods_and_class_references(tmp_path, immutable_btrcc):
    source = tmp_path / "source"
    source.mkdir()
    (source / "Sample.btrc").write_text("""class Sample<T> {
    public T snapshot;
    private T raw;
    public Sample(T seed) { self.snapshot = seed; self.raw = seed; }
    public T snapshot() { return self.snapshot; }
    public T raw() { return self.raw; }
    public T read() { return self.raw; }
    public T through() { return self.read(); }
    public class T identity(T value) { return value; }
}
""")
    (source / "Main.btrc").write_text("""import ./Sample.btrc;
int main() {
    var sample = new Sample<int>(7);
    CFunction<int, int> transform = Sample<int>.identity;
    if (sample.snapshot != 7 || transform(sample.through()) != 7) { return 1; }
    return 0;
}
""")
    generated = _compile_and_run_module_frontends(source, tmp_path, immutable_btrcc, "")
    assert generated["reference"] == generated["selfhost"]
    headers = "\n".join(
        text for name, text in generated["reference"].items() if name.startswith("inst-") and name.endswith(".h")
    )
    assert "btrc_Sample_int_snapshot(" not in headers
    assert "btrc_Sample_int_raw(" not in headers
    assert "btrc_Sample_int_read(" in headers
    assert "btrc_Sample_int_through(" in headers
    assert "btrc_Sample_int_identity(" in headers
