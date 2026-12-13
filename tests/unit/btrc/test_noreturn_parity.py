"""`@noreturn`: both compilers accept and refuse the same programs with the same text.

A dispatched call (`self.m()`, `self.field.m()`) never returns only when the
method it resolves to is declared `@noreturn` (decision R2,
docs/design/modular-compilation.md). The declaration is checked where it is
written: its body must diverge and every override must repeat it. A nullable
diagnostic that the method's body would have proved names the annotation to
add.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from tests.harness.toolchains import host_c_compiler
from tests.unit.btrc.selfhost_snippet_harness import compile_reference_source, compile_source

pytestmark = pytest.mark.skipif(host_c_compiler() is None, reason="needs a C compiler")

BOX = """
class Box {
    public int value;
    public Box(int value) { self.value = value; }
}
"""

ACCESS = "Non-optional access '.value' on nullable type 'Box?' — use '?.value' or check for null"

ACCEPTED = {
    "self-call": """
class Checks {
    public Checks() {}
    @noreturn
    public void fail(string message) { throw message; }
    public int read(Box? box) {
        if (box == null) { self.fail("missing"); }
        return box.value;
    }
}
""",
    "field-call": """
class Reporter {
    public Reporter() {}
    @noreturn public void fail(string message) { throw message; }
}
class User {
    private Reporter reporter = Reporter();
    public User() {}
    public int read(Box? box) {
        if (box == null) { self.reporter.fail("missing"); }
        return box.value;
    }
}
""",
    "inherited-and-overridden": """
class Base {
    public Base() {}
    @noreturn
    public void fail(string message) { throw message; }
    public int read(Box? box) {
        if (box == null) { self.fail("missing"); }
        return box.value;
    }
}
class Sub extends Base {
    public Sub() {}
    @noreturn
    public void fail(string message) { throw message; }
    public int again(Box? box) {
        if (box == null) { self.fail("missing"); }
        return box.value;
    }
}
""",
    "function-and-static": """
@noreturn void die(string message) { throw message; }
class Stop {
    @noreturn class void now(string message) { die(message); }
}
int read(Box? box, Box? other) {
    if (box == null) { die("box"); }
    if (other == null) { Stop.now("other"); }
    return box.value + other.value;
}
""",
    "abstract-base": """
abstract class Base {
    @noreturn public abstract void fail(string message);
}
class Concrete extends Base {
    public Concrete() {}
    @noreturn public void fail(string message) { throw message; }
    public int read(Box? box) {
        if (box == null) { self.fail("missing"); }
        return box.value;
    }
}
""",
}

REFUSED = {
    "missing-annotation": (
        """
class C {
    public C() {}
    public void fail(string message) { throw message; }
    public int read(Box? box) {
        if (box == null) { self.fail("missing"); }
        return box.value;
    }
}
""",
        f"{ACCESS}; add `@noreturn` to `C.fail`",
    ),
    "missing-annotation-through-a-field": (
        """
class Reporter {
    public Reporter() {}
    public void fail(string message) { throw message; }
}
class User {
    private Reporter reporter = Reporter();
    public User() {}
    public int read(Box? box) {
        if (box == null) { self.reporter.fail("missing"); }
        return box.value;
    }
}
""",
        f"{ACCESS}; add `@noreturn` to `Reporter.fail`",
    ),
    "missing-annotation-on-an-inherited-method": (
        """
class Base {
    public Base() {}
    public void fail(string message) { throw message; }
}
class Sub extends Base {
    public Sub() {}
    public int read(Box? box) {
        if (box == null) { self.fail("missing"); }
        return box.value;
    }
}
""",
        f"{ACCESS}; add `@noreturn` to `Base.fail`",
    ),
    "override-without-annotation": (
        """
class C {
    public C() {}
    @noreturn
    public void fail(string message) { throw message; }
    public int read(Box? box) {
        if (box == null) { self.fail("missing"); }
        return box.value;
    }
}
class D extends C {
    public D() {}
    public void fail(string message) { }
}
""",
        "Override 'D.fail' of @noreturn method 'C.fail' must be declared @noreturn",
    ),
    "body-can-return": (
        """
class C {
    public C() {}
    @noreturn
    public void fail(string message) {
        if (message == "") { return; }
        throw message;
    }
}
""",
        "@noreturn callable 'C.fail' can return",
    ),
    "body-relies-on-an-unannotated-method": (
        """
class C {
    public C() {}
    @noreturn
    public void fail(string message) { self.raise(message); }
    public void raise(string message) { throw message; }
}
""",
        "@noreturn callable 'C.fail' can return; add `@noreturn` to `C.raise`",
    ),
    "function-can-return": (
        "@noreturn void die(string message) { }\n",
        "@noreturn callable 'die' can return",
    ),
    "constructor": (
        'class C {\n    @noreturn public C() { throw "no"; }\n}\n',
        "@noreturn cannot be applied to constructors",
    ),
}


def _program(body: str) -> str:
    return BOX + body + "int main() { return 0; }\n"


@pytest.mark.parametrize("name", sorted(ACCEPTED))
def test_both_compilers_accept(semantic_btrcc: Path, tmp_path: Path, name: str) -> None:
    source = _program(ACCEPTED[name])
    reference, _ = compile_reference_source(tmp_path, source)
    selfhost, _ = compile_source(semantic_btrcc, tmp_path, source)
    assert reference.returncode == 0, reference.stderr
    assert selfhost.returncode == 0, selfhost.stderr


@pytest.mark.parametrize("name", sorted(REFUSED))
def test_both_compilers_refuse_with_the_same_text(semantic_btrcc: Path, tmp_path: Path, name: str) -> None:
    body, diagnostic = REFUSED[name]
    source = _program(body)
    reference, _ = compile_reference_source(tmp_path, source)
    selfhost, _ = compile_source(semantic_btrcc, tmp_path, source)
    assert reference.returncode != 0 and selfhost.returncode != 0
    assert diagnostic in reference.stderr, reference.stderr
    assert diagnostic in selfhost.stderr, selfhost.stderr


def test_a_returning_override_does_not_reach_callers_of_the_base(semantic_btrcc: Path, tmp_path: Path) -> None:
    """Base.read stays proved; only the override itself is refused."""
    body, diagnostic = REFUSED["override-without-annotation"]
    reference, _ = compile_reference_source(tmp_path, _program(body))
    assert diagnostic in reference.stderr
    assert "Non-optional access" not in reference.stderr, reference.stderr
