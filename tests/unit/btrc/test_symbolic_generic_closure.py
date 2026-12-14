"""Symbolic template demand lists and substitution closure parity (Stage M3)."""

from __future__ import annotations

import os
import re
from pathlib import Path

from tests.unit.btrc.diagnostic_harness import diagnostic_identity
from tests.unit.btrc.selfhost_snippet_harness import (
    compile_reference_source,
    compile_source,
    run_in_repo,
    strict_build_and_run,
)

SYMBOLIC_CLOSURE_PROGRAM = """
class Box<T> {
    public T value;
    public Box(T value) { self.value = value; }
    public T get() { return self.value; }
}

class Pair<A, B> {
    public A first;
    public B second;
    public Pair(A first, B second) {
        self.first = first;
        self.second = second;
    }
}

class Parent<P> {
    public Box<P> boxed;
    public Parent(P v) { self.boxed = new Box<P>(v); }
    public Box<P> readBoxed() { return self.boxed; }
}

class Child<X> extends Parent<Pair<X, int>> {
    public Child(X v) {
        super(new Pair<X, int>(v, 7));
    }
    public Box<Pair<X, int>> expose() { return self.readBoxed(); }
}

class Adder<T> {
    public T combine(T a, T b) { return a + b; }
}

class Num {
    public int v;
    public Num(int v) { self.v = v; }
    public Num __add__(Num other) { return new Num(self.v + other.v); }
}

class Mapper {
    public Box<U> wrap<U>(U item) { return new Box<U>(item); }
}

class Pipeline<T> {
    private Mapper mapper;
    public Pipeline() { self.mapper = new Mapper(); }
    public Box<T> run(T item) { return self.mapper.wrap(item); }
}

int main() {
    Child<int> c1 = new Child<int>(3);
    Child<string> c2 = new Child<string>("hi");
    Adder<int> ai = new Adder<int>();
    Adder<Num> an = new Adder<Num>();
    Num sum = an.combine(new Num(10), new Num(20));
    Pipeline<int> pi = new Pipeline<int>();
    Pipeline<Num> pn = new Pipeline<Num>();
    Box<int> bi = pi.run(42);
    Box<Num> bn = pn.run(sum);
    if (c1.expose().get().first != 3 || c1.expose().get().second != 7) { return 1; }
    if (c2.expose().get().second != 7) { return 2; }
    if (ai.combine(4, 5) != 9 || bn.get().v != 30 || bi.get() != 42) { return 3; }
    return 0;
}
"""

GROWTH_CYCLE_PROGRAM = """
class Pair<A, B> {
    public A first;
    public B second;
    public Pair(A first, B second) {
        self.first = first;
        self.second = second;
    }
}

class Chain<T> {
    public Chain<Pair<T, int>>? next;
    public Chain() { self.next = null; }
}

int main() {
    Chain<int> c = new Chain<int>();
    return 0;
}
"""


def test_symbolic_closure_matches_reference_byte_identically_without_fallback(
    semantic_btrcc: Path,
    tmp_path: Path,
) -> None:
    reference, reference_c = compile_reference_source(tmp_path, SYMBOLIC_CLOSURE_PROGRAM)
    assert reference.returncode == 0, reference.stderr

    program = tmp_path / "program.btrc"
    selfhost_c = tmp_path / "selfhost.c"
    program.write_text(SYMBOLIC_CLOSURE_PROGRAM)
    selfhost = run_in_repo(
        [str(semantic_btrcc), "--no-stdlib", str(program)],
        env={**os.environ, "BTRC_TIMING": "1"},
        timeout=30,
    )
    assert selfhost.returncode == 0, selfhost.stderr
    selfhost_c.write_text(selfhost.stdout)

    assert selfhost_c.read_text() == reference_c.read_text()

    closure_notes = re.findall(r"instance-closure=class:(\d+)\+(\d+)r,method:(\d+)\+(\d+)r", selfhost.stderr)
    assert closure_notes, selfhost.stderr
    total_fallback = sum(int(fb) + int(mfb) for fb, _, mfb, _ in closure_notes)
    total_symbolic = sum(int(sym) + int(msym) for _, sym, _, msym in closure_notes)
    assert total_fallback == 0, f"expected zero fallbacks, saw {closure_notes}"
    assert total_symbolic > 0, f"expected symbolic substitutions, saw {closure_notes}"

    strict_build_and_run(selfhost_c, tmp_path / "selfhost-symbolic")
    strict_build_and_run(reference_c, tmp_path / "reference-symbolic")


def test_symbolic_closure_refuses_growing_cycle_identically(
    semantic_btrcc: Path,
    tmp_path: Path,
) -> None:
    reference, _ = compile_reference_source(tmp_path, GROWTH_CYCLE_PROGRAM)
    selfhost, _ = compile_source(semantic_btrcc, tmp_path, GROWTH_CYCLE_PROGRAM)
    assert reference.returncode == 1, reference.stderr
    assert selfhost.returncode == 1, selfhost.stderr
    assert diagnostic_identity(selfhost.stderr) == diagnostic_identity(reference.stderr)
    assert "grows its own type arguments" in selfhost.stderr
