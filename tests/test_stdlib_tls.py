"""Library.Crypto and Library.Net for targets other than this computer, and the certificates that other tests with OpenSSL share.

From the repository root:
    nix develop -c env PYTHONPATH=engine/python python3 -B -m unittest tests/test_stdlib_tls.py
"""

from __future__ import annotations

import glob
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "engine" / "python"))

import real_headers  # noqa: E402
from btrc.build import build  # noqa: E402
from manifests import manifest  # noqa: E402

# A `clang` triple for each platform whose C this Mac compiles but does not run. Android names API 28, the first with `aligned_alloc`,
# `getrandom` and `posix_spawn`.
CROSS_TRIPLES = {"windows": "x86_64-pc-windows-gnu", "glibc": "x86_64-linux-gnu", "musl": "x86_64-linux-musl", "android": "aarch64-linux-android29"}


def native_sysroot(platform: str, out: Path) -> Path | None:
    """Makes `out` an SDKROOT of the platform's real C headers from the Nix store: MinGW-w64, x86-64 glibc or musl, or Android NDK r29.

    Returns None when the store does not have them.
    """
    store = Path("/nix/store")
    zig = sorted(store.glob("*-zig-*/lib/zig/libc/include"))[-1:]
    if platform == "windows":
        roots = [inc / "any-windows-any" for inc in zig]
    elif platform == "musl":
        roots = [inc / part for inc in zig for part in ("x86_64-linux-musl", "generic-musl", "x86-linux-any", "any-linux-any")]
    elif platform == "glibc":
        roots = [inc for inc in sorted(store.glob("*-glibc-2.*-dev/include"))
                 if "__x86_64__" in (inc / "bits" / "wordsize.h").read_text()][-1:]
    else:
        ndk = sorted(store.glob("*-ndk-29.*/libexec/android-sdk/ndk/*/toolchains/llvm/prebuilt/*/sysroot/usr/include"))[-1:]
        roots = [inc / part for inc in ndk for part in ("aarch64-linux-android", ".")]
    if not roots:
        return None
    for root in roots:
        for folder, _, names in os.walk(root, followlinks=True):
            made = out / "usr" / "include" / Path(folder).relative_to(root)
            made.mkdir(parents=True, exist_ok=True)
            for name in names:
                if not (made / name).exists():
                    (made / name).symlink_to(Path(folder) / name)
    return out


def _find_openssl3() -> str | None:
    candidates = sorted(glob.glob("/nix/store/*-openssl-3.*-bin/bin/openssl"), reverse=True)
    path_bin = shutil.which("openssl")
    if path_bin:
        candidates.append(path_bin)
    for cand in candidates:
        try:
            out = subprocess.run([cand, "version"], capture_output=True, text=True, timeout=5, check=True).stdout
            if "OpenSSL 3." in out:
                return cand
        except (OSError, subprocess.SubprocessError):
            continue
    return None


def _run_ossl(ossl: str, d: Path, *args: str) -> None:
    proc = subprocess.run([ossl, *args], cwd=d, capture_output=True, text=True, timeout=30)
    if proc.returncode != 0:
        raise RuntimeError(f"openssl {' '.join(args)} failed:\n{proc.stderr}")


