"""Effects of a dispatched call: both compilers accept and refuse the same programs with the same text.

A call through an interface, or through a class whose method a subclass may
override, takes its effects from the declaration it resolves (decision R4,
docs/design/modular-compilation.md): `@blocking(cat)`, `@nothrow`, `@noalloc`,
`@alloc(arena)` and custom effect tags written on that declaration. No
implementation or override is consulted; each is checked against its base
declaration where it is written, and the diagnostic names the annotation to
add.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from tests.harness.toolchains import host_c_compiler
from tests.unit.btrc.selfhost_snippet_harness import compile_reference_source, compile_source

pytestmark = pytest.mark.skipif(host_c_compiler() is None, reason="needs a C compiler")

# Blocking operations. The override checks run with or without a @ui root.
PRELUDE = """
@blocking(io) void readDisk() { }
@blocking(threadWait) void waitForPeer() { }
"""

ACCEPTED = {
    "effect-list-can-forbid-multiple-blocking-categories": """
@effect(forbids=[@blocking(io), @blocking(threadWait)]) annotation @responsive;
@responsive void update() { }
""",
    "override-blocks-like-its-base-body": """
class Base {
    public Base() {}
    public void save() { readDisk(); }
}
class Derived extends Base {
    public Derived() {}
    public override void save() { readDisk(); }
}
class Declared extends Base {
    public Declared() {}
    @blocking(io) public override void save() { }
}
""",
    "sub-interface-repeats-the-parent-declaration": """
interface IJob { @nothrow @blocking(io) void run(); }
interface IBatch extends IJob { @nothrow @blocking(io) void run(); }
class Batch implements IBatch { @nothrow public void run() { readDisk(); } }
""",
    "annotated-interface-blocking": """
interface IStore { @blocking(io) void load(); }
class FileStore implements IStore {
    public void load() { readDisk(); }
}
void loadAll(IStore store) { store.load(); }
""",
    "declared-implementation-blocking": """
interface IStore { @blocking(io) void load(); }
class FileStore implements IStore {
    @blocking(io) public void load() { readDisk(); }
}
""",
    "ui-root-calls-an-unannotated-interface": """
interface IView { void paint(); }
class Plain implements IView { public void paint() { } }
@ui void repaint(IView view) { view.paint(); }
""",
    "nothrow-interface": """
interface IJob { @nothrow void run(); }
class Job implements IJob { @nothrow public void run() { } }
@nothrow void root(IJob job) { job.run(); }
""",
    "noalloc-interface": """
interface IJob { @alloc(none) int size(); }
class Job implements IJob { @noalloc public int size() { return 1; } }
@noalloc int root(IJob job) { return job.size(); }
""",
    "noalloc-keeps-an-arena-promise": """
interface IJob { @alloc(arena) int size(); }
class Job implements IJob { @noalloc public int size() { return 1; } }
@alloc(arena) int root(IJob job) { return job.size(); }
""",
    "custom-tag-on-both": """
annotation @audio;
@effect(forbids=[@audio]) annotation @calm;
interface IJob { @audio void play(); }
class Job implements IJob { @audio public void play() { } }
""",
}

REFUSED = {
    "one-blocking-category-per-interface-method": (
        "interface IJob { @blocking(io) @nothrow @blocking(threadWait) void run(); }\n",
        "Duplicate @blocking annotation",
    ),
    "duplicate-blocking-across-access-specifier": (
        "class Job { @blocking(io) public @blocking(blocking_io) void run() { } }\n",
        "Duplicate @blocking annotation",
    ),
    "repeated-blocking-on-function": (
        "@blocking(io) @blocking(io) void run() { }\n",
        "Duplicate @blocking annotation",
    ),
    "interface-blocking-reaches-a-ui-root": (
        """
interface IStore { @blocking(io) void load(); }
@ui void onClick(IStore store) { store.load(); }
""",
        "@ui callable 'onClick' reaches forbidden blocking_io operation 'IStore.load()' via onClick",
    ),
    "implementation-blocks-under-an-unannotated-interface": (
        """
interface IStore { void load(); }
class FileStore implements IStore {
    public void load() { readDisk(); }
}
""",
        "declare `@blocking(io)` on `IStore.load`, which `FileStore.load` requires",
    ),
    "trace-the-inferred-wait-through-a-helper": (
        """
void drain() { waitForPeer(); }
interface IStore { void load(); }
class Store implements IStore { public void load() { drain(); } }
""",
        "declare `@blocking(threadWait)` on `IStore.load`, which `Store.load` requires "
        "(reaches 'waitForPeer()' via Store.load -> drain -> waitForPeer)",
    ),
    "implementation-declares-a-category-the-interface-does-not": (
        """
interface IStore { @blocking(io) void load(); }
class SlowStore implements IStore {
    @blocking(threadWait) public void load() { }
}
""",
        "declare `@blocking(threadWait)` on `IStore.load`, which `SlowStore.load` requires",
    ),
    "override-blocks-under-an-unannotated-base": (
        """
class Base {
    public Base() {}
    public void save() { }
}
class Derived extends Base {
    public Derived() {}
    public override void save() { readDisk(); }
}
""",
        "declare `@blocking(io)` on `Base.save`, which `Derived.save` requires",
    ),
    "override-blocks-in-another-category-than-its-base-body": (
        """
class Base {
    public Base() {}
    public void save() { readDisk(); }
}
class Derived extends Base {
    public Derived() {}
    public override void save() { waitForPeer(); }
}
""",
        "declare `@blocking(threadWait)` on `Base.save`, which `Derived.save` requires",
    ),
    "override-blocks-under-an-abstract-method": (
        """
