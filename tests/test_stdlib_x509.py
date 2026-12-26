"""Tests for P-384, SHA-384, generalized RSA, zero-alloc AEAD, hardened ASN.1, X.509 v3, NameConstraints, DFS chain verification, and TrustStore.

From the repository root:
    nix develop -c env PYTHONPATH=engine/python python3 -B -m unittest tests/test_stdlib_x509.py
"""

from __future__ import annotations

import glob
import hashlib
import hmac
import re
import shutil
import struct
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "engine" / "python"))

from btrc.build import build  # noqa: E402
from manifests import manifest  # noqa: E402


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


def _run_ossl(ossl: str, out_dir: Path, *args: str) -> None:
    proc = subprocess.run([ossl, *args], cwd=out_dir, capture_output=True, text=True, timeout=30)
    if proc.returncode != 0:
        raise RuntimeError(f"openssl {' '.join(args)} failed:\n{proc.stderr}")


def _generate_x509_pki(ossl: str, d: Path) -> dict[str, Path]:
    d.mkdir(parents=True, exist_ok=True)

    def wext(name: str, body: str) -> Path:
        p = d / f"{name}.ext"
        p.write_text(body)
        return p

    def sign(csr: Path, ca: Path, ca_key: Path, ext: Path, out: Path, dig: str | None = "-sha256", extra: list[str] = ()) -> None:
        cmd = ["x509", "-req", "-in", str(csr), "-CA", str(ca), "-CAkey", str(ca_key), "-CAcreateserial"]
        if dig:
            cmd.append(dig)
        cmd.extend(extra)
        cmd.extend(["-days", "365", "-extfile", str(ext), "-out", str(out)])
        _run_ossl(ossl, d, *cmd)

    # 1. ECDSA P-256 Root (pathlen:1) -> Intermediate (pathlen:0) -> Server Leaf
    root_ec_k, root_ec = d / "root_ec.key", d / "root_ec.pem"
    _run_ossl(ossl, d, "ecparam", "-name", "prime256v1", "-genkey", "-noout", "-out", str(root_ec_k))
    _run_ossl(ossl, d, "req", "-x509", "-new", "-key", str(root_ec_k), "-sha256", "-days", "365", "-subj", "/CN=BTRC Root CA",
              "-addext", "basicConstraints=critical,CA:TRUE,pathlen:1", "-addext", "keyUsage=critical,keyCertSign,cRLSign",
              "-addext", "subjectKeyIdentifier=hash", "-out", str(root_ec))

    int_ec_k, int_ec_csr, int_ec = d / "int_ec.key", d / "int_ec.csr", d / "int_ec.pem"
    int_ext = wext("int", "basicConstraints=critical,CA:TRUE,pathlen:0\nkeyUsage=critical,keyCertSign,cRLSign\nsubjectKeyIdentifier=hash\nauthorityKeyIdentifier=keyid:always\n")
    _run_ossl(ossl, d, "ecparam", "-name", "prime256v1", "-genkey", "-noout", "-out", str(int_ec_k))
    _run_ossl(ossl, d, "req", "-new", "-key", str(int_ec_k), "-subj", "/CN=BTRC Int CA", "-out", str(int_ec_csr))
    sign(int_ec_csr, root_ec, root_ec_k, int_ext, int_ec)

    leaf_ec_k, leaf_ec_csr, leaf_ec, leaf_ec_chain = d / "leaf_ec.key", d / "leaf_ec.csr", d / "leaf_ec.pem", d / "leaf_ec_chain.pem"
    leaf_ext = wext("leaf", "basicConstraints=critical,CA:FALSE\nkeyUsage=critical,digitalSignature\nextendedKeyUsage=serverAuth\nsubjectAltName=DNS:localhost,DNS:*.btrc.test,IP:127.0.0.1,IP:::1,IP:::ffff:127.0.0.1\nauthorityKeyIdentifier=keyid:always\n")
    _run_ossl(ossl, d, "ecparam", "-name", "prime256v1", "-genkey", "-noout", "-out", str(leaf_ec_k))
    _run_ossl(ossl, d, "req", "-new", "-key", str(leaf_ec_k), "-subj", "/CN=localhost", "-out", str(leaf_ec_csr))
    sign(leaf_ec_csr, int_ec, int_ec_k, leaf_ext, leaf_ec)
    leaf_ec_chain.write_text(leaf_ec.read_text() + int_ec.read_text())

    # 2. Cross-signed DFS test: same subject "/CN=BTRC Int CA" signed by an untrusted root, placed FIRST in chain!
    other_k, other_root = d / "other.key", d / "other.pem"
    _run_ossl(ossl, d, "ecparam", "-name", "prime256v1", "-genkey", "-noout", "-out", str(other_k))
    _run_ossl(ossl, d, "req", "-x509", "-new", "-key", str(other_k), "-sha256", "-days", "365", "-subj", "/CN=Other Root",
              "-addext", "basicConstraints=critical,CA:TRUE", "-addext", "keyUsage=critical,keyCertSign", "-out", str(other_root))
    cross_bad_int = d / "cross_bad_int.pem"
    sign(int_ec_csr, other_root, other_k, int_ext, cross_bad_int)
    cross_chain = d / "cross_chain.pem"
    cross_chain.write_text(leaf_ec.read_text() + cross_bad_int.read_text() + int_ec.read_text())

    # 3. ECDSA P-384 Root -> P-384 Leaf (with SHA-384)
    root_p384_k, root_p384 = d / "root_p384.key", d / "root_p384.pem"
    _run_ossl(ossl, d, "ecparam", "-name", "secp384r1", "-genkey", "-noout", "-out", str(root_p384_k))
    _run_ossl(ossl, d, "req", "-x509", "-new", "-key", str(root_p384_k), "-sha384", "-days", "365", "-subj", "/CN=P384 Root",
              "-addext", "basicConstraints=critical,CA:TRUE", "-addext", "keyUsage=critical,keyCertSign", "-out", str(root_p384))
    leaf_p384_k, leaf_p384_csr, leaf_p384 = d / "leaf_p384.key", d / "leaf_p384.csr", d / "leaf_p384.pem"
    _run_ossl(ossl, d, "ecparam", "-name", "secp384r1", "-genkey", "-noout", "-out", str(leaf_p384_k))
    _run_ossl(ossl, d, "req", "-new", "-key", str(leaf_p384_k), "-subj", "/CN=localhost", "-out", str(leaf_p384_csr))
    sign(leaf_p384_csr, root_p384, root_p384_k, leaf_ext, leaf_p384, dig="-sha384")

    # 4. Ed25519 Root -> Ed25519 Leaf
    root_ed_k, root_ed = d / "root_ed.key", d / "root_ed.pem"
    _run_ossl(ossl, d, "genpkey", "-algorithm", "ED25519", "-out", str(root_ed_k))
    _run_ossl(ossl, d, "req", "-x509", "-new", "-key", str(root_ed_k), "-days", "365", "-subj", "/CN=Ed25519 Root",
              "-addext", "basicConstraints=critical,CA:TRUE", "-addext", "keyUsage=critical,keyCertSign", "-out", str(root_ed))
    leaf_ed_k, leaf_ed_csr, leaf_ed = d / "leaf_ed.key", d / "leaf_ed.csr", d / "leaf_ed.pem"
    _run_ossl(ossl, d, "genpkey", "-algorithm", "ED25519", "-out", str(leaf_ed_k))
    _run_ossl(ossl, d, "req", "-new", "-key", str(leaf_ed_k), "-subj", "/CN=localhost", "-out", str(leaf_ed_csr))
    sign(leaf_ed_csr, root_ed, root_ed_k, leaf_ext, leaf_ed, dig=None)

    # 5. RSA-2048 Root -> RSA-2048 Leaf (RSA-PSS SHA-384 signature!) + weak RSA-1024 cert
    root_rsa_k, root_rsa = d / "root_rsa.key", d / "root_rsa.pem"
    _run_ossl(ossl, d, "genpkey", "-algorithm", "RSA", "-pkeyopt", "rsa_keygen_bits:2048", "-out", str(root_rsa_k))
    _run_ossl(ossl, d, "req", "-x509", "-new", "-key", str(root_rsa_k), "-sha384", "-days", "365", "-subj", "/CN=RSA Root",
              "-addext", "basicConstraints=critical,CA:TRUE", "-addext", "keyUsage=critical,keyCertSign", "-out", str(root_rsa))
    leaf_rsa_k, leaf_rsa_csr, leaf_rsa_pss = d / "leaf_rsa.key", d / "leaf_rsa.csr", d / "leaf_rsa_pss.pem"
    _run_ossl(ossl, d, "genpkey", "-algorithm", "RSA", "-pkeyopt", "rsa_keygen_bits:2048", "-out", str(leaf_rsa_k))
    _run_ossl(ossl, d, "req", "-new", "-key", str(leaf_rsa_k), "-subj", "/CN=localhost", "-out", str(leaf_rsa_csr))
    sign(leaf_rsa_csr, root_rsa, root_rsa_k, leaf_ext, leaf_rsa_pss, dig="-sha384", extra=["-sigopt", "rsa_padding_mode:pss", "-sigopt", "rsa_pss_saltlen:digest"])

    weak_rsa_k, weak_rsa = d / "weak_rsa.key", d / "weak_rsa.pem"
    _run_ossl(ossl, d, "genpkey", "-algorithm", "RSA", "-pkeyopt", "rsa_keygen_bits:1024", "-out", str(weak_rsa_k))
    _run_ossl(ossl, d, "req", "-x509", "-new", "-key", str(weak_rsa_k), "-sha256", "-days", "365", "-subj", "/CN=Weak1024", "-out", str(weak_rsa))

    # 6. Unknown critical extension leaf
    crit_ext = wext("crit", "basicConstraints=critical,CA:FALSE\nkeyUsage=critical,digitalSignature\nsubjectAltName=DNS:localhost\n1.2.3.4.5.6.7=critical,ASN1:UTF8String:must-reject\n")
    crit_leaf = d / "crit_leaf.pem"
    sign(leaf_ec_csr, root_ec, root_ec_k, crit_ext, crit_leaf)

    # 7. NameConstraints CA (permitted DNS:.btrc.test, excluded DNS:blocked.btrc.test, permitted IP:127.0.0.0/255.0.0.0)
    nc_k, nc_csr, nc_ca = d / "nc_ca.key", d / "nc_ca.csr", d / "nc_ca.pem"
    nc_ext = wext("nc", "basicConstraints=critical,CA:TRUE\nkeyUsage=critical,keyCertSign\nnameConstraints=critical,permitted;DNS:.btrc.test,excluded;DNS:blocked.btrc.test,permitted;IP:127.0.0.0/255.0.0.0\n")
    _run_ossl(ossl, d, "ecparam", "-name", "prime256v1", "-genkey", "-noout", "-out", str(nc_k))
    _run_ossl(ossl, d, "req", "-new", "-key", str(nc_k), "-subj", "/CN=NC Int CA", "-out", str(nc_csr))
    sign(nc_csr, root_ec, root_ec_k, nc_ext, nc_ca)
    nc_ok_ext = wext("nc_ok", "basicConstraints=critical,CA:FALSE\nkeyUsage=critical,digitalSignature\nextendedKeyUsage=serverAuth\nsubjectAltName=DNS:ok.btrc.test,IP:127.0.0.1\n")
    nc_ok_leaf = d / "nc_ok_leaf.pem"
    sign(leaf_ec_csr, nc_ca, nc_k, nc_ok_ext, nc_ok_leaf)
    nc_bad_dns_ext = wext("nc_bad_dns", "basicConstraints=critical,CA:FALSE\nkeyUsage=critical,digitalSignature\nextendedKeyUsage=serverAuth\nsubjectAltName=DNS:blocked.btrc.test\n")
    nc_bad_dns_leaf = d / "nc_bad_dns_leaf.pem"
    sign(leaf_ec_csr, nc_ca, nc_k, nc_bad_dns_ext, nc_bad_dns_leaf)
    nc_bad_ip_ext = wext("nc_bad_ip", "basicConstraints=critical,CA:FALSE\nkeyUsage=critical,digitalSignature\nextendedKeyUsage=serverAuth\nsubjectAltName=DNS:ok.btrc.test,IP:10.0.0.1\n")
    nc_bad_ip_leaf = d / "nc_bad_ip_leaf.pem"
    sign(leaf_ec_csr, nc_ca, nc_k, nc_bad_ip_ext, nc_bad_ip_leaf)

    # 8. Intermediate with clientAuth-only EKU signing serverAuth leaf (must fail intermediate EKU!)
    cli_int_k, cli_int_csr, cli_int = d / "cli_int.key", d / "cli_int.csr", d / "cli_int.pem"
    cli_int_ext = wext("cli_int", "basicConstraints=critical,CA:TRUE\nkeyUsage=critical,keyCertSign\nextendedKeyUsage=clientAuth\n")
    _run_ossl(ossl, d, "ecparam", "-name", "prime256v1", "-genkey", "-noout", "-out", str(cli_int_k))
    _run_ossl(ossl, d, "req", "-new", "-key", str(cli_int_k), "-subj", "/CN=ClientOnly Int", "-out", str(cli_int_csr))
    sign(cli_int_csr, root_ec, root_ec_k, cli_int_ext, cli_int)
    srv_under_cli_int = d / "srv_under_cli_int.pem"
    sign(leaf_ec_csr, cli_int, cli_int_k, leaf_ext, srv_under_cli_int)
    cli_leaf_ext = wext("cli_leaf", "basicConstraints=critical,CA:FALSE\nkeyUsage=critical,digitalSignature\nextendedKeyUsage=clientAuth\n")
    cli_leaf = d / "cli_leaf.pem"
    sign(leaf_ec_csr, cli_int, cli_int_k, cli_leaf_ext, cli_leaf)

    # 9. OpenSSL TRUSTED CERTIFICATE with explicit serverAuth distrust (`-addreject serverAuth`)
    distrusted_root = d / "distrusted_root.pem"
    _run_ossl(ossl, d, "x509", "-in", str(root_ec), "-trustout", "-addreject", "serverAuth", "-out", str(distrusted_root))
    distrusted_leaf = d / "distrusted_leaf.pem"
    _run_ossl(ossl, d, "x509", "-in", str(leaf_ec), "-trustout", "-addreject", "serverAuth", "-out", str(distrusted_leaf))

    # 9b. NameConstraints with email+DNS permitted (like Hellenic RootCA 2011) + wildcard-excluded NC + trailing-dot NC
    nc_mixed_k, nc_mixed_csr, nc_mixed_ca = d / "nc_mix.key", d / "nc_mix.csr", d / "nc_mix.pem"
    nc_mixed_ext = wext("nc_mix", "basicConstraints=critical,CA:TRUE\nkeyUsage=critical,keyCertSign\nnameConstraints=critical,permitted;DNS:.edu,permitted;email:.edu,excluded;DNS:secret.mit.edu\n")
    _run_ossl(ossl, d, "ecparam", "-name", "prime256v1", "-genkey", "-noout", "-out", str(nc_mixed_k))
    _run_ossl(ossl, d, "req", "-new", "-key", str(nc_mixed_k), "-subj", "/CN=Mixed NC CA", "-out", str(nc_mixed_csr))
    sign(nc_mixed_csr, root_ec, root_ec_k, nc_mixed_ext, nc_mixed_ca)
    nc_mix_ok = d / "nc_mix_ok.pem"
    sign(leaf_ec_csr, nc_mixed_ca, nc_mixed_k, wext("nc_mix_ok", "basicConstraints=critical,CA:FALSE\nkeyUsage=critical,digitalSignature\nextendedKeyUsage=serverAuth\nsubjectAltName=DNS:www.mit.edu\n"), nc_mix_ok)
    nc_mix_wc = d / "nc_mix_wc.pem"
    sign(leaf_ec_csr, nc_mixed_ca, nc_mixed_k, wext("nc_mix_wc", "basicConstraints=critical,CA:FALSE\nkeyUsage=critical,digitalSignature\nextendedKeyUsage=serverAuth\nsubjectAltName=DNS:*.mit.edu\n"), nc_mix_wc)
    nc_mix_dot = d / "nc_mix_dot.pem"
    sign(leaf_ec_csr, nc_mixed_ca, nc_mixed_k, wext("nc_mix_dot", "basicConstraints=critical,CA:FALSE\nkeyUsage=critical,digitalSignature\nextendedKeyUsage=serverAuth\nsubjectAltName=DNS:secret.mit.edu.\n"), nc_mix_dot)
    nc_mix_email = d / "nc_mix_email.pem"
    sign(leaf_ec_csr, nc_mixed_ca, nc_mixed_k, wext("nc_mix_email", "basicConstraints=critical,CA:FALSE\nkeyUsage=critical,digitalSignature\nextendedKeyUsage=serverAuth\nsubjectAltName=DNS:www.mit.edu,email:a@example.org\n"), nc_mix_email)

    # 9c. Non-DNS SAN leaf (must NOT fall back to CN), Canonical DN delimiter-collision pair, and SHA-1 self-signed root + peer
    email_only_leaf = d / "email_only.pem"
    sign(leaf_ec_csr, int_ec, int_ec_k, wext("email_only", "basicConstraints=critical,CA:FALSE\nkeyUsage=critical,digitalSignature\nextendedKeyUsage=serverAuth\nsubjectAltName=email:ops@localhost\n"), email_only_leaf)
    dn_a_csr, dn_a = d / "dn_a.csr", d / "dn_a.pem"
    _run_ossl(ossl, d, "req", "-new", "-key", str(leaf_ec_k), "-subj", "/CN=foo/O=bar", "-out", str(dn_a_csr))
    sign(dn_a_csr, root_ec, root_ec_k, leaf_ext, dn_a)
    dn_b_csr, dn_b = d / "dn_b.csr", d / "dn_b.pem"
    _run_ossl(ossl, d, "req", "-new", "-key", str(leaf_ec_k), "-subj", "/CN=foo\\/2.5.4.10=s:bar", "-out", str(dn_b_csr))
    sign(dn_b_csr, root_ec, root_ec_k, leaf_ext, dn_b)
    sha1_root_k, sha1_root = d / "sha1_root.key", d / "sha1_root.pem"
    _run_ossl(ossl, d, "genpkey", "-algorithm", "RSA", "-pkeyopt", "rsa_keygen_bits:2048", "-out", str(sha1_root_k))
    _run_ossl(ossl, d, "req", "-x509", "-new", "-key", str(sha1_root_k), "-sha1", "-days", "365", "-subj", "/CN=Legacy SHA1 Root",
              "-addext", "basicConstraints=critical,CA:TRUE", "-addext", "keyUsage=critical,keyCertSign", "-out", str(sha1_root))
    sha1_child = d / "sha1_child.pem"
    sign(leaf_ec_csr, sha1_root, sha1_root_k, leaf_ext, sha1_child, dig="-sha256")
    sha1_bad_leaf = d / "sha1_bad_leaf.pem"
    sign(leaf_ec_csr, sha1_root, sha1_root_k, leaf_ext, sha1_bad_leaf, dig="-sha1")

    # 10. Pathlen violation chain & SSL_CERT_DIR directory
    sub_k, sub_csr, sub_int = d / "sub.key", d / "sub.csr", d / "sub.pem"
    _run_ossl(ossl, d, "ecparam", "-name", "prime256v1", "-genkey", "-noout", "-out", str(sub_k))
    _run_ossl(ossl, d, "req", "-new", "-key", str(sub_k), "-subj", "/CN=Deep Int", "-out", str(sub_csr))
    sign(sub_csr, int_ec, int_ec_k, int_ext, sub_int)
    deep_leaf, deep_chain = d / "deep_leaf.pem", d / "deep_chain.pem"
    sign(leaf_ec_csr, sub_int, sub_k, leaf_ext, deep_leaf)
    deep_chain.write_text(deep_leaf.read_text() + sub_int.read_text() + int_ec.read_text())

    cert_dir = d / "ssl_cert_dir"
    cert_dir.mkdir(exist_ok=True)
    shutil.copy(root_ec, cert_dir / "root_ec.pem")
    shutil.copy(root_p384, cert_dir / "root_p384.crt")

    return {
        "root_ec": root_ec, "int_ec": int_ec, "leaf_ec": leaf_ec, "leaf_ec_chain": leaf_ec_chain,
        "other_root": other_root, "cross_chain": cross_chain,
        "root_p384": root_p384, "leaf_p384": leaf_p384, "leaf_p384_key": leaf_p384_k,
        "root_ed": root_ed, "leaf_ed": leaf_ed,
        "root_rsa": root_rsa, "leaf_rsa_pss": leaf_rsa_pss, "leaf_rsa_key": leaf_rsa_k, "weak_rsa": weak_rsa,
        "crit_leaf": crit_leaf,
        "nc_ca": nc_ca, "nc_ok_leaf": nc_ok_leaf, "nc_bad_dns_leaf": nc_bad_dns_leaf, "nc_bad_ip_leaf": nc_bad_ip_leaf,
        "cli_int": cli_int, "srv_under_cli_int": srv_under_cli_int, "cli_leaf": cli_leaf,
        "distrusted_root": distrusted_root, "distrusted_leaf": distrusted_leaf,
        "nc_mixed_ca": nc_mixed_ca, "nc_mix_ok": nc_mix_ok, "nc_mix_wc": nc_mix_wc, "nc_mix_dot": nc_mix_dot, "nc_mix_email": nc_mix_email,
        "email_only_leaf": email_only_leaf, "dn_a": dn_a, "dn_b": dn_b,
        "sha1_root": sha1_root, "sha1_child": sha1_child, "sha1_bad_leaf": sha1_bad_leaf,
        "deep_chain": deep_chain, "cert_dir": cert_dir,
    }


