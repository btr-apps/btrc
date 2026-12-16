"""Ownership, import visibility and link edges in a recursively composed stdlib."""

import json
from pathlib import Path

import pytest

from src.compiler.python.frontend.packages import IncludeResolutionError, PackageUniverse, StdlibComposition
from src.compiler.python.frontend.sources import StdlibRepository
from src.compiler.python.frontend.stage import FrontendStage
from tests.unit.python.test_auxiliary_executables import compile_plan


def _manifest(directory: Path, name: str, fields: str) -> None:
    directory.mkdir(parents=True, exist_ok=True)
    (directory / "btrc.toml").write_text(f'manifest-version = 1\n[package]\nname = "btrc_stdlib_{name}"\n{fields}\n')


def _library(tmp_path: Path) -> Path:
    root = tmp_path / "data/stdlib"
    _manifest(root, "runtime", 'exports = []\nchildren = ["Media"]')
    _manifest(root / "Media", "media", 'exports = []\nchildren = ["Studio"]')
    studio = root / "Media/Studio"
    _manifest(studio, "studio", 'exports = ["Scale"]\nchildren = ["Filter", "Other"]')
    (studio / "Scale.btrc").write_text("class Scale { class int gain() { return 3; } }\n")
    (studio / "Private.btrc").write_text("class PrivateScale {}\n")
    _manifest(
        studio / "Filter",
        "filter",
        'exports = ["Filter"]\n[dependencies]\nparent = { path = ".." }\n'
        '[[native.libraries]]\nname = "filter_linux"\nos = ["linux"]\n'
        '[[native.libraries]]\nname = "filter_other"\nos = ["windows"]',
    )
    (studio / "Filter/Filter.btrc").write_text(
        "import Library.Media.Studio.Scale;\nclass Filter { class int value() { return Scale.gain(); } }\n"
    )
    _manifest(studio / "Other", "other", 'exports = ["Other"]\n[[native.libraries]]\nname = "cold"')
    (studio / "Other/Other.btrc").write_text("class Other {}\n")
    (tmp_path / "Main.btrc").write_text("import Library.Media.Studio.Filter;\nint main() { return Filter.value(); }\n")
    return root


@pytest.mark.parametrize("frontend", ["reference", "selfhost"])
def test_deep_facade_selects_only_the_reached_target_provider(tmp_path, frontend, request):
    _library(tmp_path)
    plan = compile_plan(tmp_path / "Main.btrc", frontend, "linux-x86_64", request)
    assert plan["libraries"] == [{"name": "filter_linux", "package": "btrc_stdlib_filter"}]
    assert {package["name"]: package["dependencies"] for package in plan["packages"]} == {
        "btrc_stdlib_filter": {"parent": "btrc_stdlib_studio"},
        "btrc_stdlib_studio": {},
    }


def test_root_lock_tracks_ownership_without_granting_imports(tmp_path):
    root = _library(tmp_path)
    graph = PackageUniverse()
    resolved = graph.resolve_manifest(str(root / "btrc.toml"))
    assert not resolved.entries
    lock = root / "btrc.lock"
    initial = lock.read_bytes()
    packages = {row["source"]["path"]: row["dependencies"] for row in json.loads(initial)["packages"]}
    assert packages == {
        ".": {},
        "Media": {},
        str(Path("Media/Studio")): {},
        str(Path("Media/Studio/Filter")): {"parent": "btrc_stdlib_studio"},
        str(Path("Media/Studio/Other")): {},
    }
    leaf = graph.resolve_for(str(root / "Media/Studio/Filter/Filter.btrc"))
    assert set(leaf.nodes) == {"btrc_stdlib_filter", "btrc_stdlib_studio"}
    assert list(root.rglob("btrc.lock")) == [lock]
    graph.resolve_manifest(str(root / "btrc.toml"))
    assert lock.read_bytes() == initial


def test_flat_and_composed_manifests_discover_the_same_modules(tmp_path):
    root = _library(tmp_path)
    repository = StdlibRepository(directory=str(root))
    files = repository.discover_files()
    assert files == ["Media/Studio/Filter/Filter.btrc", "Media/Studio/Other/Other.btrc", "Media/Studio/Scale.btrc"]
    _manifest(
        root,
        "runtime",
        'exports = []\n[dependencies]\nFilter = { path = "Media/Studio/Filter" }\n'
        'Other = { path = "Media/Studio/Other" }',
    )
    _manifest(root / "Media/Studio", "studio", 'exports = ["Scale"]')
    assert repository.discover_files() == files


@pytest.mark.parametrize(
    ("fields", "message"),
    [
        ('children = ["Filter", "Filter"]', "duplicates child"),
        ('children = ["../Studio"]', "ASCII identifier"),
        ('children = ["Filter/Sub"]', "ASCII identifier"),
        ('children = ["Missing"]', "missing btrc.toml"),
        ('children = ["Filter"]\n[dependencies]\nleaf = { path = "Filter" }', "dependency cycle"),
        ('children = ["Other"]\n[dependencies]\nleaf = { path = "Filter" }', "unowned package"),
        ('children = ["Filter"]\nexports = ["Filter.Filter"]', "cannot export child module"),
    ],
)
def test_invalid_ownership_or_dependency_graph(tmp_path, fields, message):
    root = _library(tmp_path)
    _manifest(root / "Media/Studio", "studio", fields)
    with pytest.raises(ValueError, match=message):
        StdlibComposition.load(str(root))


def test_distinct_directories_cannot_claim_one_identity(tmp_path):
    root = _library(tmp_path)
    _manifest(root / "Media/Studio/Other", "filter", "exports = []")
    with pytest.raises(ValueError, match="duplicate stdlib package identity"):
        StdlibComposition.load(str(root))


def test_direct_library_lookup_obeys_ownership_and_exports(tmp_path):
    root = _library(tmp_path)
    _manifest(root / "Media/Studio", "studio", 'exports = ["Scale"]\nchildren = ["Filter"]')
    stage = FrontendStage(stdlib=StdlibRepository(directory=str(root)))
    for module, message in [("Private", "private to package"), ("Other", "unowned package")]:
        with pytest.raises(IncludeResolutionError, match=message):
            stage.resolve(
                f"import Library.Media.Studio.{module};\nint main() {{ return 0; }}\n",
                str(tmp_path / "Main.btrc"),
                strict_imports=True,
                include_stdlib=False,
                resolve_natives=False,
                use_cache=False,
            )