abstract class Base {
    public abstract void save();
}
class Derived extends Base {
    public Derived() {}
    public override void save() { readDisk(); }
}
""",
        "declare `@blocking(io)` on `Base.save`, which `Derived.save` requires",
    ),
    "implementation-blocks-under-an-inherited-declaration": (
        """
interface IJob { void run(); }
interface IBatch extends IJob { @blocking(io) void run(); }
class Batch implements IBatch { public void run() { readDisk(); } }
""",
        "declare `@blocking(io)` on `IJob.run`, which `Batch.run` requires",
    ),
    "blocking-hint-names-the-first-listed-interface": (
        """
interface IFirst { void run(); }
interface ISecond { void run(); }
class Job implements IFirst, ISecond { public void run() { readDisk(); } }
""",
        "declare `@blocking(io)` on `IFirst.run`, which `Job.run` requires",
    ),
    "sub-interface-drops-a-nothrow-declaration": (
        """
interface IJob { @nothrow void run(); }
interface IBatch extends IJob { void run(); }
""",
        "Override 'IBatch.run' of @nothrow method 'IJob.run' must be declared @nothrow",
    ),
    "implementation-of-a-redeclared-nothrow-method": (
        """
interface IJob { @nothrow void run(); }
interface IBatch extends IJob { @nothrow void run(); }
class Batch implements IBatch { public void run() { } }
""",
        "Override 'Batch.run' of @nothrow method 'IJob.run' must be declared @nothrow",
    ),
    "override-of-a-nothrow-method": (
        """
class C {
    public C() {}
    @nothrow public void run() { }
}
class D extends C {
    public D() {}
    public override void run() { }
}
""",
        "Override 'D.run' of @nothrow method 'C.run' must be declared @nothrow",
    ),
    "implementation-of-a-nothrow-interface-method": (
        """
interface IJob { @nothrow void run(); }
class Job implements IJob { public void run() { } }
""",
        "Override 'Job.run' of @nothrow method 'IJob.run' must be declared @nothrow",
    ),
    "implementation-of-an-arena-interface-method": (
        """
interface IJob { @alloc(arena) void run(); }
class Job implements IJob { public void run() { } }
""",
        "Override 'Job.run' of @alloc(arena) method 'IJob.run' must be declared @alloc(arena)",
    ),
    "nothrow-root-calls-an-unannotated-interface": (
        """
interface IJob { void run(); }
@nothrow void root(IJob job) { job.run(); }
""",
        "@nothrow callable 'root' reaches forbidden throw operation 'IJob.run()' via root; "
        "declare `@nothrow` on `IJob.run`",
    ),
    "noalloc-root-calls-an-inherited-interface-method": (
        """
interface IBase { int size(); }
interface IJob extends IBase { void run(); }
@noalloc int root(IJob job) { return job.size(); }
""",
        "@noalloc callable 'root' reaches forbidden allocation 'IBase.size()' via root; "
        "declare `@noalloc` on `IBase.size`",
    ),
    "nothrow-root-calls-an-abstract-method": (
        """
abstract class Task {
    public abstract void run();
}
@nothrow void root(Task task) { task.run(); }
""",
        "@nothrow callable 'root' reaches forbidden throw operation 'Task.run()' via root; "
        "declare `@nothrow` on `Task.run`",
    ),
    "custom-tag-on-an-implementation-only": (
        """
annotation @audio;
@effect(forbids=[@audio]) annotation @calm;
interface IJob { void play(); }
class Job implements IJob { @audio public void play() { } }
""",
        "declare `@audio` on `IJob.play`, which `Job.play` requires",
    ),
    "custom-tag-on-the-interface-reaches-a-root": (
        """
annotation @audio;
@effect(forbids=[@audio]) annotation @calm;
interface IJob { @audio void play(); }
@calm void root(IJob job) { job.play(); }
""",
        "@calm callable 'root' reaches forbidden @audio callable 'IJob.play' via root -> IJob.play",
    ),
    "noreturn-on-an-interface-method": (
        "interface IJob { @nothrow @noreturn void run(); }\n",
        "'@noreturn' is not allowed on interface method signatures",
    ),
    "ui-and-blocking-on-an-interface-method": (
        "interface IJob { @ui @blocking(io) void run(); }\n",
        "@ui cannot be combined with @blocking",
    ),
}


def _program(body: str) -> str:
    return PRELUDE + body + "int main() { return 0; }\n"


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


def test_an_override_is_checked_without_a_ui_root(semantic_btrcc: Path, tmp_path: Path) -> None:
    """The check is modular: another module's @ui root may call the base, so none is needed here."""
    body, diagnostic = REFUSED["implementation-blocks-under-an-unannotated-interface"]
    source = _program(body)
    assert "@ui" not in source
    for result in (
        compile_reference_source(tmp_path, source)[0],
        compile_source(semantic_btrcc, tmp_path, source)[0],
    ):
        assert result.returncode != 0 and diagnostic in result.stderr, result.stderr


def test_a_blocking_implementation_is_refused_where_it_is_written(semantic_btrcc: Path, tmp_path: Path) -> None:
    """The @ui caller of an unannotated interface method stays proved; the implementation is refused."""
    source = _program(
        """
interface IView { void paint(); }
class Slow implements IView { public void paint() { readDisk(); } }
@ui void repaint(IView view) { view.paint(); }
"""
    )
    for result in (
        compile_reference_source(tmp_path, source)[0],
        compile_source(semantic_btrcc, tmp_path, source)[0],
    ):
        assert "declare `@blocking(io)` on `IView.paint`, which `Slow.paint` requires" in result.stderr
        assert "@ui callable 'repaint'" not in result.stderr, result.stderr