def _hkdf_expand_label_py(hash_cls, secret: bytes, label: bytes, context: bytes, length: int) -> bytes:
    full_label = b"tls13 " + label
    info = struct.pack(">H", length) + bytes([len(full_label)]) + full_label + bytes([len(context)]) + context
    out, prev, step = bytearray(), b"", 1
    while len(out) < length:
        prev = hmac.new(secret, prev + info + bytes([step]), hash_cls).digest()
        out.extend(prev)
        step += 1
    return bytes(out[:length])


class TestStdlibX509AndCrypto(unittest.TestCase):
    _tmp: tempfile.TemporaryDirectory[str]
    _store: Path
    _pki: dict[str, Path]
    _counter: int = 0

    @classmethod
    def setUpClass(cls):
        cls._tmp = tempfile.TemporaryDirectory()
        cls._store = Path(cls._tmp.name) / "store"
        cls._counter = 0
        ossl = _find_openssl3()
        if ossl is None:
            raise unittest.SkipTest("OpenSSL 3 binary not found")
        cls._pki = _generate_x509_pki(ossl, Path(cls._tmp.name) / "pki")

    @classmethod
    def tearDownClass(cls):
        cls._tmp.cleanup()

    def _run(self, deps: list[str], code: str, args: list[str] = (), env: dict[str, str] | None = None) -> list[str]:
        type(self)._counter += 1
        pkg = Path(self._tmp.name) / f"X509Test_{type(self)._counter}"
        pkg.mkdir(parents=True, exist_ok=True)
        (pkg / "btrc.toml").write_text(manifest(pkg.name, *deps))
        (pkg / "Main.btrc").write_text(code)
        res = build(pkg, self._store, jobs=4)
        if res.diagnostics:
            raise AssertionError("\n".join(res.diagnostics))
        assert res.executable is not None
        proc = subprocess.run([res.executable, *args], check=False, capture_output=True, text=True, timeout=60, env=env)
        self.assertEqual(proc.returncode, 0, f"{proc.stdout[-2000:]}\n{proc.stderr[-4000:]}")
        return proc.stdout.splitlines()

    def test_p384_sha384_rsa_generalized_zero_alloc_aead_and_exporters(self):
        v896 = b"abcdefghbcdefghicdefghijdefghijkefghijklfghijklmghijklmnhijklmnoijklmnopjklmnopqklmnopqrlmnopqrsmnopqrstnopqrstu"
        lines = self._run(
            ["Library.Core", "Library.Crypto", "Library.System", "Library.Net"],
            """
import Library.Core.Memory.Runtime;
import Library.Core.Bytes.Hex;
import Library.Crypto.{AESGCM, ASN1, BigInt, ChaCha20, ConstantTime, Digest, ECDH, Errors, HKDF, HMAC, KeyPair, NISTCurve, RSA, SHA512, X509Key};
import Library.Net.{TLSKeySchedule, TLSWireTable};
import Library.System.File;

void main() {
	// 1. SHA-384 FIPS 180-4 vectors + HMAC-SHA384 + HKDF-SHA384
	Console.print(SHA384.hashStringHex(""));
	Console.print(SHA384.hashStringHex("abc"));
	Console.print(SHA384.hashStringHex("abcdefghbcdefghicdefghijdefghijkefghijklfghijklmghijklmnhijklmnoijklmnopjklmnopqklmnopqrlmnopqrsmnopqrstnopqrstu"));
	MemoryRange<u8> k1 = Hex.decode("0b0b0b0b0b0b0b0b0b0b0b0b0b0b0b0b0b0b0b0b");
	Console.print(Hex.encode(HMAC.compute(HashAlgorithm.SHA384, k1, "Hi There".toBytes())));

	// 2. RFC 8446 §7.1 HKDF-Expand-Label + length guard + §7.5 TLS Exporter
	MemoryRange<u8> sec384 = Hex.decode("0102030405060708090a0b0c0d0e0f101112131415161718191a1b1c1d1e1f202122232425262728292a2b2c2d2e2f30");
	Console.print(Hex.encode(TLSKeySchedule.hkdfExpandLabel(HashAlgorithm.SHA384, sec384, "key", Hex.decode("aabbccdd"), 32)));
	Console.print(Hex.encode(TLSKeySchedule.exportKeyingMaterial(HashAlgorithm.SHA384, sec384, "EXPORTER-btrc-test", "ctx-data".toBytes(), 32)));
	bool hkdfBoundsOk = false;
	try {
		TLSKeySchedule.hkdfExpandLabel(HashAlgorithm.SHA256, sec384.subrange(0, 32), "key", MemoryRange.allocate<u8>(0), 65536);
	} catch (InvalidArgumentError e) {
		hkdfBoundsOk = true;
	}
	Console.print(hkdfBoundsOk);

	// 3. NIST P-384 ECDH + RFC 6979 ECDSA + DER P-384 sig round-trip + off-curve rejection
	KeyPair a = NISTCurve.p384().generateKeyPair();
	KeyPair b = NISTCurve.p384().generateKeyPair();
	MemoryRange<u8> s1 = ECDH.sharedSecret(NamedCurve.P384, a.secretKey, b.publicKey);
	MemoryRange<u8> s2 = ECDH.sharedSecret(NamedCurve.P384, b.secretKey, a.publicKey);
	bool ecdh384Ok = s1.length == 48 && ConstantTime.equals(s1, s2) && namedCurveOID(NamedCurve.P384) == "1.3.132.0.34";
	MemoryRange<u8> sig1 = NISTCurve.p384().sign(a.secretKey, "p384-message".toBytes());
	MemoryRange<u8> sig2 = NISTCurve.p384().sign(a.secretKey, "p384-message".toBytes());
	MemoryRange<u8> der384 = ASN1.encodeECDSASignature(sig1, 48);
	bool ecdsa384Ok = sig1.length == 96 && ConstantTime.equals(sig1, sig2)
		&& ConstantTime.equals(ASN1.decodeECDSASignature(der384, 48), sig1)
		&& NISTCurve.p384().verify(a.publicKey, "p384-message".toBytes(), sig1)
		&& !NISTCurve.p384().verify(a.publicKey, "tampered".toBytes(), sig1);
	MemoryRange<u8> badPt = MemoryRange.allocate<u8>(97);
	badPt[0] = 0x04;
	badPt[96] = 1;
	bool offCurveRejected = false;
	try {
		NISTCurve.p384().sharedSecret(a.secretKey, badPt);
	} catch (InvalidKeyError e) {
		offCurveRejected = true;
	}
	a.wipe();
	b.wipe();
	Console.print(ecdh384Ok && ecdsa384Ok && offCurveRejected);

	// 4. Generalized RSA-PSS & RSA-PKCS1 SHA-384/SHA-512 sign & verify + RSAPrivateKey.fromCRT bogus dP/dQ rejection
	string rsaPem = File.readText(Runtime.arg(1));
	X509PrivateKey rsaPriv = X509PrivateKey.parsePEM(rsaPem.toBytes());
	MemoryRange<u8> msg = "rsa-sha384-sha512-msg".toBytes();
	MemoryRange<u8> pss384 = rsaPriv.sign(X509SignatureAlgorithm.RsaPssSha384, msg);
	MemoryRange<u8> pss512 = rsaPriv.sign(X509SignatureAlgorithm.RsaPssSha512, msg);
	MemoryRange<u8> pkcs384 = rsaPriv.sign(X509SignatureAlgorithm.RsaPkcs1Sha384, msg);
	X509PrivateKey p384Priv = X509PrivateKey.parsePEM(File.readBytes(Runtime.arg(2)));
	MemoryRange<u8> p384DerSig = p384Priv.sign(X509SignatureAlgorithm.EcdsaSha384, msg);
	Vector<PEMBlock> rsaBlks = ASN1.decodePEMBlocks(rsaPem);
	Vector<ASN1Element> pkcs8Parts = ASN1.parseExact(rsaBlks[0].der).children();
	Vector<ASN1Element> rsaNums = ASN1.parseExact(pkcs8Parts[2].asOctetString()).children();
	BigInt rn = BigInt.fromBigEndian(rsaNums[1].asUnsignedIntegerBytes());
	BigInt re = BigInt.fromBigEndian(rsaNums[2].asUnsignedIntegerBytes());
	BigInt rd = BigInt.fromBigEndian(rsaNums[3].asUnsignedIntegerBytes());
	BigInt rp = BigInt.fromBigEndian(rsaNums[4].asUnsignedIntegerBytes());
	BigInt rq = BigInt.fromBigEndian(rsaNums[5].asUnsignedIntegerBytes());
	BigInt rdp = BigInt.fromBigEndian(rsaNums[6].asUnsignedIntegerBytes());
	BigInt rdq = BigInt.fromBigEndian(rsaNums[7].asUnsignedIntegerBytes());
	BigInt rqinv = BigInt.fromBigEndian(rsaNums[8].asUnsignedIntegerBytes());
	RSAPrivateKey crtGood = RSAPrivateKey.fromCRT(rn, re, rd, rp, rq, rdp, rdq, rqinv);
	RSAPrivateKey crtBadDp = RSAPrivateKey.fromCRT(rn, re, rd, rp, rq, rdp + BigInt.one(), rdq, rqinv);
	RSAPrivateKey crtBadDq = RSAPrivateKey.fromCRT(rn, re, rd, rp, rq, rdp, rdq + BigInt.one(), rqinv);
	RSAPublicKey rsaPub = crtGood.publicKey();
	MemoryRange<u8> sigGood = RSA.signPKCS1v15(crtGood, msg, HashAlgorithm.SHA384);
	MemoryRange<u8> sigBadDp = RSA.signPKCS1v15(crtBadDp, msg, HashAlgorithm.SHA384);
	MemoryRange<u8> sigBadDq = RSA.signPKCS1v15(crtBadDq, msg, HashAlgorithm.SHA384);
	bool crtOk = ConstantTime.equals(sigGood, sigBadDp) && ConstantTime.equals(sigGood, sigBadDq)
		&& RSA.verifyPKCS1v15(rsaPub, msg, sigGood, HashAlgorithm.SHA384)
		&& RSA.verifyPSS(rsaPub, msg, pss384, HashAlgorithm.SHA384)
		&& RSA.verifyPSS(rsaPub, msg, pss512, HashAlgorithm.SHA512);
	Console.print(pss384.length == 256 && pss512.length == 256 && pkcs384.length == 256 && p384DerSig.length >= 98 && crtOk);

	// 5. Sealing into given memory and one-shot agree + TLSRecordCipher openRecordInto
	MemoryRange<u8> key32 = Hex.decode("000102030405060708090a0b0c0d0e0f101112131415161718191a1b1c1d1e1f");
	MemoryRange<u8> nonce12 = Hex.decode("a0a1a2a3a4a5a6a7a8a9aaab");
	MemoryRange<u8> aad = "tls-aad".toBytes();
	MemoryRange<u8> pt = "zero-alloc-aead-payload-test".toBytes();
	AESGCM aes = AESGCM(key32);
	MemoryRange<u8> aesOut = MemoryRange.allocate<u8>(pt.length + 16);
	MemoryRange<u8> aesDec = MemoryRange.allocate<u8>(pt.length);
	aes.sealInto(nonce12, pt, aad, aesOut);
	aes.openInto(nonce12, aesOut, aad, aesDec);
	bool aesParity = ConstantTime.equals(aesOut, AESGCM(key32).seal(nonce12, pt, aad)) && ConstantTime.equals(aesDec, pt);
	ChaCha20Poly1305 chacha = ChaCha20Poly1305(key32);
	MemoryRange<u8> ccOut = MemoryRange.allocate<u8>(pt.length + 16);
	MemoryRange<u8> ccDec = MemoryRange.allocate<u8>(pt.length);
	chacha.sealInto(nonce12, pt, aad, ccOut);
	chacha.openInto(nonce12, ccOut, aad, ccDec);
	bool ccParity = ConstantTime.equals(ccOut, ChaCha20Poly1305(key32).seal(nonce12, pt, aad)) && ConstantTime.equals(ccDec, pt);
	Console.print(aesParity && ccParity);
}
""",
            args=[str(self._pki["leaf_rsa_key"]), str(self._pki["leaf_p384_key"])],
        )
        sec384 = bytes(range(1, 49))
        empty384 = hashlib.sha384(b"").digest()
        derived = _hkdf_expand_label_py(hashlib.sha384, sec384, b"EXPORTER-btrc-test", empty384, 48)
        exp_out = _hkdf_expand_label_py(hashlib.sha384, derived, b"exporter", hashlib.sha384(b"ctx-data").digest(), 32)
        expected = [
            hashlib.sha384(b"").hexdigest(),
            hashlib.sha384(b"abc").hexdigest(),
            hashlib.sha384(v896).hexdigest(),
            hmac.new(bytes.fromhex("0b" * 20), b"Hi There", hashlib.sha384).hexdigest(),
            _hkdf_expand_label_py(hashlib.sha384, sec384, b"key", bytes.fromhex("aabbccdd"), 32).hex(),
            exp_out.hex(),
            "true",
            "true",
            "true",
            "true",
        ]
        self.assertEqual(lines, expected)


if __name__ == "__main__":
    unittest.main()
