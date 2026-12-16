"""Every stdlib manifest validates in full, on every commit.

A compile finishes the native blocks of a stdlib package only when the program
reaches it, so an invalid block in an unreached package is diagnosed by no
compile. This test is where that validation now happens: it reads every
``btrc.toml`` under the stdlib and drives the same validator a reached package
gets, so the lazy contract never hides a broken manifest.
"""

from __future__ import annotations

import os
from pathlib import Path

from src.compiler.python.frontend.packages import (
    NativeLinkPlan,
    PackageManifestValidator,
    StdlibComposition,
)

REPO = Path(__file__).resolve().parents[3]
STDLIB = REPO / "src" / "stdlib"


def test_every_stdlib_manifest_finishes_its_native_blocks_and_bindings() -> None:
    validator = PackageManifestValidator()
    for owner in StdlibComposition.load(str(STDLIB)):
        validator.native(owner.manifest, owner.root, owner.name, owner.path)
        validator.bindings(owner.manifest, owner.root, owner.name, owner.path)
        validator.exported_modules(owner.manifest, owner.path)


def test_every_package_is_owned_by_its_immediate_parent() -> None:
    """A dependency alone must never conceal a missing ownership edge."""

    roots = {path.parent for path in STDLIB.rglob("btrc.toml")}
    owners = StdlibComposition.load(str(STDLIB))
    assert {Path(owner.root) for owner in owners} == roots
    validator = PackageManifestValidator()
    for owner in owners:
        directory = Path(owner.root)
        children = validator.children(owner.manifest, owner.path)
        assert set(children) == {root.name for root in roots if root.parent == directory}, directory
        if directory == STDLIB:
            assert not owner.dependencies
        else:
            assert directory.parent in roots, directory


def test_unreached_stdlib_packages_are_not_finished_but_reached_ones_are(tmp_path: Path) -> None:
    """The lazy contract, stated: only packages owning a source pay for native validation."""

    plan = NativeLinkPlan(None, (), ())
    root = str(STDLIB)
    outside = tmp_path / "Program.btrc"
    outside.write_text("int main() { return 0; }\n")
    packages = plan._stdlib_packages(root, os.path.join(root, "btrc.toml"), [str(outside)])
    assert all(not package.native and not package.bindings for package in packages)
    gui_module = STDLIB / "UI" / "Native" / "Native.btrc"
    packages = plan._stdlib_packages(root, os.path.join(root, "btrc.toml"), [str(gui_module)])
    by_name = {package.name: package for package in packages}
    assert by_name["btrc_stdlib_ui_native"].bindings, "the reached GUI package finishes its bindings"
    assert all(not package.bindings for name, package in by_name.items() if name != "btrc_stdlib_ui_native")


def test_only_the_stdlib_root_carries_a_lock() -> None:
    """Group packages resolve through the root graph, so one lock covers them all.

    A lock beside a group manifest is a stray from resolving that group alone;
    it duplicates the root lock and silently drifts from it.
    """

    locks = sorted(
        path.relative_to(STDLIB).as_posix()
        for path in STDLIB.rglob("btrc.lock")
        if path != STDLIB / "UI/Native/WebView/btrc.lock"
    )
    assert locks == ["btrc.lock"], locks
