"""What the tests with connections share: a program that uses the library, a certificate, and a peer on this computer."""

from __future__ import annotations

import contextlib
import socket
import tempfile
import threading
import types
import unittest
from collections.abc import Callable, Iterator, Mapping
from pathlib import Path

from btrc.build import build
from test_stdlib_tls import _find_openssl3, _run_ossl
from manifests import manifest

# A run that takes longer than this many seconds has no deadline at all.
KILL_AFTER = 20


@contextlib.contextmanager
def peer(serve: Callable[[socket.socket, threading.Event], None]) -> Iterator[int]:
    """Listens on a loopback port, serves one connection on its own thread, and yields the port."""
    done = threading.Event()
    with socket.create_server(("127.0.0.1", 0)) as listener:
        def run() -> None:
            with contextlib.suppress(OSError), listener.accept()[0] as conn:
                serve(conn, done)
        thread = threading.Thread(target=run, daemon=True)
        thread.start()
        try:
            yield listener.getsockname()[1]
        finally:
            done.set()
            thread.join(1)


def certificate(test: unittest.TestCase, folder: Path) -> tuple[Path, Path]:
    """A certificate for localhost that signs itself, and its key: `cert.pem` and `key.pem` in `folder`."""
    openssl = _find_openssl3()
    if openssl is None:
        test.skipTest("needs OpenSSL 3 to make a certificate")
    cert, key = folder / "cert.pem", folder / "key.pem"
    _run_ossl(openssl, folder, "req", "-x509", "-newkey", "ec", "-pkeyopt", "ec_paramgen_curve:prime256v1", "-nodes", "-days", "2",
              "-subj", "/CN=localhost", "-addext", "subjectAltName=DNS:localhost", "-keyout", str(key), "-out", str(cert))
    return cert, key


class LimitsTestCase(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls._tmp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(cls._tmp.cleanup)
        cls.tmp = Path(cls._tmp.name)

    @classmethod
    def build(cls, name: str, main: str, copies: Mapping[str, Path] = types.MappingProxyType({}), profile: str = "", uses: str = "Core Crypto System Net", **target: str) -> Path:
        """Builds a program from `main`, which `uses` these libraries; `copies` are changed packages to use in place of the ones with these names.
        `target` can have the names `target` and `processor`."""
        result = build(cls.package(name, main, copies, uses), cls.tmp / "store", jobs=4, profile=profile, **target)
        if result.diagnostics:
            raise AssertionError(result.diagnostics)
        return result.executable

    @classmethod
    def package(cls, name: str, main: str, copies: Mapping[str, Path] = types.MappingProxyType({}), uses: str = "Core Crypto System Net") -> Path:
        """The folder of a new package with the program `main`, which `uses` these libraries."""
        package = cls.tmp / name
        package.mkdir()
        used = [f"Library.{other}" for other in uses.split() if f"Library.{other}" not in copies]
        (package / "btrc.toml").write_text(manifest(name, *used, folders=copies))
        (package / "Main.btrc").write_text(main)
        return package

    def certificate(self) -> tuple[Path, Path]:
        return certificate(self, self.tmp)
