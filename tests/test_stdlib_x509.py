"""Tests for P-384, SHA-384, generalized RSA, zero-alloc AEAD, hardened ASN.1, X.509 v3, NameConstraints, DFS chain verification, and TrustStore.

From the repository root:
    nix develop -c env PYTHONPATH=engine/python python3 -B -m unittest tests/test_stdlib_x509.py
"""

from __future__ import annotations

import glob
import hashlib
import hmac
import os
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


def _generate_directory_name_pki(ossl: str, d: Path) -> dict[str, Path]:
    """A root and an intermediate whose NameConstraints permit `C=US,O=Acme` and exclude `C=US,O=Acme,OU=Blocked`, with certificates under it."""
    d.mkdir(parents=True, exist_ok=True)
    out: dict[str, Path] = {}
    ca = "basicConstraints=critical,CA:TRUE\nkeyUsage=critical,keyCertSign\n"
    leaf = "basicConstraints=critical,CA:FALSE\nkeyUsage=critical,digitalSignature\nextendedKeyUsage=serverAuth\n"
    dns, names = "subjectAltName=DNS:localhost\n", "[inside]\nC=US\nO=Acme\nCN=alt\n[outside]\nC=US\nO=Other\n"

    def issue(name: str, subject: str, ext: str, issuer: str = "") -> None:
        key, csr, conf, out[name] = d / f"{name}.key", d / f"{name}.csr", d / f"{name}.ext", d / f"{name}.pem"
        conf.write_text(ext)
        _run_ossl(ossl, d, "ecparam", "-name", "prime256v1", "-genkey", "-noout", "-out", str(key))
        _run_ossl(ossl, d, "req", "-new", "-key", str(key), "-subj", subject, "-out", str(csr))
        signer = ["-CA", str(out[issuer]), "-CAkey", str(d / f"{issuer}.key"), "-CAcreateserial"] if issuer else ["-key", str(key)]
        _run_ossl(ossl, d, "x509", "-req", "-in", str(csr), *signer, "-sha256", "-days", "365", "-extfile", str(conf), "-out", str(out[name]))

    issue("root", "/CN=Directory Root", ca)
    issue("ca", "/C=US/O=Acme/CN=Constrained CA", ca + "nameConstraints=critical,permitted;dirName:acme,excluded;dirName:blocked\n"
          "[acme]\nC=US\nO=Acme\n[blocked]\nC=US\nO=Acme\nOU=Blocked\n", "root")
    issue("ok", "/C=US/O=Acme/CN=localhost", leaf + dns, "ca")
    issue("ok_san", "/C=US/O=Acme/CN=localhost", leaf + "subjectAltName=DNS:localhost,dirName:inside\n" + names, "ca")
    issue("ok_empty", "/", leaf + "subjectAltName=critical,DNS:localhost\n", "ca")
    issue("bad_value_prefix", "/C=US/O=Acme Evil/CN=localhost", leaf + dns, "ca")
    issue("bad_parent", "/C=US/CN=localhost", leaf + dns, "ca")
    issue("bad_excluded", "/C=US/O=Acme/OU=Blocked/CN=localhost", leaf + dns, "ca")
    issue("bad_san", "/C=US/O=Acme/CN=localhost", leaf + "subjectAltName=DNS:localhost,dirName:outside\n" + names, "ca")
    issue("bad_sub_ca", "/C=US/O=Other/CN=Sub CA", ca, "ca")
    issue("under_bad_sub_ca", "/C=US/O=Acme/CN=localhost", leaf + dns, "bad_sub_ca")
    issue("ok_sub_ca", "/C=US/O=Acme/CN=Sub CA", ca, "ca")
    issue("under_ok_sub_ca", "/C=US/O=Acme/CN=localhost", leaf + dns, "ok_sub_ca")
    return out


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

    def test_asn1_hardening_and_x509_v3_critical_nameconstraints_dfs_and_truststore(self):
        p = self._pki
        lines = self._run(
            ["Library.Core", "Library.Crypto", "Library.System", "Library.Net"],
            """
import Library.Core.Memory.Runtime;
import Library.Core.Bytes.{Bytes, Hex};
import Library.Crypto.{ASN1, ConstantTime, Digest, ECDH, Errors, RSA, X509Certificate, X509Chain, X509Key, X509Name};
import Library.Net.{TLSKeySchedule, TrustStore};
import Library.Core.Time.Clock;
import Library.System.{Env, File, TargetOS};

bool parseFails(string hexStr) {
	try {
		ASN1.parseExact(Hex.decode(hexStr));
		return false;
	} catch (FormatError e) {
		return true;
	}
}

void main() {
	// 1. Hardened ASN.1: multi-byte first OID subid (2.48, 2.999, 2.25.12345678901234567890), u64 > I64_MAX arc,
	//    invalid calendar date -> FormatError, primitive children(), NUL in string, BMPString/UniversalString, depth cap.
	string oid248 = ASN1.parseExact(Hex.decode("06028100")).asOIDString();
	string oid2999 = ASN1.parseExact(Hex.decode("06028837")).asOIDString();
	// u64 arc = 2^63 + 1 = 9223372036854775809 (VLQ: 81 80 80 80 80 80 80 80 80 01)
	string oidBig = ASN1.parseExact(Hex.decode("060b2a81808080808080808001")).asOIDString();
	bool oidOk = oid248 == "2.48" && oid2999 == "2.999" && oidBig == "1.2.9223372036854775809";

	bool badDateOk = false;
	try {
		ASN1.parseExact(Hex.decode("170d3236303233303030303030305a")).asUnixSeconds();
	} catch (FormatError e) {
		badDateOk = true;
	}
	bool primChildOk = false;
	try {
		ASN1.parseExact(Hex.decode("04023000")).children();
	} catch (FormatError e) {
		primChildOk = true;
	}
	bool nulStrOk = false;
	try {
		ASN1.parseExact(Hex.decode("0c0461006263")).asTextString();
	} catch (FormatError e) {
		nulStrOk = true;
	}
	string bmpTxt = ASN1.parseExact(Hex.decode("1e0400480069")).asTextString();
	string uniTxt = ASN1.parseExact(Hex.decode("1c080000004f0000004b")).asTextString();
	// 70 nested SEQUENCEs must fail depth cap (> 64)
	MemoryRange<u8> deepDer = MemoryRange.allocate<u8>(0);
	for (i64 d = 0; d < 70; d += 1) {
		deepDer = ASN1.encodeTLV(ASN1_TAG_SEQUENCE, deepDer);
	}
	bool depthCapOk = false;
	try {
		ASN1Element cur = ASN1.parseExact(deepDer);
		for (i64 d = 0; d < 70; d += 1) {
			cur = cur.children()[0];
		}
	} catch (FormatError e) {
		depthCapOk = true;
	}
	Console.print(oidOk && badDateOk && primChildOk && nulStrOk && bmpTxt == "Hi" && uniTxt == "OK" && depthCapOk && parseFails("30800000"));

	// 2. Positive X.509: P-256 3-tier, P-384, Ed25519, RSA-PSS SHA-384, IPv4-mapped IPv6, cross-signed DFS backtracking!
	X509Certificate rootEc = X509Certificate.parsePEM(File.readText(Runtime.arg(1)));
	Vector<X509Certificate> chainEc = X509Certificate.parsePEMBundle(File.readText(Runtime.arg(2)));
	Vector<X509Certificate> crossChain = X509Certificate.parsePEMBundle(File.readText(Runtime.arg(3)));
	X509Certificate rootP384 = X509Certificate.parsePEM(File.readText(Runtime.arg(4)));
	X509Certificate leafP384 = X509Certificate.parsePEM(File.readText(Runtime.arg(5)));
	X509Certificate rootEd = X509Certificate.parsePEM(File.readText(Runtime.arg(6)));
	X509Certificate leafEd = X509Certificate.parsePEM(File.readText(Runtime.arg(7)));
	X509Certificate rootRsa = X509Certificate.parsePEM(File.readText(Runtime.arg(8)));
	X509Certificate leafRsaPss = X509Certificate.parsePEM(File.readText(Runtime.arg(9)));
	i64 now = Clock.unixSeconds();

	bool posOk = X509Chain.verify(chainEc, [rootEc], X509Host.DNS("localhost"), now).isValid
		&& X509Chain.verify(chainEc, [rootEc], X509Host.DNS("api.btrc.test"), now).isValid
		&& X509Chain.verify(chainEc, [rootEc], X509Host.IP(Hex.decode("00000000000000000000ffff7f000001")), now).isValid
		&& !chainEc[0].isFor(X509Host.DNS("*.btrc.test"))
		&& X509Chain.verify(crossChain, [rootEc], X509Host.DNS("localhost"), now).isValid
		&& X509Chain.verify([leafP384], [rootP384], X509Host.DNS("localhost"), now).isValid
		&& X509Chain.verify([leafEd], [rootEd], X509Host.DNS("localhost"), now).isValid
		&& X509Chain.verify([leafRsaPss], [rootRsa], X509Host.DNS("localhost"), now).isValid;
	Console.print(posOk);

	// 3. Negative X.509: weak RSA-1024 rejected at parse, critical unknown ext, NameConstraints, intermediate EKU, clientAuth EKU, distrusted TRUSTED CERTIFICATE, pathLen
	bool weakRsaRejected = false;
	try {
		X509Certificate.parsePEM(File.readText(Runtime.arg(10)));
	} catch (InvalidKeyError e) {
		weakRsaRejected = true;
	}
	X509Certificate critLeaf = X509Certificate.parsePEM(File.readText(Runtime.arg(11)));
	X509Certificate ncCa = X509Certificate.parsePEM(File.readText(Runtime.arg(12)));
	X509Certificate ncOk = X509Certificate.parsePEM(File.readText(Runtime.arg(13)));
	X509Certificate ncBadDns = X509Certificate.parsePEM(File.readText(Runtime.arg(14)));
	X509Certificate ncBadIp = X509Certificate.parsePEM(File.readText(Runtime.arg(15)));
	X509Certificate cliInt = X509Certificate.parsePEM(File.readText(Runtime.arg(16)));
	X509Certificate srvUnderCliInt = X509Certificate.parsePEM(File.readText(Runtime.arg(17)));
	X509Certificate cliLeaf = X509Certificate.parsePEM(File.readText(Runtime.arg(18)));
	X509Certificate distrustedRoot = X509Certificate.parsePEM(File.readText(Runtime.arg(19)));
	Vector<X509Certificate> deepChain = X509Certificate.parsePEMBundle(File.readText(Runtime.arg(20)));

	bool neg1Ok = weakRsaRejected
		&& X509Chain.verify([critLeaf], [rootEc], X509Host.DNS("localhost"), now).status == X509VerifyStatus.CriticalExtensionUnsupported
		&& X509Chain.verify([ncOk, ncCa], [rootEc], X509Host.DNS("ok.btrc.test"), now).isValid
		&& X509Chain.verify([ncBadDns, ncCa], [rootEc], X509Host.DNS("blocked.btrc.test"), now).status == X509VerifyStatus.NameConstraintsViolation
		&& X509Chain.verify([ncBadIp, ncCa], [rootEc], X509Host.DNS("ok.btrc.test"), now).status == X509VerifyStatus.NameConstraintsViolation;
	bool neg2Ok = X509Chain.verify([srvUnderCliInt, cliInt], [rootEc], X509Host.DNS("localhost"), now, true, false).status == X509VerifyStatus.ExtendedKeyUsageViolation
		&& X509Chain.verify([cliLeaf, cliInt], [rootEc], null, now, false, true).isValid
		&& X509Chain.verify(chainEc, [rootEc], null, now, false, true).status == X509VerifyStatus.ExtendedKeyUsageViolation
		&& X509Chain.verify(chainEc, [distrustedRoot], X509Host.DNS("localhost"), now).status == X509VerifyStatus.ExtendedKeyUsageViolation
		&& X509Chain.verify(deepChain, [rootEc], X509Host.DNS("localhost"), now).status == X509VerifyStatus.PathLengthExceeded;
	Console.print(neg1Ok && neg2Ok);

	// 4. RSA-PSS params validation, RSA short-modulus/negative-salt safety, and non-contiguous CIDR mask rejection
	bool pssOmittedSha1Rejected = false;
	try {
		parseX509SignatureAlgorithm(ASN1.parseExact(Hex.decode("300d06092a864886f70d01010a3000")));
	} catch (FormatError e) {
		pssOmittedSha1Rejected = true;
	}
	bool badMaskRejected = false;
	try {
		X509NameConstraints.validateContiguousCIDRMask(Hex.decode("ff00ff00"));
	} catch (FormatError e) {
		badMaskRejected = true;
	}
	RSAPublicKey? rsaPub = leafRsaPss.publicKey.rsaKey;
	bool rsaEdgeOk = rsaPub != null && !RSA.verifyPSS(rsaPub, "m".toBytes(), MemoryRange.allocate<u8>(256), HashAlgorithm.SHA256, -2);
	Console.print(pssOmittedSha1Rejected && badMaskRejected && rsaEdgeOk);

	// 5. Round-2 P0/Critical fixes: wildcard/trailing-dot/per-tag NameConstraints, canonical DN injectivity,
	//    hasSANExtension no-CN-fallback, distrust overriding pinned leaf & duplicate root, SHA-1 root anchor vs SHA-1 peer, and ALL 123 macOS roots!
	X509Certificate ncMixCa = X509Certificate.parsePEM(File.readText(Runtime.arg(21)));
	X509Certificate ncMixOk = X509Certificate.parsePEM(File.readText(Runtime.arg(22)));
	X509Certificate ncMixWc = X509Certificate.parsePEM(File.readText(Runtime.arg(23)));
	X509Certificate ncMixDot = X509Certificate.parsePEM(File.readText(Runtime.arg(24)));
	X509Certificate ncMixEmail = X509Certificate.parsePEM(File.readText(Runtime.arg(25)));
	X509Certificate emailOnlyLeaf = X509Certificate.parsePEM(File.readText(Runtime.arg(26)));
	X509Certificate dnA = X509Certificate.parsePEM(File.readText(Runtime.arg(27)));
	X509Certificate dnB = X509Certificate.parsePEM(File.readText(Runtime.arg(28)));
	X509Certificate sha1Root = X509Certificate.parsePEM(File.readText(Runtime.arg(29)), true);
	X509Certificate sha1Child = X509Certificate.parsePEM(File.readText(Runtime.arg(30)));
	X509Certificate distrustedLeaf = X509Certificate.parsePEM(File.readText(Runtime.arg(31)));

	bool sha1PeerRejected = false;
	try {
		X509Certificate.parsePEM(File.readText(Runtime.arg(32)));
	} catch (FormatError e) {
		sha1PeerRejected = true;
	}
	bool r2NcOk = X509Chain.verify([ncMixOk, ncMixCa], [rootEc], X509Host.DNS("www.mit.edu"), now).isValid
		&& X509Chain.verify([ncMixWc, ncMixCa], [rootEc], X509Host.DNS("foo.mit.edu"), now).status == X509VerifyStatus.NameConstraintsViolation
		&& X509Chain.verify([ncMixDot, ncMixCa], [rootEc], X509Host.DNS("secret.mit.edu"), now).status == X509VerifyStatus.NameConstraintsViolation
		&& X509Chain.verify([ncMixEmail, ncMixCa], [rootEc], X509Host.DNS("www.mit.edu"), now).status == X509VerifyStatus.NameConstraintsViolation;
	bool r2DistrustAndDnOk = dnA.canonicalSubject != dnB.canonicalSubject
		&& emailOnlyLeaf.hasSANExtension && !emailOnlyLeaf.isFor(X509Host.DNS("localhost"))
		&& X509Chain.verify([chainEc[0]], [distrustedLeaf], X509Host.DNS("localhost"), now).status == X509VerifyStatus.ExtendedKeyUsageViolation
		&& X509Chain.verify(chainEc, [rootEc, distrustedRoot], X509Host.DNS("localhost"), now).status == X509VerifyStatus.ExtendedKeyUsageViolation
		&& X509Chain.verify(chainEc, [distrustedRoot, rootEc], X509Host.DNS("localhost"), now).status == X509VerifyStatus.ExtendedKeyUsageViolation
		&& X509Chain.verify([sha1Child], [sha1Root], X509Host.DNS("localhost"), now).isValid
		&& sha1PeerRejected && !sha1Root.publicKey.verifySignature(X509SignatureAlgorithm.UnsupportedLegacy, sha1Root.tbsRaw, sha1Root.signatureBytes);
	bool onMac = Runtime.arg(33) == "darwin";
	TrustStore macPem = onMac ? TrustStore.fromPEMFile("/etc/ssl/cert.pem") : TrustStore();
	TrustStore sys = TrustStore.system();
	ICertificateVerifier? appleVer = TrustStore.platformVerifier();
	bool appleRejectsSelfSigned = false;
	bool appleBadDerTyped = false;
	bool appleNULHostRejected = false;
	bool appleDateHonored = false;
	if (onMac && appleVer != null) {
		try {
			appleVer.verifyPeerChain(TrustAnchors.joined([rootEc.rawDER]), "localhost");
		} catch (TLSCertificateError e) {
			appleRejectsSelfSigned = true;
		}
		try {
			appleVer.verifyPeerChain(TrustAnchors.joined([Hex.decode("deadbeef")]), "localhost");
		} catch (TLSCertificateError e) {
			appleBadDerTyped = e.verifyStatus == X509VerifyStatus.MalformedCertificate;
		}
		try {
			appleVer.verifyPeerChain(TrustAnchors.joined([rootEc.rawDER]), string.fromBytes(Hex.decode("610062")));
		} catch (TLSCertificateError e) {
			appleNULHostRejected = e.verifyStatus == X509VerifyStatus.HostnameMismatch;
		}
		Vector<X509Certificate> macCerts = X509Certificate.parsePEMBundle(File.readText("/etc/ssl/cert.pem"), true);
		for mc in macCerts {
			if (mc.notBeforeUnix < now && now < mc.notAfterUnix && mc.signatureAlgorithm != X509SignatureAlgorithm.UnsupportedLegacy) {
				try {
					appleVer.verifyPeerChain(TrustAnchors.joined([mc.rawDER]), "", now, false, false);
					try {
						appleVer.verifyPeerChain(TrustAnchors.joined([mc.rawDER]), "", mc.notBeforeUnix - 86400, false, false);
					} catch (TLSCertificateError e) {
						appleDateHonored = true;
						break;
					}
				} catch (TLSCertificateError ignored) {}
			}
		}
	}
	// Redundant trailing SHA-1 self-signed root tolerated by TrustStore.verifyPeerChain, while SHA-1 leaf stays rejected!
	TrustStore tsSha1 = TrustStore();
	tsSha1.addRootDER(sha1Root.rawDER);
	X509Certificate okTrailingSha1 = tsSha1.verifyPeerChain([sha1Child.rawDER, sha1Root.rawDER], "localhost", now);
	bool trailingSha1Ok = okTrailingSha1.isFor(X509Host.DNS("localhost"));
	Vector<PEMBlock> badSha1Blks = ASN1.decodePEMBlocks(File.readText(Runtime.arg(32)));
	bool sha1LeafTsRejected = false;
	try {
		tsSha1.verifyPeerChain([badSha1Blks[0].der], "localhost", now);
	} catch (TLSCertificateError e) {
		sha1LeafTsRejected = true;
	}
	bool macRootsOk = macPem.length == 123 && sys.length >= 123 && appleVer != null
		&& appleRejectsSelfSigned && appleBadDerTyped && appleNULHostRejected && appleDateHonored;
	bool linuxRootsOk = sys.length > 0 && (appleVer == null) == (PlatformInfo.current().target != TargetOS.Windows);
	Console.print(r2NcOk && r2DistrustAndDnOk && (onMac ? macRootsOk : linuxRootsOk) && trailingSha1Ok && sha1LeafTsRejected);
}
""",
            args=[
                str(p["root_ec"]), str(p["leaf_ec_chain"]), str(p["cross_chain"]),
                str(p["root_p384"]), str(p["leaf_p384"]),
                str(p["root_ed"]), str(p["leaf_ed"]),
                str(p["root_rsa"]), str(p["leaf_rsa_pss"]),
                str(p["weak_rsa"]), str(p["crit_leaf"]),
                str(p["nc_ca"]), str(p["nc_ok_leaf"]), str(p["nc_bad_dns_leaf"]), str(p["nc_bad_ip_leaf"]),
                str(p["cli_int"]), str(p["srv_under_cli_int"]), str(p["cli_leaf"]),
                str(p["distrusted_root"]), str(p["deep_chain"]),
                str(p["nc_mixed_ca"]), str(p["nc_mix_ok"]), str(p["nc_mix_wc"]), str(p["nc_mix_dot"]), str(p["nc_mix_email"]),
                str(p["email_only_leaf"]), str(p["dn_a"]), str(p["dn_b"]),
                str(p["sha1_root"]), str(p["sha1_child"]), str(p["distrusted_leaf"]), str(p["sha1_bad_leaf"]), sys.platform,
            ],
        )
        self.assertEqual(lines, ["true"] * 5)

        # 6. TrustStore.system() fail-closed on invalid SSL_CERT_FILE + SSL_CERT_DIR loading!
        env_bad = dict(os.environ)
        env_bad["SSL_CERT_FILE"] = str(Path(self._tmp.name) / "does_not_exist.pem")
        env_bad.pop("CURL_CA_BUNDLE", None)
        env_dir = dict(os.environ)
        env_dir.pop("CURL_CA_BUNDLE", None)
        env_dir.pop("SSL_CERT_FILE", None)
        env_dir["NIX_SSL_CERT_FILE"] = "/no-cert-file.crt"
        env_dir["SSL_CERT_DIR"] = str(p["cert_dir"])

        ts_code = """
import Library.Net.TrustStore;
void main() {
	try {
		TrustStore s = TrustStore.system();
		Console.print(f"LOADED:{s.length}");
	} catch (PlatformError e) {
		Console.print("FAIL_CLOSED");
	}
}
"""
        self.assertEqual(self._run(["Library.Core", "Library.System", "Library.Net"], ts_code, env=env_bad), ["FAIL_CLOSED"])
        self.assertEqual(self._run(["Library.Core", "Library.System", "Library.Net"], ts_code, env=env_dir), ["LOADED:2"])


    def test_directory_name_constraints_and_distrusted_certificates(self):
        """Checks RFC 5280 directoryName constraints on every certificate below the constrained CA, and distrust at each chain position."""
        ossl = _find_openssl3()
        self.assertIsNotNone(ossl)
        pki = _generate_directory_name_pki(ossl, Path(self._tmp.name) / "directory_pki")
        lines = self._run(
            ["Library.Core", "Library.Crypto", "Library.System", "Library.Net"],
            r"""
import Library.Core.Memory.Runtime;
import Library.Crypto.{X509Certificate, X509Chain, X509Key, X509Name};
import Library.Net.{TLSKeySchedule, TrustStore};
import Library.Core.Time.Clock;
import Library.System.File;

X509Certificate load(string name) {
	return X509Certificate.parsePEM(File.readText(f"{Runtime.arg(1)}/{name}.pem"));
}

string statusOf(Vector<string> names) {
	Vector<X509Certificate> chain = Vector<X509Certificate>();
	for name in names {
		chain.push(load(name));
	}
	X509VerifyStatus status = X509Chain.verify(chain, [load("root")], X509Host.DNS("localhost"), Clock.unixSeconds()).status;
	return status == X509VerifyStatus.Valid ? "valid" : (status == X509VerifyStatus.NameConstraintsViolation ? "constraint" : "other");
}

string trustOf(Vector<string> distrusted, bool distrustFirst) {
	TrustStore store = TrustStore();
	if (!distrustFirst) {
		store.addRoot(load("root"));
	}
	store.addDistrustedDER("not a certificate".toBytes());
	for name in distrusted {
		store.addDistrustedDER(load(name).rawDER);
	}
	if (distrustFirst) {
		store.addRoot(load("root"));
	}
	try {
		store.verifyPeerChain([load("ok").rawDER, load("ca").rawDER], "localhost");
		return "trusted";
	} catch (TLSCertificateError e) {
		return e.verifyStatus == X509VerifyStatus.ExtendedKeyUsageViolation ? "distrusted" : "other";
	}
}

void main() {
	for name in ["ok", "ok_san", "ok_empty", "bad_value_prefix", "bad_parent", "bad_excluded", "bad_san"] {
		Console.print(f"{name}={statusOf([name, "ca"])}");
	}
	Console.print(f"under_ok_sub_ca={statusOf(["under_ok_sub_ca", "ok_sub_ca", "ca"])}");
	Console.print(f"under_bad_sub_ca={statusOf(["under_bad_sub_ca", "bad_sub_ca", "ca"])}");
	Console.print(f"none={trustOf(Vector<string>(), false)}");
	for name in ["ok", "ca", "root"] {
		Console.print(f"{name}={trustOf([name], false)},{trustOf([name], true)}");
	}
	// Universal distrust (`distrust()` / OID_EKU_ANY) must still reject when both serverAuth and clientAuth are false.
	X509Certificate leaf = load("ok");
	X509Certificate ca = load("ca");
	X509Certificate root = load("root");
	X509Certificate badRoot = load("root");
	badRoot.distrust();
	X509Certificate badLeaf = load("ok");
	badLeaf.distrust();
	i64 now = Clock.unixSeconds();
	bool noPurposeDistrust = X509Chain.verify([leaf, ca], [badRoot], null, now, false, false).status == X509VerifyStatus.ExtendedKeyUsageViolation
		&& X509Chain.verify([leaf], [badLeaf], null, now, false, false).status == X509VerifyStatus.ExtendedKeyUsageViolation;
	// IP literals and wildcarded IP literals must never match X509Host.DNS.
	bool noIpAsDns = !leaf.isFor(X509Host.DNS("192.168.1.1")) && !leaf.isFor(X509Host.DNS("::1"));
	Console.print(f"hardened={noPurposeDistrust && noIpAsDns}");
}
""",
            args=[str(Path(self._tmp.name) / "directory_pki")],
        )
        self.assertEqual(sorted(pki), sorted(f.stem for f in (Path(self._tmp.name) / "directory_pki").glob("*.pem")))
        self.assertEqual(lines, [
            "ok=valid", "ok_san=valid", "ok_empty=valid",
            "bad_value_prefix=constraint", "bad_parent=constraint", "bad_excluded=constraint", "bad_san=constraint",
            "under_ok_sub_ca=valid", "under_bad_sub_ca=constraint",
            "none=trusted", "ok=distrusted,distrusted", "ca=distrusted,distrusted", "root=distrusted,distrusted",
            "hardened=true",
        ])

    def test_every_kind_of_name_that_a_program_asks_for_is_kept(self) -> None:
        names = Path(self._tmp.name) / "names"
        names.mkdir()
        _run_ossl(_find_openssl3(), names, "req", "-x509", "-newkey", "ec", "-pkeyopt", "ec_paramgen_curve:P-256", "-nodes", "-keyout", "key.pem", "-out", "cert.pem",
                  "-subj", "/CN=names", "-addext", "subjectAltName=email:one@example.com,URI:spiffe://example.com/server,DNS:localhost,email:two@example.com,RID:1.2.3")
        lines = self._run(["Library.Core", "Library.Crypto", "Library.System"], """import Library.Core.Memory.Runtime;
import Library.Crypto.X509Certificate;
import Library.System.File;

void main() {
	X509Certificate certificate = X509Certificate.parsePEM(File.readText(Runtime.arg(1)));
	for texts in [certificate.sanDNSNames, certificate.sanMailAddresses, certificate.sanURIs] {
		for text in texts {
			Console.print(text);
		}
	}
	for tag in certificate.sanTags {
		Console.print(tag);
	}
}
""", args=[str(names / "cert.pem")])
        self.assertEqual(lines, ["localhost", "one@example.com", "two@example.com", "spiffe://example.com/server", "129", "134", "130", "136"])

    def test_what_was_checked_keeps_bytes_of_its_own(self) -> None:
        """Nobody changes a certificate, an identity or a key by using the memory again that they were read from."""
        own = Path(self._tmp.name) / "own"
        own.mkdir()
        _run_ossl(_find_openssl3(), own, "req", "-x509", "-newkey", "ed25519", "-nodes", "-keyout", "key.pem", "-out", "cert.pem", "-subj", "/CN=own")
        lines = self._run(["Library.Core", "Library.Crypto", "Library.System"], """import Library.Core.Bytes.Hex;
import Library.Core.Memory.Runtime;
import Library.Crypto.{ASN1, X509Certificate, X509Identity, X509Key};
import Library.System.File;

/// Uses the memory again that something was read from, and says whether that has changed the key or the signature.
bool isWhole(MemoryRange<u8> read, X509Certificate certificate, X509PrivateKey key) {
	string signature = Hex.encode(certificate.signatureBytes);
	read.fill(0x41);
	bool counts = certificate.publicKey.verifySignature(certificate.signatureAlgorithm, certificate.tbsRaw, certificate.signatureBytes);
	return key.belongsTo(certificate.publicKey) && Hex.encode(certificate.signatureBytes) == signature && counts;
}

void main() {
	const MemoryRange<u8> der = ASN1.decodePEMBlocks(File.readText(Runtime.arg(1)))[0].der;
	MemoryRange<u8> text = File.readBytes(Runtime.arg(2));
	X509PrivateKey key = X509PrivateKey.parsePEM(text);
	text.wipe();
	MemoryRange<u8> read = der.clone();
	Console.print(f"parseDER: {isWhole(read, X509Certificate.parseDER(read), key)}");
	read = der.clone();
	Console.print(f"parseTrustedDER: {isWhole(read, X509Certificate.parseTrustedDER(read), key)}");
	read = der.clone();
	Vector<const MemoryRange<u8>> chain = [read];
	X509Identity identity = X509Identity(chain, key);
	chain.clear();
	read.fill(0x41);
	Console.print(f"X509Identity: {isWhole(read, X509Certificate.parseDER(identity.chainDER[0]), key)}");
}
""", args=[str(own / "cert.pem"), str(own / "key.pem")])
        self.assertEqual(lines, ["parseDER: true", "parseTrustedDER: true", "X509Identity: true"])

    def test_nobody_changes_what_was_checked(self) -> None:
        """A certificate, an identity and a key belong to whoever has them, but a name that is added afterwards was never checked."""
        for change, said in (("key.n.wipe();", "'wipe' isn't exported"), ("certificate.isCA = true;", "'isCA' is private"),
                             ('certificate.sanDNSNames[0] = "other.test";', "a 'const MemoryRange<string>' refuses that"),
                             ('certificate.sanDNSNames.push("other.test");', "no member 'push'"),
                             ("certificate.sanDNSNames = Vector<string>().memoryRange();", "'sanDNSNames' is private"),
                             ("identity.chainDER[0] = certificate.rawDER;", "a 'const MemoryRange<const MemoryRange<u8>>' refuses that")):
            with self.subTest(change=change), self.assertRaisesRegex(AssertionError, f"Main.btrc:4:.*{re.escape(said)}"):
                self._run(["Library.Core", "Library.Crypto"], f"""import Library.Crypto.{{RSA, X509Certificate, X509Identity}};

void change(RSAPublicKey key, X509Certificate certificate, X509Identity identity) {{
	{change}
}}

void main() {{}}
""")


if __name__ == "__main__":
    unittest.main()