def _generate_tls_pki(ossl: str, d: Path) -> dict[str, Path]:
    d.mkdir(parents=True, exist_ok=True)

    def wext(name: str, body: str) -> Path:
        p = d / f"{name}.ext"
        p.write_text(body)
        return p

    def sign(csr: Path, ca: Path, ca_k: Path, ext: Path, out: Path, dig: str | None = "-sha256") -> None:
        cmd = ["x509", "-req", "-in", str(csr), "-CA", str(ca), "-CAkey", str(ca_k), "-CAcreateserial"]
        if dig:
            cmd.append(dig)
        cmd.extend(["-days", "365", "-extfile", str(ext), "-out", str(out)])
        _run_ossl(ossl, d, *cmd)

    leaf_ext = wext("leaf", "basicConstraints=critical,CA:FALSE\nkeyUsage=critical,digitalSignature\nextendedKeyUsage=serverAuth\nsubjectAltName=DNS:localhost,DNS:*.btrc.test,IP:127.0.0.1,IP:::1\n")
    int_ext = wext("int", "basicConstraints=critical,CA:TRUE,pathlen:0\nkeyUsage=critical,keyCertSign,cRLSign\n")
    cli_ext = wext("cli", "basicConstraints=critical,CA:FALSE\nkeyUsage=critical,digitalSignature\nextendedKeyUsage=clientAuth\n"
                   "subjectAltName=email:ada@example.org,URI:spiffe://example.org/ada\n")

    # 1. ECDSA P-256 3-tier chain + mTLS client cert
    root_ec_k, root_ec = d / "root_ec.key", d / "root_ec.pem"
    _run_ossl(ossl, d, "ecparam", "-name", "prime256v1", "-genkey", "-noout", "-out", str(root_ec_k))
    _run_ossl(ossl, d, "req", "-x509", "-new", "-key", str(root_ec_k), "-sha256", "-days", "365", "-subj", "/CN=Root EC",
              "-addext", "basicConstraints=critical,CA:TRUE,pathlen:1", "-addext", "keyUsage=critical,keyCertSign", "-out", str(root_ec))
    int_ec_k, int_ec_csr, int_ec = d / "int_ec.key", d / "int_ec.csr", d / "int_ec.pem"
    _run_ossl(ossl, d, "ecparam", "-name", "prime256v1", "-genkey", "-noout", "-out", str(int_ec_k))
    _run_ossl(ossl, d, "req", "-new", "-key", str(int_ec_k), "-subj", "/CN=Int EC", "-out", str(int_ec_csr))
    sign(int_ec_csr, root_ec, root_ec_k, int_ext, int_ec)
    leaf_ec_k, leaf_ec_csr, leaf_ec, leaf_ec_chain = d / "leaf_ec.key", d / "leaf_ec.csr", d / "leaf_ec.pem", d / "leaf_ec_chain.pem"
    _run_ossl(ossl, d, "ecparam", "-name", "prime256v1", "-genkey", "-noout", "-out", str(leaf_ec_k))
    _run_ossl(ossl, d, "req", "-new", "-key", str(leaf_ec_k), "-subj", "/CN=localhost", "-out", str(leaf_ec_csr))
    sign(leaf_ec_csr, int_ec, int_ec_k, leaf_ext, leaf_ec)
    leaf_ec_chain.write_text(leaf_ec.read_text() + int_ec.read_text())

    cli_ec_k, cli_ec_csr, cli_ec = d / "cli_ec.key", d / "cli_ec.csr", d / "cli_ec.pem"
    _run_ossl(ossl, d, "ecparam", "-name", "prime256v1", "-genkey", "-noout", "-out", str(cli_ec_k))
    _run_ossl(ossl, d, "req", "-new", "-key", str(cli_ec_k), "-subj", "/CN=btrc-client", "-out", str(cli_ec_csr))
    sign(cli_ec_csr, root_ec, root_ec_k, cli_ext, cli_ec)

    # 2. ECDSA P-384 Root -> P-384 Leaf (real internet P-384 chain!)
    root_p384_k, root_p384 = d / "root_p384.key", d / "root_p384.pem"
    _run_ossl(ossl, d, "ecparam", "-name", "secp384r1", "-genkey", "-noout", "-out", str(root_p384_k))
    _run_ossl(ossl, d, "req", "-x509", "-new", "-key", str(root_p384_k), "-sha384", "-days", "365", "-subj", "/CN=Root P384",
              "-addext", "basicConstraints=critical,CA:TRUE", "-addext", "keyUsage=critical,keyCertSign", "-out", str(root_p384))
    leaf_p384_k, leaf_p384_csr, leaf_p384 = d / "leaf_p384.key", d / "leaf_p384.csr", d / "leaf_p384.pem"
    _run_ossl(ossl, d, "ecparam", "-name", "secp384r1", "-genkey", "-noout", "-out", str(leaf_p384_k))
    _run_ossl(ossl, d, "req", "-new", "-key", str(leaf_p384_k), "-subj", "/CN=localhost", "-out", str(leaf_p384_csr))
    sign(leaf_p384_csr, root_p384, root_p384_k, leaf_ext, leaf_p384, dig="-sha384")

    # 3. Ed25519 Root -> Ed25519 Leaf
    root_ed_k, root_ed = d / "root_ed.key", d / "root_ed.pem"
    _run_ossl(ossl, d, "genpkey", "-algorithm", "ED25519", "-out", str(root_ed_k))
    _run_ossl(ossl, d, "req", "-x509", "-new", "-key", str(root_ed_k), "-days", "365", "-subj", "/CN=Root Ed25519",
              "-addext", "basicConstraints=critical,CA:TRUE", "-addext", "keyUsage=critical,keyCertSign", "-out", str(root_ed))
    leaf_ed_k, leaf_ed_csr, leaf_ed = d / "leaf_ed.key", d / "leaf_ed.csr", d / "leaf_ed.pem"
    _run_ossl(ossl, d, "genpkey", "-algorithm", "ED25519", "-out", str(leaf_ed_k))
    _run_ossl(ossl, d, "req", "-new", "-key", str(leaf_ed_k), "-subj", "/CN=localhost", "-out", str(leaf_ed_csr))
    sign(leaf_ed_csr, root_ed, root_ed_k, leaf_ext, leaf_ed, dig=None)

    # 4. RSA-2048 Root -> RSA-2048 Leaf (SHA-384)
    root_rsa_k, root_rsa = d / "root_rsa.key", d / "root_rsa.pem"
    _run_ossl(ossl, d, "genpkey", "-algorithm", "RSA", "-pkeyopt", "rsa_keygen_bits:2048", "-out", str(root_rsa_k))
    _run_ossl(ossl, d, "req", "-x509", "-new", "-key", str(root_rsa_k), "-sha384", "-days", "365", "-subj", "/CN=Root RSA",
              "-addext", "basicConstraints=critical,CA:TRUE", "-addext", "keyUsage=critical,keyCertSign", "-out", str(root_rsa))
    leaf_rsa_k, leaf_rsa_csr, leaf_rsa = d / "leaf_rsa.key", d / "leaf_rsa.csr", d / "leaf_rsa.pem"
    _run_ossl(ossl, d, "genpkey", "-algorithm", "RSA", "-pkeyopt", "rsa_keygen_bits:2048", "-out", str(leaf_rsa_k))
    _run_ossl(ossl, d, "req", "-new", "-key", str(leaf_rsa_k), "-subj", "/CN=localhost", "-out", str(leaf_rsa_csr))
    sign(leaf_rsa_csr, root_rsa, root_rsa_k, leaf_ext, leaf_rsa, dig="-sha384")

    return {
        "root_ec": root_ec, "int_ec": int_ec, "leaf_ec": leaf_ec, "leaf_ec_key": leaf_ec_k, "leaf_ec_chain": leaf_ec_chain,
        "cli_ec": cli_ec, "cli_ec_key": cli_ec_k,
        "root_p384": root_p384, "leaf_p384": leaf_p384, "leaf_p384_key": leaf_p384_k,
        "root_ed": root_ed, "leaf_ed": leaf_ed, "leaf_ed_key": leaf_ed_k,
        "root_rsa": root_rsa, "leaf_rsa": leaf_rsa, "leaf_rsa_key": leaf_rsa_k,
    }


