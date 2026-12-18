"""Package and stdlib archives back their `safe_btrc` claim with source digests.

Both repositories record the digest of every native source a package's link
plan compiles, and both readers refuse an archive whose recorded sources leave
out its package manifest or a native unit it links, in the same words. A
stdlib archive needs a SHA-256 source digest, not any string.
"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path

import pytest

from src.compiler.python.artifacts import stdlib as stdlib_archive
from src.compiler.python.artifacts.package_archive import (
    PackageArchiveError,
    PackageArchiveManifest,
    PackageArtifactRepository,
)
from tests.unit.btrc.test_package_archive_interchange import (
    STAMP,
    _drive,
    _publish_reference,
    _request,
    _Stamp,
    _target,
    archive_driver,
    pytestmark,
)

__all__ = ["archive_driver", "pytestmark"]

NATIVE = "/* btrc-native-justification: abi — the gain entry point the archive test links. */\nint gain(int x) { return x; }\n"


def _native_request(root: Path, out_dir: Path) -> dict:
    request = _request(root, out_dir)
    unit = Path(request["package_root"]).resolve() / "native" / "gain.c"
    unit.parent.mkdir(parents=True, exist_ok=True)
    unit.write_text(NATIVE, encoding="utf-8")
    request["link_plan"] = json.dumps(
        {"schema": 5, "units": [{"language": "c", "package": "pkg", "path": str(unit), "standard": "c11"}]},
        separators=(",", ":"),
        sort_keys=True,
    )
    request["metadata"]["native_units"] = [str(unit)]
    return request


def _publish(tmp_path: Path, archive_driver: Path, publisher: str, archive: Path) -> dict:
    request = _native_request(tmp_path, archive)
    if publisher == "reference":
        _publish_reference(request)
    else:
        published = _drive(archive_driver, tmp_path, request)
        assert (published.returncode, published.stdout, published.stderr) == (0, "ok\n", "")
    return request


def _refusals(tmp_path: Path, archive_driver: Path, archive: Path) -> tuple[str, str]:
    with pytest.raises(PackageArchiveError) as refused:
        PackageArtifactRepository(fingerprint=_Stamp()).load(str(archive), _target())
    loaded = _drive(
        archive_driver, tmp_path, {"mode": "load", "toolchain": STAMP, "archive": str(archive), "target": _target()}
    )
    assert (loaded.returncode, loaded.stderr) == (1, "")
    return str(refused.value), loaded.stdout.rstrip("\n")


def _rewrite(archive: Path, edit) -> None:
    """Edit the manifest and restamp its source digest so only `edit` is wrong."""

    manifest = archive / "pkg.manifest"
    payload = json.loads(manifest.read_text(encoding="utf-8"))
    edit(payload)
    entries = {
        path: hashlib.sha256(Path(path).read_bytes()).hexdigest() for path in payload["source_files"] if Path(path).exists()
    }
    payload["package_source"] = PackageArchiveManifest.source_hash(entries)
    manifest.write_text(json.dumps(payload, ensure_ascii=False, separators=(",", ":"), sort_keys=True), "utf-8")


def test_both_repositories_record_native_unit_digests_alike(tmp_path: Path, archive_driver: Path) -> None:
    reference = _publish(tmp_path, archive_driver, "reference", tmp_path / "reference")
    selfhost = {**reference, "out_dir": str(tmp_path / "selfhost")}
    published = _drive(archive_driver, tmp_path, selfhost)
    assert (published.returncode, published.stdout) == (0, "ok\n")

    expected = (tmp_path / "reference" / "pkg.manifest").read_bytes()
    assert (tmp_path / "selfhost" / "pkg.manifest").read_bytes() == expected
    manifest = json.loads(expected)
    unit = reference["metadata"]["native_units"][0]
    assert unit in manifest["source_files"]
    assert manifest["source_files"] == sorted(manifest["source_files"])
    assert str(Path(reference["package_root"]).resolve() / "btrc.toml") in manifest["source_files"]


@pytest.mark.parametrize("publisher", ["reference", "selfhost"])
def test_an_edited_native_unit_makes_both_readers_refuse(tmp_path: Path, archive_driver: Path, publisher: str) -> None:
    archive = tmp_path / "archive"
    request = _publish(tmp_path, archive_driver, publisher, archive)
    Path(request["metadata"]["native_units"][0]).write_text(NATIVE.replace("return x", "return -x"), "utf-8")
    reference, selfhost = _refusals(tmp_path, archive_driver, archive)
    assert reference == selfhost
    assert "is stale (package sources changed)" in reference


@pytest.mark.parametrize("publisher", ["reference", "selfhost"])
@pytest.mark.parametrize(
    ("damage", "words"),
    [
        ("unrecorded-native-unit", "does not record the digest of native unit"),
        ("unrecorded-package-manifest", "does not record the digest of its package manifest"),
        ("unsorted-sources", "does not record its source digests"),
        ("no-sources", "does not record its source digests"),
    ],
)
def test_readers_refuse_archives_without_provenance_alike(
    tmp_path: Path, archive_driver: Path, publisher: str, damage: str, words: str
) -> None:
    archive = tmp_path / "archive"
    request = _publish(tmp_path, archive_driver, publisher, archive)
    unit = request["metadata"]["native_units"][0]
    package_manifest = str(Path(request["package_root"]).resolve() / "btrc.toml")

    def edit(payload: dict) -> None:
        if damage == "unrecorded-native-unit":
            payload["source_files"].remove(unit)
        elif damage == "unrecorded-package-manifest":
            payload["source_files"].remove(package_manifest)
        elif damage == "unsorted-sources":
            payload["source_files"].reverse()
        else:
            payload["source_files"] = []

    _rewrite(archive, edit)
    reference, selfhost = _refusals(tmp_path, archive_driver, archive)
    assert reference == selfhost
    assert words in reference
    assert reference.endswith("regenerate it with --build-package")


def test_publication_refuses_a_native_source_it_cannot_digest(tmp_path: Path, archive_driver: Path) -> None:
    request = _native_request(tmp_path, tmp_path / "out")
    Path(request["metadata"]["native_units"][0]).unlink()
    with pytest.raises(ValueError) as refused:
        _publish_reference(request)
    assert "cannot record the digest of native source" in str(refused.value)
    published = _drive(archive_driver, tmp_path, request)
    assert (published.returncode, published.stdout) == (1, f"{refused.value}\n")
    assert not (tmp_path / "out").exists()


def test_a_stdlib_archive_needs_a_sha256_source_digest() -> None:
    manifest = stdlib_archive.StdlibArchiveManifest.__new__(stdlib_archive.StdlibArchiveManifest)
    record = {
        "artifacts": {name: "0" * 64 for name in (stdlib_archive.HEADER_NAME, stdlib_archive.IMPL_NAME)},
        "error_return": True,
        "safe_btrc": True,
        "schema": stdlib_archive.MANIFEST_SCHEMA,
        "stdlib_source": "1" * 64,
        "target": "macos-arm64",
        "target_spec": "2" * 64,
        "toolchain": STAMP,
        "macros": [],
        **{field: [] for field in stdlib_archive.StdlibArchiveManifest.LIST_FIELDS},
    }
    assert manifest.valid(record)
    for forged in ("", "unsafe", "1" * 63, "G" * 64):
        assert not manifest.valid({**record, "stdlib_source": forged}), forged
    assert not manifest.valid({**record, "safe_btrc": False})