class TestStdlibTls13(unittest.TestCase):
    def test_crypto_and_net_are_right_for_other_targets(self):
        with tempfile.TemporaryDirectory() as raw:
            td = Path(raw)
            crypto_copy, net_copy = td / "CryptoCopy", td / "NetCopy"
            shutil.copytree(ROOT / "stdlib" / "Crypto", crypto_copy, ignore=shutil.ignore_patterns("build"))
            shutil.copytree(ROOT / "stdlib" / "Net", net_copy, ignore=shutil.ignore_patterns("build"))
            apple = ("macos", "ios", "ipados") if sys.platform == "darwin" and os.environ.get("SDKROOT") else ()
            for tgt in (*apple, "web"):
                for label, pkg_dir in (("Crypto", crypto_copy), ("Net", net_copy)):
                    with real_headers.for_target(tgt, self):
                        res = build(pkg_dir, td / "store", target=tgt, jobs=4, check_only=True)
                    self.assertEqual(res.diagnostics, [], f"{label} target={tgt}: {res.diagnostics}")
            win_sdk = native_sysroot("windows", td / "win_sdk")
            if win_sdk is None:
                self.skipTest("no MinGW-w64 headers in the Nix store")
            with mock.patch.dict(os.environ, {"SDKROOT": str(win_sdk)}):
                for label, pkg_dir in (("Crypto", crypto_copy), ("Net", net_copy)):
                    res = build(pkg_dir, td / "store", target="windows", jobs=4, check_only=True)
                    self.assertEqual(res.diagnostics, [], f"{label} target=windows: {res.diagnostics}")
            for pkg_name in ("Crypto", "Net"):
                self.assertFalse((ROOT / "stdlib" / pkg_name / "build").exists(), f"stdlib/{pkg_name}/build left behind")


if __name__ == "__main__":
    unittest.main()
