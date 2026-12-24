"""Published vectors for `Library.Crypto`, the rule that secrets decide no branch, and SecureChannel's handshake.

Every vector is written out here with its source. From the repository root:
    nix develop -c env PYTHONPATH=.:tests:engine/python python3 -B -m unittest tests.test_crypto_vectors
"""

from __future__ import annotations

import hashlib
import os
import random
import re
import shutil
import subprocess
import unittest
from pathlib import Path

from btrc.build import build
from test_stdlib_crypto_scripting import _SharedStoreTestCase

CRYPTO = ["Library.Core", "Library.Crypto"]

# RFC 4231, section 4, cases 1 to 4, 6 and 7: key, data, then HMAC with SHA-256, SHA-384 and SHA-512. Case 5 only truncates.
HMAC_RFC4231 = [
    ("0b" * 20, b"Hi There".hex(),
     "b0344c61d8db38535ca8afceaf0bf12b881dc200c9833da726e9376c2e32cff7",
     "afd03944d84895626b0825f4ab46907f15f9dadbe4101ec682aa034c7cebc59cfaea9ea9076ede7f4af152e8b2fa9cb6",
     "87aa7cdea5ef619d4ff0b4241a1d6cb02379f4e2ce4ec2787ad0b30545e17cdedaa833b7d6b8a702038b274eaea3f4e4be9d914eeb61f1702e696c203a126854"),
    (b"Jefe".hex(), b"what do ya want for nothing?".hex(),
     "5bdcc146bf60754e6a042426089575c75a003f089d2739839dec58b964ec3843",
     "af45d2e376484031617f78d2b58a6b1b9c7ef464f5a01b47e42ec3736322445e8e2240ca5e69e2c78b3239ecfab21649",
     "164b7a7bfcf819e2e395fbe73b56e0a387bd64222e831fd610270cd7ea2505549758bf75c05a994a6d034f65f8f0e6fdcaeab1a34d4a6b4b636e070a38bce737"),
    ("aa" * 20, "dd" * 50,
     "773ea91e36800e46854db8ebd09181a72959098b3ef8c122d9635514ced565fe",
     "88062608d3e6ad8a0aa2ace014c8a86f0aa635d947ac9febe83ef4e55966144b2a5ab39dc13814b94e3ab6e101a34f27",
     "fa73b0089d56a284efb0f0756c890be9b1b5dbdd8ee81a3655f83e33b2279d39bf3e848279a722c806b485a47e67c807b946a337bee8942674278859e13292fb"),
    (bytes(range(1, 26)).hex(), "cd" * 50,
     "82558a389a443c0ea4cc819899f2083a85f0faa3e578f8077a2e3ff46729665b",
     "3e8a69b7783c25851933ab6290af6ca77a9981480850009cc5577c6e1f573b4e6801dd23c4a7d679ccf8a386c674cffb",
     "b0ba465637458c6990e5a8c5f61d4af7e576d97ff94b872de76f8050361ee3dba91ca5c11aa25eb4d679275cc5788063a5f19741120c4f2de2adebeb10a298dd"),
    ("aa" * 131, b"Test Using Larger Than Block-Size Key - Hash Key First".hex(),
     "60e431591ee0b67f0d8a26aacbf5b77f8e0bc6213728c5140546040f0ee37f54",
     "4ece084485813e9088d2c63a041bc5b44f9ef1012a2b588f3cd11f05033ac4c60c2ef6ab4030fe8296248df163f44952",
     "80b24263c7c1a3ebb71493c1dd7be8b49b46d1f41b4aeec1121b013783f8f3526b56d037e05f2598bd0fd2215d6a1e5295e64f73f63f0aec8b915a985d786598"),
    ("aa" * 131, (b"This is a test using a larger than block-size key and a larger than block-size data. "
                  b"The key needs to be hashed before being used by the HMAC algorithm.").hex(),
     "9b09ffa71b942fcb27635fbcd5b0e944bfdc63644f0713938a7f51535c3a35e2",
     "6617178e941f020d351e2f254e8fd32c602420feb0b8fb9adccebb82461e99c5a678cc31e799176d3860e6110c46523e",
     "e37b6a775dc87dbaa4dfa9f96e5e3ffddebd71f8867289865df5a32d20cdc944b6022cac3c4982b10d5eeb55c3e4de15134676fb6de0446065c97440fa8c6a58"),
]

# Wycheproof rsa_pss_2048_sha256_mgf1_32_test.json, tcId 1, 3 and 4: one 2048-bit key, e = 65537, a 32-byte salt.
PSS_N = (
    "a2b451a07d0aa5f96e455671513550514a8a5b462ebef717094fa1fee82224e637f9746d3f7cafd31878d80325b6ef5a1700f65903b469429e89d6eac8845097"
    "b5ab393189db92512ed8a7711a1253facd20f79c15e8247f3d3e42e46e48c98e254a2fe9765313a03eff8f17e1a029397a1fa26a8dce26f490ed81299615d981"
    "4c22da610428e09c7d9658594266f5c021d0fceca08d945a12be82de4d1ece6b4c03145b5d3495d4ed5411eb878daf05fd7afc3e09ada0f1126422f590975a19"
    "69816f48698bcbba1b4d9cae79d460d8f9f85e7975005d9bc22c4e5ac0f7c1a45d12569a62807d3b9a02e5a530e773066f453d1f5b4c2e9cf7820283f742b9d5")
PSS_WYCHEPROOF = [
    ("", "4f01e0c12b08625ecac89a69231906edf826380f37c959a96690d046316d68ffce9d5c471694fcebfc6b45534864689256e4fc81c78e583f675d0c94b4496474"
         "51e81beff01a11a516d5e5ce3f1a910437cb8a3a5096b19fb15f4524a35b23d89cdba12cf5b71aac1047b28c562df7c5542c34ce23a182cf7e0e231934b17294"
         "799d44877a1d68ef1b8f073619b7618e6b7c22db20030d98cf591ffc3d4da5f58613ecd5ecfc3b40a1d02f40891ca43695cd4c088b05a8054c89c595a47e2748"
         "16f35384226f74459ee63e25a1bfc03c360490552ec38343f8ace502f065303b00bc0ec320711b211fde92e57feb9013c3609342495ec0d7cabdec21e54acc38"),
    ("54657374",
     "401eb03cdb47ca88033e3030f6bdecbac8f5c8fc1dd6a13d23d379ed9a2b309891d13d74fea9d21d159b9e6d8f37efa2489962e24555f56dd434ff1d31ce4f9f"
     "5abd3f22cbea8b691d6a11e44efb83e2bca155e6a164325e0fde2a8865afd5c9f51161a9d615f62af7ec2e31b3e5ab649c164490d31d88cfae35b84aea792569"
     "0f929a144b6d2f48e8fb894a52deecd1b9a6496990c4ecf1588699a42cacd10c53af350514e4291ea9a058e77f101e32c1c0cefa61d945f7bc931f8bd19e7ba3"
     "169358a60e5a8b0123bc3199b9fdcafe8e519c41ba675491a27b85e44ef2d77277c10fe107293c8290186913bc9a99b640d8da041b64f31eab1d35920985f4a5"),
    ("313233343030",
     "68caf07e71ee654ffabf07d342fc4059deb4f7e5970746c423b1e8f668d5332275cc35eb61270aebd27855b1e80d59def47fe8882867fd33c2308c91976baa0b"
     "1df952caa78db4828ab81e79949bf145cbdfd1c4987ed036f81e8442081016f20fa4b587574884ca6f6045959ce3501ae7c02b1902ec1d241ef28dee356c0d30"
     "d28a950f1fbc683ee7d9aad26b048c13426fe3975d5638afeb5b9c1a99d162d3a5810e8b074d7a2eae2be52b577151f76e1f734b0a956ef4f22be64dc20a81ad"
     "1316e4f79dff5fc41fc08a20bc612283a88415d41595bfea66d59de7ac12e230f72244ad9905aef0ead3fa41ed70bf4218863d5f041292f2d14ce0a7271c6d36"),
]

# The 1024-bit key of RSA Laboratories' PKCS #1 v2.1 PSS vectors (pss-vect.txt, example 1): n, p, q, dP, dQ, qInv, with e = 65537.
RSA_N = int(
    "a56e4a0e701017589a5187dc7ea841d156f2ec0e36ad52a44dfeb1e61f7ad991d8c51056ffedb162b4c0f283a12a88a394dff526ab7291cbb307ceabfce0b1df"
    "d5cd9508096d5b2b8b6df5d671ef6377c0921cb23c270a70e2598e6ff89d19f105acc2d3f0cb35f29280e1386b6f64c4ef22e1e1f20d0ce8cffb2249bd9a2137", 16)
RSA_P = int("e7e8942720a877517273a356053ea2a1bc0c94aa72d55c6e86296b2dfc967948c0a72cbccca7eacb35706e09a1df55a1535bd9b3cc34160b3b6dcd3eda8e6443", 16)
RSA_Q = int("b69dca1cf7d4d7ec81e75b90fcca874abcde123fd2700180aa90479b6e48de8d67ed24f9f19d85ba275874f542cd20dc723e6963364a1f9425452b269a6799fd", 16)
RSA_DP = int("28fa13938655be1f8a159cbaca5a72ea190c30089e19cd274a556f36c4f6e19f554b34c077790427bbdd8dd3ede2448328f385d81b30e8e43b2fffa027861979", 16)
RSA_DQ = int("1a8b38f398fa712049898d7fb79ee0a77668791299cdfa09efc0e507acb21ed74301ef5bfd48be455eaeb6e1678255827580a8e4e8e14151d1510a82a3f2e729", 16)
RSA_QINV = int("27156aba4126d24a81f3a528cbfb27f56886f840a9f6e86e17a44b94fe9319584b8e22fdde1e5a2e3bd8aa5ba8d8584194eb2190acf832b847f13a3d24a79f4d", 16)

# ed25519-speccheck (Chalkias, Garillot and Nikolaenko, "Taming the many EdDSAs"), cases 0 to 11: message, key, signature, and whether it
# may verify. 0 and 1 have a small-order key, 2 a small-order R; 3 mixes orders but satisfies the equation; 4 and 5 satisfy it only
# times the cofactor; 6 and 7 have S >= L; 8 and 9 have a small-order R and 10 and 11 a small-order key, in a second spelling.
SPECCHECK = [
    ("8c93255d71dcab10e8f379c26200f3c7bd5f09d9bc3068d3ef4edeb4853022b6", "c7176a703d4dd84fba3c0b760d10670f2a2053fa2c39ccc64ec7fd7792ac03fa",
     "c7176a703d4dd84fba3c0b760d10670f2a2053fa2c39ccc64ec7fd7792ac037a0000000000000000000000000000000000000000000000000000000000000000", False),
    ("9bd9f44f4dcc75bd531b56b2cd280b0bb38fc1cd6d1230e14861d861de092e79", "c7176a703d4dd84fba3c0b760d10670f2a2053fa2c39ccc64ec7fd7792ac03fa",
     "f7badec5b8abeaf699583992219b7b223f1df3fbbea919844e3f7c554a43dd43a5bb704786be79fc476f91d3f3f89b03984d8068dcf1bb7dfc6637b45450ac04", False),
    ("aebf3f2601a0c8c5d39cc7d8911642f740b78168218da8471772b35f9d35b9ab", "f7badec5b8abeaf699583992219b7b223f1df3fbbea919844e3f7c554a43dd43",
     "c7176a703d4dd84fba3c0b760d10670f2a2053fa2c39ccc64ec7fd7792ac03fa8c4bd45aecaca5b24fb97bc10ac27ac8751a7dfe1baff8b953ec9f5833ca260e", False),
    ("9bd9f44f4dcc75bd531b56b2cd280b0bb38fc1cd6d1230e14861d861de092e79", "cdb267ce40c5cd45306fa5d2f29731459387dbf9eb933b7bd5aed9a765b88d4d",
     "9046a64750444938de19f227bb80485e92b83fdb4b6506c160484c016cc1852f87909e14428a7a1d62e9f22f3d3ad7802db02eb2e688b6c52fcd6648a98bd009", True),
    ("e47d62c63f830dc7a6851a0b1f33ae4bb2f507fb6cffec4011eaccd55b53f56c", "cdb267ce40c5cd45306fa5d2f29731459387dbf9eb933b7bd5aed9a765b88d4d",
     "160a1cb0dc9c0258cd0a7d23e94d8fa878bcb1925f2c64246b2dee1796bed5125ec6bc982a269b723e0668e540911a9a6a58921d6925e434ab10aa7940551a09", False),
    ("e47d62c63f830dc7a6851a0b1f33ae4bb2f507fb6cffec4011eaccd55b53f56c", "cdb267ce40c5cd45306fa5d2f29731459387dbf9eb933b7bd5aed9a765b88d4d",
     "21122a84e0b5fca4052f5b1235c80a537878b38f3142356b2c2384ebad4668b7e40bc836dac0f71076f9abe3a53f9c03c1ceeeddb658d0030494ace586687405", False),
    ("85e241a07d148b41e47d62c63f830dc7a6851a0b1f33ae4bb2f507fb6cffec40", "442aad9f089ad9e14647b1ef9099a1ff4798d78589e66f28eca69c11f582a623",
     "e96f66be976d82e60150baecff9906684aebb1ef181f67a7189ac78ea23b6c0e547f7690a0e2ddcd04d87dbc3490dc19b3b3052f7ff0538cb68afb369ba3a514", False),
    ("85e241a07d148b41e47d62c63f830dc7a6851a0b1f33ae4bb2f507fb6cffec40", "442aad9f089ad9e14647b1ef9099a1ff4798d78589e66f28eca69c11f582a623",
     "8ce5b96c8f26d0ab6c47958c9e68b937104cd36e13c33566acd2fe8d38aa19427e71f98a473474f2f13f06f97c20d58cc3f54b8bd0d272f42b695dd7e89a8c22", False),
    ("9bedc267423725d473888631ebf45988bad3db83851ee85c85e241a07d148b41", "f7badec5b8abeaf699583992219b7b223f1df3fbbea919844e3f7c554a43dd43",
     "ecffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffff03be9678ac102edcd92b0210bb34d7428d12ffc5df5f37e359941266a4e35f0f", False),
    ("9bedc267423725d473888631ebf45988bad3db83851ee85c85e241a07d148b41", "f7badec5b8abeaf699583992219b7b223f1df3fbbea919844e3f7c554a43dd43",
     "ecffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffca8c5b64cd208982aa38d4936621a4775aa233aa0505711d8fdcfdaa943d4908", False),
    ("e96b7021eb39c1a163b6da4e3093dcd3f21387da4cc4572be588fafae23c155b", "ecffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffff",
     "a9d55260f765261eb9b84e106f665e00b867287a761990d7135963ee0a7d59dca5bb704786be79fc476f91d3f3f89b03984d8068dcf1bb7dfc6637b45450ac04", False),
    ("39a591f5321bbe07fd5a23dc2f39d025d74526615746727ceefd6e82ae65c06f", "ecffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffff",
     "a9d55260f765261eb9b84e106f665e00b867287a761990d7135963ee0a7d59dca5bb704786be79fc476f91d3f3f89b03984d8068dcf1bb7dfc6637b45450ac04", False),
]

# Every encoding of a point whose order divides 8, without the sign bit: 0, 1, the two of order 8, then p - 1, p and p + 1.
SMALL_ORDER = [
    "0000000000000000000000000000000000000000000000000000000000000000",
    "0100000000000000000000000000000000000000000000000000000000000000",
    "26e8958fc2b227b045c3f489f2ef98f0d5dfac05d3c63339b13802886d53fc05",
    "c7176a703d4dd84fba3c0b760d10670f2a2053fa2c39ccc64ec7fd7792ac037a",
    "ecffffffffffffffffffffffffffffffffffffffffffffffffffffffffffff7f",
    "edffffffffffffffffffffffffffffffffffffffffffffffffffffffffffff7f",
    "eeffffffffffffffffffffffffffffffffffffffffffffffffffffffffffff7f",
]

# Wycheproof ed25519_test.json, one key: R of 0 or 1 with S of 0, 1, L - 1 and L (tcId 10 to 13, 15 to 18), "R==0" (60), and the valid
# signature's S plus L, 2L, 2^253 and 2^255 (63, 64, 67, 69). None may verify.
WYCHEPROOF_ED25519_KEY = "7d4d0e7f6153a69b6242b522abbee685fda4420f8834b108c3bdae369ef549fa"
WYCHEPROOF_ED25519 = [("3f", r + s) for r in SMALL_ORDER[:2] for s in (
    "00" * 32, "01" + "00" * 31,
    "ecd3f55c1a631258d69cf7a2def9de1400000000000000000000000000000010",
    "edd3f55c1a631258d69cf7a2def9de1400000000000000000000000000000010",
)] + [
    ("313233343030", "00" * 32 + "e0b8e7770d51c7a36375d006c5bffd6af43ff54aaf47e4330dc118c71d61ec02"),
] + [("54657374", "7c38e026f29e14aabd059a0f2db8b0cd783040609a8be684db12f82a27774ab0" + s) for s in (
    "67654bce3832c2d76f8f6f5dafc08d9339d4eef676573336a5c51eb6f946b31d",
    "5439412b5395d42f462c67008eba6ca839d4eef676573336a5c51eb6f946b32d",
    "7a9155711ecfaf7f99f277bad0c6ae7e39d4eef676573336a5c51eb6f946b32d",
    "7a9155711ecfaf7f99f277bad0c6ae7e39d4eef676573336a5c51eb6f946b38d",
)]

# Wycheproof x25519_test.json: public keys of low order (tcId 32, 33, 63 to 68, 74, 75 and 81), each with a private key from the file.
X25519_LOW_ORDER = [
    ("00" * 32, "88227494038f2bb811d47805bcdf04a2ac585ada7f2f23389bfd4658f9ddd45e"),
    ("01" + "00" * 31, "48232e8972b61c7e61930eb9450b5070eae1c670475685541f0476217e48184f"),
    ("e0eb7a7c3b41b8ae1656e3faf19fc46ada098deb9c32b1fd866205165f49b800", "e0f978dfcd3a8f1a5093418de54136a584c20b7b349afdf6c0520886f95b1272"),
    ("5f9c95bca3508c24b1d0b1559c83ef5b04445cc4581c8e86d8224eddd09f1157", "387355d995616090503aafad49da01fb3dc3eda962704eaee6b86f9e20c92579"),
    ("ec" + "ff" * 30 + "7f", "c8fe0df92ae68a03023fc0c9adb9557d31be7feed0d3ab36c558143daf4dbb40"),
    ("e0eb7a7c3b41b8ae1656e3faf19fc46ada098deb9c32b1fd866205165f49b880", "c8d74acde5934e64b9895d5ff7afbffd7f704f7dfccff7ac28fa62a1e6410347"),
    ("5f9c95bca3508c24b1d0b1559c83ef5b04445cc4581c8e86d8224eddd09f11d7", "b85649d5120e01e8ccaf7b2fb8d81b62e8ad6f3d5c0553fdde1906cb9d79c050"),
    ("ec" + "ff" * 31, "2064b2f4c9dc97ec7cf58932fdfa3265ba6ea4d11f0259b8efc8afb35db88c48"),
    ("ed" + "ff" * 30 + "7f", "786a33a4f7af297a20e7642925932bf509e7070fa1bc36986af1eb13f4f50b55"),
    ("ee" + "ff" * 30 + "7f", "786a33a4f7af297a20e7642925932bf509e7070fa1bc36986af1eb13f4f50b55"),
    ("ed" + "ff" * 31, "786a33a4f7af297a20e7642925932bf509e7070fa1bc36986af1eb13f4f50b55"),
]
# The same file's non-canonical keys that give a usable secret (tcId 87, 90, 91 and 99): RFC 7748 reduces them and ignores the top bit.
X25519_NON_CANONICAL = [
    ("ef" + "ff" * 30 + "7f", "0016b62af5cabde8c40938ebf2108e05d27fa0533ed85d70015ad4ad39762d54",
     "b4d10e832714972f96bd3382e4d082a21a8333a16315b3ffb536061d2482360d"),
    ("ff" * 31 + "7f", "98c2b08cbac14e15953154e3b558d42bb1268a365b0ef2f22725129d8ac5cb7f",
     "9c034fcd8d3bf69964958c0105161fcb5d1ea5b8f8abb371491e42a7684c2322"),
    ("02" + "00" * 30 + "80", "c0697b6f05e0f3433b44ea352f20508eb0623098a7770853af5ca09727340c4e",
     "ed18b06da512cab63f22d2d51d77d99facd3c4502e4abf4e97b094c20a9ddf10"),
    ("ff" * 32, "c85f08e60c845f82099141a66dc4583d2b1040462c544d33d0453b20b1a6377e",
     "e9db74bc88d0d9bf046ddd13f943bccbe6dbb47d49323f8dfeedc4a694991a3c"),
]

# RFC 5903, section 8.1: the private keys i and r, their public points, and the shared secret's x.
ECDH_I, ECDH_R = "c88f01f510d9ac3f70a292daa2316de544e9aab8afe84049c62a9c57862d1433", "c6ef9c5d78ae012a011164acb397ce2088685d8f06bf9be0b283ab46476bee53"
ECDH_GI = "04dad0b65394221cf9b051e1feca5787d098dfe637fc90b9ef945d0c37725811805271a0461cdb8252d61f1c456fa3e59ab1f45b33accf5f58389e0577b8990bb3"
ECDH_GR = "04d12dfb5289c8d4f81208b70270398c342296970a0bccb74c736fc7554494bf6356fbf3ca366cc23e8157854c13c58d6aac23f046ada30f8353e74f33039872ab"
ECDH_SHARED = "d6840f6b42f6edafd13116e0e12565202fef8e9ece7dce03812464d04b9442de"

# The base point of P-384 (SEC 2), as a peer's key.
P384_G = (
    "04aa87ca22be8b05378eb1c71ef320ad746e1d3b628ba79b9859f741e082542a385502f25dbf55296c3a545e3872760ab7"
    "3617de4a96262c6f5d9e98bf9292dc29f8f41dbd289a147ce9da3113b5f0b8c00a60b1ce1d7e819d7a431d7c90ea0e5f")

# Frames that libsodium 1.0.22's crypto_secretstream_xchacha20poly1305_push makes for the key 00..1f and the header 40..57: message,
# additional data, tag (0 message, 1 push, 2 rekey, 3 final), frame.
SECRETSTREAM_LIBSODIUM = [
    ("", "", 0, "0dff2db0dcccf8b9cea79016f3d4ae8e52"),
    (b"first-party".hex(), "", 0, "296d379956219b8fb33877456333ce376c1ac51c4e870a8ab6e5f7cc"),
    (bytes(range(64)).hex(), "", 0,
     "1ea93c39fd9b133f010efb40da3d2a9a7014d275b907cfd18a1b7b54953f04cfe58ef934824a658a624fcb44f1cadf43d38d9db77dc9ba99767f7aa5870be3bd"
     "6fc0d977c9465656a207ed19623e489508"),
    (b"rekey after this".hex(), "", 2, "58d89f0e4326d1f8b89104f1f2dfde6d15c30bfb84b04336483158186456d7b5f7"),
    (b"with data".hex(), b"header bytes".hex(), 1, "26b508a9d927bf20e35bd0e19160115e7799171d23da37cc569e"),
    (b"last".hex(), "", 3, "8870fb4c24c9a591fd5147474ab460eb62588ae10e"),
]


def pss_signature(message: bytes, salt: bytes, d: int) -> str:
    """RSASSA-PSS with SHA-256 for the 1024-bit key, by RFC 8017's own steps in Python integers."""
    em_len, h = 128, hashlib.sha256(bytes(8) + hashlib.sha256(message).digest() + salt).digest()
    mask = b"".join(hashlib.sha256(h + i.to_bytes(4, "big")).digest() for i in range(4))
    db = bytes(em_len - len(salt) - 32 - 2) + b"\x01" + salt
    masked = bytearray(a ^ b for a, b in zip(db, mask))
    masked[0] &= 0x7F
    return pow(int.from_bytes(bytes(masked) + h + b"\xbc", "big"), d, RSA_N).to_bytes(em_len, "big").hex()


class TestPublishedVectors(_SharedStoreTestCase):
    def test_hmac_rfc4231(self):
        calls = "\n".join(
            f'\tConsole.print(Hex.encode(HMAC.compute(HashAlgorithm.{algo}, Hex.decode("{key}"), Hex.decode("{data}"))));'
            for key, data, *_ in HMAC_RFC4231 for algo in ("SHA256", "SHA384", "SHA512"))
        lines = self._run(CRYPTO, f"import Library.Core.Bytes.Hex;\nimport Library.Crypto.{{Errors, HMAC}};\n\nvoid main() {{\n{calls}\n}}\n")
        self.assertEqual(lines, [mac for row in HMAC_RFC4231 for mac in row[2:]])

    def test_rsa_pss_wycheproof(self):
        checks = "\n".join(
            f'\tcheck(key, Hex.decode("{msg}"), Hex.decode("{sig}"));' for msg, sig in PSS_WYCHEPROOF)
        lines = self._run(CRYPTO, f"""import Library.Core.Bytes.Hex;
import Library.Crypto.{{Errors, RSA}};

/// The signature verifies; another message, salt length or hash, and a change in the first or last byte, don't.
void check(RSAPublicKey key, MemoryRange<u8> message, MemoryRange<u8> signature) {{
	bool good = RSA.verifyPss(key, message, signature) && RSA.verifyPssWithHash(key, HashAlgorithm.SHA256, message, signature, 32);
	bool bad = RSA.verifyPss(key, "other".toBytes(), signature)
		|| RSA.verifyPssWithHash(key, HashAlgorithm.SHA256, message, signature, 20)
		|| RSA.verifyPssWithHash(key, HashAlgorithm.SHA256, message, signature, 0)
		|| RSA.verifyPssWithHash(key, HashAlgorithm.SHA384, message, signature)
		|| RSA.verifyPss(key, message, signature.slice(1, signature.length - 1));
	signature[0] ^= 1;
	bad = bad || RSA.verifyPss(key, message, signature);
	signature[0] ^= 1;
	i64 end = signature.length - 1;
	signature[end] ^= 1;
	bad = bad || RSA.verifyPss(key, message, signature);
	Console.print(good && !bad);
}}

void main() {{
	RSAPublicKey key = RSAPublicKey.fromHex("{PSS_N}", "010001");
{checks}
	// No signature at all: zero, one, n - 1 and n itself.
	MemoryRange<u8> n = Hex.decode("{PSS_N}");
	MemoryRange<u8> zero = MemoryRange.allocate<u8>(256);
	MemoryRange<u8> one = MemoryRange.allocate<u8>(256);
	one[255] = 1;
	MemoryRange<u8> last = Hex.decode("{PSS_N}");
	last[255] -= 1;
	MemoryRange<u8> none = MemoryRange.allocate<u8>(0);
	Console.print(RSA.verifyPss(key, none, zero) || RSA.verifyPss(key, none, one) || RSA.verifyPss(key, none, last) || RSA.verifyPss(key, none, n));
}}
""")
        self.assertEqual(lines, ["true"] * len(PSS_WYCHEPROOF) + ["false"])

    def test_rsa_signing_with_and_without_crt(self):
        d = pow(65537, -1, (RSA_P - 1) * (RSA_Q - 1))
        salt = bytes(range(32))
        want = pss_signature(b"btrc", salt, d)
        lines = self._run(CRYPTO, f"""import Library.Core.Bytes.Hex;
import Library.Crypto.{{BigInt, RSA}};

void main() {{
	BigInt n = BigInt.fromHex("{RSA_N:x}");
	BigInt e = BigInt.fromHex("010001");
	BigInt d = BigInt.fromHex("{d:x}");
	BigInt p = BigInt.fromHex("{RSA_P:x}");
	BigInt q = BigInt.fromHex("{RSA_Q:x}");
	BigInt dP = BigInt.fromHex("{RSA_DP:x}");
	BigInt dQ = BigInt.fromHex("{RSA_DQ:x}");
	BigInt qInv = BigInt.fromHex("{RSA_QINV:x}");
	MemoryRange<u8> salt = Hex.decode("{salt.hex()}");
	MemoryRange<u8> message = "btrc".toBytes();
	RSAPrivateKey plain = RSAPrivateKey(n, e, d);
	RSAPrivateKey crt = RSAPrivateKey.fromCrt(n, e, d, p, q, dP, dQ, qInv);
	// The factors the other way round (qInv then belongs to neither), and one wrong CRT exponent: the signature must still be right.
	RSAPrivateKey swapped = RSAPrivateKey.fromCrt(n, e, d, q, p, dQ, dP, qInv);
	RSAPrivateKey wrong = RSAPrivateKey.fromCrt(n, e, d, p, q, dP + BigInt.fromU64(2), dQ, qInv);
	Console.print(Hex.encode(RSA.signPssWithSalt(plain, message, salt)));
	Console.print(Hex.encode(RSA.signPssWithSalt(crt, message, salt)));
	Console.print(Hex.encode(RSA.signPssWithSalt(swapped, message, salt)));
	Console.print(Hex.encode(RSA.signPssWithSalt(wrong, message, salt)));
}}
""")
        self.assertEqual(lines, [want] * 4)

    def test_p256_ecdh_rfc5903_and_invalid_points(self):
        prime = 2**256 - 2**224 + 2**192 + 2**96 - 1
        x, y = ECDH_GR[2:66], ECDH_GR[66:]
        invalid = [
            "04" + "00" * 64,                              # the point (0, 0) is not on the curve
            ECDH_GR[:-2] + "aa",                           # nor is a changed y
            "04" + y + x,
            "04" + f"{prime:064x}" + y,                    # x = p
            "04" + x + f"{prime + 1:064x}",
            "04" + "ff" * 64,
            "00",                                          # the point at infinity
            "02" + x,                                      # a compressed point
            ECDH_GR[2:],
            ECDH_GR + "00",
            "",
        ]
        order = "ffffffff00000000ffffffffffffffffbce6faada7179e84f3b9cac2fc632551"
        calls = "\n".join([f'\tConsole.print(refuses("{ECDH_I}", "{point}"));' for point in invalid]
                          + [f'\tConsole.print(refuses("{key}", "{ECDH_GR}"));' for key in ("00" * 32, order, "ff" * 32, ECDH_I[2:])])
        lines = self._run(CRYPTO, f"""import Library.Core.Bytes.Hex;
import Library.Crypto.{{Errors, P256}};

bool refuses(string key, string point) {{
	try {{
		P256.sharedSecret(Hex.decode(key), Hex.decode(point));
	}} catch (InvalidKeyError e) {{
		return true;
	}}
	return false;
}}

void main() {{
	Console.print(Hex.encode(P256.publicKey(Hex.decode("{ECDH_I}"))));
	Console.print(Hex.encode(P256.publicKey(Hex.decode("{ECDH_R}"))));
	Console.print(Hex.encode(P256.sharedSecret(Hex.decode("{ECDH_I}"), Hex.decode("{ECDH_GR}"))));
	Console.print(Hex.encode(P256.sharedSecret(Hex.decode("{ECDH_R}"), Hex.decode("{ECDH_GI}"))));
{calls}
}}
""")
        self.assertEqual(lines, [ECDH_GI, ECDH_GR, ECDH_SHARED, ECDH_SHARED] + ["true"] * (len(invalid) + 4))

    def test_x25519_wycheproof_low_order_and_non_canonical_keys(self):
        calls = "\n".join([f'\tConsole.print(refuses("{private}", "{public}"));' for public, private in X25519_LOW_ORDER]
                          + [f'\tConsole.print(Hex.encode(X25519.scalarMult(Hex.decode("{private}"), Hex.decode("{public}"))));'
                             for public, private, _ in X25519_NON_CANONICAL])
        lines = self._run(CRYPTO, f"""import Library.Core.Bytes.Hex;
import Library.Crypto.{{Errors, X25519}};

bool refuses(string key, string point) {{
	try {{
		X25519.scalarMult(Hex.decode(key), Hex.decode(point));
	}} catch (InvalidKeyError e) {{
		return true;
	}}
	return false;
}}

void main() {{
{calls}
}}
""")
        self.assertEqual(lines, ["true"] * len(X25519_LOW_ORDER) + [shared for *_, shared in X25519_NON_CANONICAL])

    def test_ed25519_small_order_and_non_canonical_points(self):
        cases = [(key, msg, sig, ok) for msg, key, sig, ok in SPECCHECK]
        cases += [(WYCHEPROOF_ED25519_KEY, msg, sig, False) for msg, sig in WYCHEPROOF_ED25519]
        for point in SMALL_ORDER:
            for encoded in (point, point[:62] + f"{int(point[62:], 16) | 0x80:02x}"):
                cases += [(encoded, msg, SMALL_ORDER[1] + "00" * 32, False) for msg in ("", "706179203130")]
        calls = "\n".join(f'\tConsole.print(Ed25519.verify(Hex.decode("{key}"), Hex.decode("{msg}"), Hex.decode("{sig}")));'
                          for key, msg, sig, _ in cases)
        keys = "\n".join(f'\tConsole.print(isKey("{key}"));' for key in [*SMALL_ORDER, "02" + "00" * 31, "f0" + "ff" * 31, WYCHEPROOF_ED25519_KEY])
        lines = self._run(CRYPTO, f"""import Library.Core.Bytes.Hex;
import Library.Crypto.{{Ed25519, Errors, Keys}};

bool isKey(string hex) {{
	try {{
		return Ed25519PublicKey.fromHex(hex).toHex() == hex;
	}} catch (InvalidKeyError e) {{
		return false;
	}}
}}

void main() {{
{calls}
{keys}
}}
""")
        self.assertEqual(lines[len(cases):], ["false"] * (len(SMALL_ORDER) + 2) + ["true"])
        lines = lines[:len(cases)]
        wrong = [(key, msg, sig) for (key, msg, sig, ok), line in zip(cases, lines, strict=True) if line != str(ok).lower()]
        self.assertEqual(wrong, [])

    def test_secretstream_frames_are_libsodiums(self):
        tags = ("Message", "Push", "Rekey", "Final")
        pushes = "\n".join(
            f'\t\tConsole.print(Hex.encode(push.push(Hex.decode("{msg}"), Hex.decode("{aad}"), SecretStreamTag.{tags[tag]})));'
            for msg, aad, tag, _ in SECRETSTREAM_LIBSODIUM)
        pulls = "\n".join(f'\t\topen(pull, Hex.decode("{frame}"), Hex.decode("{aad}"));' for _, aad, _, frame in SECRETSTREAM_LIBSODIUM)
        lines = self._run(CRYPTO, f"""import Library.Core.Bytes.Hex;
import Library.Crypto.{{Errors, SecretStream}};

/// A frame changed in its tag byte, its text or its authenticator, or cut short, is refused and changes nothing; then it opens.
void open(SecretStreamPull pull, MemoryRange<u8> frame, MemoryRange<u8> aad) {{
	i64 refused = 0;
	for (i64 i = 0; i < frame.length; i += 1) {{
		frame[i] ^= 0x80;
		try {{
			pull.pull(frame, aad);
		}} catch (AuthenticationError e) {{
			refused += 1;
		}}
		frame[i] ^= 0x80;
	}}
	try {{
		pull.pull(frame.slice(0, frame.length - 1), aad);
	}} catch (AuthenticationError e) {{
		refused += 1;
	}}
	var (text, tag) = pull.pull(frame, aad);
	Console.print(f"{{refused == frame.length + 1}} {{u8(tag)}} {{Hex.encode(text)}}");
}}

void main() {{
	MemoryRange<u8> key = MemoryRange.allocate<u8>(32);
	MemoryRange<u8> header = MemoryRange.allocate<u8>(24);
	for (i64 i = 0; i < 32; i += 1) {{
		key[i] = u8(i);
	}}
	for (i64 i = 0; i < 24; i += 1) {{
		header[i] = u8(0x40 + i);
	}}
	SecretStreamPush push = SecretStreamPush.initWithHeader(key, header);
	try {{
{pushes}
	}} finally {{
		push.close();
	}}
	SecretStreamPull pull = SecretStreamPull.init(key, header);
	try {{
{pulls}
	}} finally {{
		pull.close();
	}}
}}
""")
        self.assertEqual(lines, [frame for *_, frame in SECRETSTREAM_LIBSODIUM]
                         + [f"true {tag} {msg}" for msg, _, tag, _ in SECRETSTREAM_LIBSODIUM])


# What the SecureChannel tests share: two sides, the messages between them, and what one side says about a frame.
CHANNEL_HELPERS = """import Library.Core.Bytes.Hex;
import Library.Crypto.{Channel, Ed25519, Errors, Keys};

/// Both sides of one handshake and every message they sent, the first of them the initiator's.
class Session {
	Ed25519SigningKey alice = Ed25519SigningKey.generate();
	Ed25519SigningKey bob = Ed25519SigningKey.generate();
	Vector<MemoryRange<u8>> wire = Vector<MemoryRange<u8>>();

	TrustedKeys keys() {
		TrustedKeys both = TrustedKeys();
		both.add("alice", self.alice.publicKey());
		both.add("bob", self.bob.publicKey());
		return both;
	}

	ChannelHandshake calls() {
		return ChannelHandshake.initiator(self.alice, self.keys());
	}

	ChannelHandshake answers() {
		return ChannelHandshake.responder(self.bob, self.keys());
	}

	/// Runs the handshake. Message `changed` arrives with the top bit of byte `at` flipped.
	void run(ChannelHandshake a, ChannelHandshake b, i64 changed = -1, i64 at = 0) {
		MemoryRange<u8> message = a.start();
		for (i64 i = 0; i < 4; i += 1) {
			if (i == changed) {
				message[at] = message[at] ^ 0x80;
			}
			self.wire.push(message);
			message = i % 2 == 0 ? b.receive(message) : a.receive(message);
		}
	}
}

/// One side after its handshake. It closes the channel when it goes.
class End {
	SecureChannel channel;

	End(ChannelHandshake done) {
		self.channel = done.finish();
	}

	~End() {
		self.channel.close();
	}
}

string say(SecureChannel channel, MemoryRange<u8> frame) {
	try {
		switch (channel.receive(frame)) {
			case ChannelReceive.Message(p): return string.fromBytes(p, p.length);
			case ChannelReceive.Rekeyed: return "rekeyed";
			case ChannelReceive.Closed: return "closed";
		}
	} catch (AuthenticationError e) {
		return "refused";
	} catch (StateError e) {
		return "over";
	}
}
"""


class TestSecureChannel(_SharedStoreTestCase):
    def channel(self, main: str) -> list[str]:
        return self._run(CRYPTO, CHANNEL_HELPERS + "\nvoid main() {\n" + main + "}\n")

    def test_recorded_session_does_not_open_again(self) -> None:
        self.assertEqual(self.channel("""	Session s = Session();
	ChannelHandshake a = s.calls();
	ChannelHandshake b = s.answers();
	s.run(a, b);
	End from = End(a);
	MemoryRange<u8> frame = from.channel.send("pay 10".toBytes());
	End to = End(b);
	Console.print(say(to.channel, frame));
	Console.print(say(to.channel, frame));
	ChannelHandshake again = s.answers();
	again.receive(s.wire[0]);
	try {
		again.receive(s.wire[2]);
		Console.print("opened again");
	} catch (AuthenticationError e) {
		Console.print("responder refused");
	}
	ChannelHandshake caller = s.calls();
	caller.start();
	caller.receive(s.wire[1]);
	try {
		caller.receive(s.wire[3]);
		Console.print("opened again");
	} catch (AuthenticationError e) {
		Console.print("initiator refused");
	}
"""), ["pay 10", "refused", "responder refused", "initiator refused"])

    def test_both_sides_know_each_other_and_share_a_pairing_code(self) -> None:
        lines = self.channel("""	Session s = Session();
	ChannelHandshake a = ChannelPairing(s.alice).initiator();
	ChannelHandshake b = ChannelPairing(s.bob).responder();
	s.run(a, b);
	End atAlice = End(a);
	End atBob = End(b);
	Console.print(atAlice.channel.peer == s.bob.publicKey() && atBob.channel.peer == s.alice.publicKey());
	Console.print(atAlice.channel.pairingCode);
	Console.print(atBob.channel.pairingCode);
	for message in s.wire {
		Console.print(Hex.encode(message));
	}
	Console.print(s.alice.publicKey().toHex());
	Console.print(s.bob.publicKey().toHex());
""")
        self.assertEqual(lines[0], "true")
        first, second, third, fourth, alice, bob = (bytes.fromhex(line) for line in lines[3:])
        # The parts of the protocol that a reader of the wire can compute, as the module's comment states them.
        self.assertEqual([len(first), len(second), len(third), len(fourth)], [40, 32, 145, 113])
        self.assertEqual(first, b"BTRCSC02" + hashlib.sha256(b"BTRCSC02 commitment" + third[:32]).digest())
        digest = hashlib.sha256(b"BTRCSC02 pairing" + third[:32] + second).digest()
        code = f"{int.from_bytes(digest[:8], 'big') % 1000000:06d}"
        self.assertEqual(lines[1:3], [code, code])
        for identity in (alice, bob):
            self.assertNotIn(identity, first + second + third + fourth)

    def test_someone_in_the_middle_shows_other_names_and_codes(self) -> None:
        self.assertEqual(self.channel("""	Session left = Session();
	Session right = Session();
	Ed25519SigningKey mallory = Ed25519SigningKey.generate();
	ChannelHandshake a = ChannelPairing(left.alice).initiator();
	ChannelHandshake toAlice = ChannelPairing(mallory).responder();
	ChannelHandshake toBob = ChannelPairing(mallory).initiator();
	ChannelHandshake b = ChannelPairing(right.bob).responder();
	left.run(a, toAlice);
	right.run(toBob, b);
	End atAlice = End(a);
	End atBob = End(b);
	Console.print(atAlice.channel.peer == right.bob.publicKey() || atBob.channel.peer == left.alice.publicKey());
	Console.print(atAlice.channel.peer == mallory.publicKey() && atBob.channel.peer == mallory.publicKey());
	Console.print(atAlice.channel.pairingCode != atBob.channel.pairingCode);
"""), ["false", "true", "true"])

    def test_every_changed_byte_of_the_handshake_is_refused(self) -> None:
        # The top bit of the last byte of an X25519 key doesn't change the shared secret, so only the transcript catches it.
        self.assertEqual(self.channel("""	Vector<i64> lengths = [40, 32, 145, 113];
	i64 refused = 0;
	for (i64 m = 0; m < 4; m += 1) {
		for (i64 at = 0; at < lengths[m]; at += 1) {
			Session s = Session();
			try {
				s.run(s.calls(), s.answers(), m, at);
				Console.print(f"message {m} opens with byte {at} changed");
			} catch (AuthenticationError e) {
				refused += 1;
			}
		}
	}
	Console.print(refused);
"""), ["330"])

    def test_unusable_messages_end_the_handshake(self) -> None:
        self.assertEqual(self.channel("""	Session s = Session();
	Vector<MemoryRange<u8>> bad = [MemoryRange.allocate<u8>(32), MemoryRange.allocate<u8>(31), MemoryRange.allocate<u8>(33), MemoryRange.allocate<u8>(0)];
	for message in bad {
		ChannelHandshake a = s.calls();
		a.start();
		try {
			a.receive(message);
			Console.print("took a bad message");
		} catch (AuthenticationError e) {
			Console.print(f"refused {a.nextLength} {a.isDone}");
		}
		try {
			a.receive(s.answers().receive(s.calls().start()));
			Console.print("went on after a failure");
		} catch (StateError e) {}
		try {
			a.finish().close();
			Console.print("made a channel after a failure");
		} catch (StateError e) {}
	}
	ChannelHandshake b = s.answers();
	try {
		b.start();
		Console.print("the responder started");
	} catch (StateError e) {}
	ChannelHandshake twice = s.calls();
	s.run(twice, b);
	try {
		twice.start();
		Console.print("started twice");
	} catch (StateError e) {}
	twice.finish().close();
	try {
		twice.finish().close();
		Console.print("made two channels");
	} catch (StateError e) {
		Console.print("once");
	}
"""), ["refused 0 false"] * 4 + ["once"])

    def test_a_peer_outside_the_trusted_keys_is_refused(self) -> None:
        self.assertEqual(self.channel("""	Session s = Session();
	TrustedKeys alice = TrustedKeys();
	alice.add("alice", s.alice.publicKey());
	TrustedKeys bob = TrustedKeys();
	bob.add("bob", s.bob.publicKey());
	s.run(ChannelHandshake.initiator(s.alice, bob), ChannelHandshake.responder(s.bob, alice));
	Console.print(s.wire.length);
	Session wrongCaller = Session();
	try {
		wrongCaller.run(ChannelHandshake.initiator(wrongCaller.alice, bob), ChannelHandshake.responder(s.bob, alice));
		Console.print("took a stranger");
	} catch (AuthenticationError e) {
		Console.print(wrongCaller.wire.length);
	}
	Session wrongAnswer = Session();
	try {
		wrongAnswer.run(ChannelHandshake.initiator(s.alice, bob), ChannelHandshake.responder(wrongAnswer.bob, alice));
		Console.print("took a stranger");
	} catch (AuthenticationError e) {
		Console.print(wrongAnswer.wire.length);
	}
"""), ["4", "3", "4"])

    def test_a_stranger_gets_nothing_before_the_user_confirms(self) -> None:
        self.assertEqual(self.channel("""	Session s = Session();
	ChannelHandshake a = ChannelPairing(s.alice).initiator();
	ChannelHandshake b = ChannelPairing(s.bob).responder();
	s.run(a, b);
	End atAlice = End(a);
	End atBob = End(b);
	for (i64 turn = 0; turn < 2; turn += 1) {
		string said = "";
		try {
			atAlice.channel.send("secret".toBytes());
			said = "sends";
		} catch (StateError e) {
			said = "holds back";
		}
		Console.print(f"{atAlice.channel.isConfirmed} {said}");
		atAlice.channel.confirmPairing();
	}
	// Bob's user hasn't answered yet, and what arrived waits for them instead of being lost.
	MemoryRange<u8> first = atAlice.channel.send("hello".toBytes());
	Console.print(say(atBob.channel, first));
	atBob.channel.confirmPairing();
	atAlice.channel.close();
	try {
		atAlice.channel.confirmPairing();
		Console.print("confirmed a closed channel");
	} catch (StateError e) {}
	ChannelHandshake known = s.calls();
	s.run(known, s.answers());
	End atOnce = End(known);
	Console.print(atOnce.channel.isConfirmed && atOnce.channel.send("hello".toBytes()).length > 0);
"""), ["false holds back", "true sends", "over", "true"])

    def test_an_attempt_to_pair_ends_with_its_first_handshake(self) -> None:
        # Whatever ends an attempt, the same one makes no other handshake: a broken-off one, a failed one, one with codes that differ.
        self.assertEqual(self.channel("""	for (i64 way = 0; way < 3; way += 1) {
		Session s = Session();
		ChannelPairing mine = ChannelPairing(s.alice);
		ChannelPairing theirs = ChannelPairing(s.bob);
		bool unused = !mine.isUsed && !theirs.isUsed;
		string end = "";
		if (way == 0) {
			mine.initiator().start();
			theirs.responder();
			end = "broken off";
		} else if (way == 1) {
			try {
				s.run(mine.initiator(), theirs.responder(), 2, 40);
			} catch (AuthenticationError e) {
				end = "failed";
			}
		} else {
			ChannelHandshake a = mine.initiator();
			s.run(a, theirs.responder());
			End refused = End(a);
			refused.channel.close();
			end = "not confirmed";
		}
		i64 again = 0;
		for (i64 i = 0; i < 4; i += 1) {
			try {
				ChannelPairing attempt = i < 2 ? mine : theirs;
				ChannelHandshake h = i % 2 == 0 ? attempt.initiator() : attempt.responder();
				again += h.nextLength + 1;
			} catch (StateError e) {}
		}
		Console.print(f"{end} {unused} {mine.isUsed && theirs.isUsed} {again}");
	}
"""), ["broken off true true 0", "failed true true 0", "not confirmed true true 0"])

    def test_the_next_attempt_has_new_keys_and_another_code(self) -> None:
        lines = self.channel("""	Session s = Session();
	for (i64 i = 0; i < 3; i += 1) {
		ChannelHandshake a = ChannelPairing(s.alice).initiator();
		ChannelHandshake b = ChannelPairing(s.bob).responder();
		s.wire.clear();
		s.run(a, b);
		End atAlice = End(a);
		End atBob = End(b);
		Console.print(f"{Hex.encode(s.wire[2].slice(0, 32))} {Hex.encode(s.wire[1])} {atAlice.channel.pairingCode} {atBob.channel.pairingCode}");
	}
""")
        attempts = [line.split() for line in lines]
        self.assertEqual(len({key for attempt in attempts for key in attempt[:2]}), 6)
        self.assertTrue(all(ours == theirs for *_, ours, theirs in attempts))
        # Two of three codes are the same by chance once in 330,000 runs, all three once in a million million.
        self.assertGreater(len({attempt[2] for attempt in attempts}), 1)

    def test_a_handshake_needs_trusted_keys_or_an_attempt_to_pair(self) -> None:
        for call in ("ChannelHandshake.initiator(Ed25519SigningKey.generate())", "ChannelHandshake.responder(Ed25519SigningKey.generate())",
                     "ChannelHandshake.forPairing(true, Ed25519SigningKey.generate())"):
            code = f"import Library.Crypto.{{Channel, Keys}};\nvoid main() {{ ChannelHandshake h = {call}; Console.print(h.isDone); }}\n"
            self.assertNotEqual(self._build_diagnostics(CRYPTO, code), [], call)

    def test_frames_open_once_in_order_until_the_last(self) -> None:
        self.assertEqual(self.channel("""	for (i64 fault = 0; fault < 4; fault += 1) {
		Session s = Session();
		ChannelHandshake a = s.calls();
		ChannelHandshake b = s.answers();
		s.run(a, b);
		End from = End(a);
		End to = End(b);
		Vector<MemoryRange<u8>> frames = [from.channel.send("one".toBytes()), from.channel.sendRekey(), from.channel.send("two".toBytes()), from.channel.sendClose()];
		if (fault == 1) {
			frames = [frames[0], frames[0], frames[1]];
		} else if (fault == 2) {
			frames = [frames[1], frames[0]];
		} else if (fault == 3) {
			frames = [to.channel.send("mine".toBytes()), frames[0]];
		} else {
			frames.push(frames[3]);
		}
		Vector<string> said = Vector<string>();
		for frame in frames {
			said.push(say(to.channel, frame));
		}
		try {
			from.channel.send("more".toBytes());
			said.push("sent after the last frame");
		} catch (StateError e) {}
		Console.print(f"{string.join(said, " ")} {to.channel.isClosed}");
	}
"""), ["one rekeyed two closed over false", "one refused over true", "refused over true", "refused over true"])


# One operation on a secret, named by the first argument; the secrets are the arguments after it.
SECRET_OPERATIONS = """import Library.Core.Bytes.Hex;
import Library.Crypto.{AESGCM, BigInt, ChaCha20, Ed25519, Errors, HMAC, P256, P384, RSA, X25519};

MemoryRange<u8> secret(i64 index) {
	return Hex.decode(Runtime.arg(index));
}

BigInt number(i64 index) {
	return BigInt.fromHex(Runtime.arg(index));
}

MemoryRange<u8> seal(bool aes, MemoryRange<u8> key, MemoryRange<u8> text) {
	MemoryRange<u8> nonce = MemoryRange.allocate<u8>(12);
	return aes ? AESGCM.seal(key, nonce, text, nonce) : ChaCha20Poly1305.seal(key, nonce, text, nonce);
}

/// Opens what was sealed after changing one byte of its tag.
MemoryRange<u8> refuse(bool aes, MemoryRange<u8> key, MemoryRange<u8> text, i64 changed) {
	MemoryRange<u8> nonce = MemoryRange.allocate<u8>(12);
	MemoryRange<u8> sealed = seal(aes, key, text);
	i64 at = text.length + changed;
	sealed[at] ^= 1;
	try {
		return aes ? AESGCM.open(key, nonce, sealed, nonce) : ChaCha20Poly1305.open(key, nonce, sealed, nonce);
	} catch (AuthenticationError e) {
		return "refused".toBytes();
	}
}

MemoryRange<u8> run(string operation) {
	MemoryRange<u8> message = "message".toBytes();
	MemoryRange<u8> digest = MemoryRange.allocate<u8>(48);
	digest.fill(0x5a);
	if (operation == "x25519-key") {
		return X25519.publicKey(secret(2));
	}
	if (operation == "x25519") {
		return X25519.scalarMult(secret(2), secret(3));
	}
	if (operation == "ed25519-key") {
		return Ed25519.publicKeyFromSeed(secret(2));
	}
	if (operation == "ed25519-sign") {
		return Ed25519.sign(secret(2), message);
	}
	if (operation == "p256-key") {
		return P256.publicKey(secret(2));
	}
	if (operation == "p256-ecdh") {
		return P256.sharedSecret(secret(2), secret(3));
	}
	if (operation == "p256-sign") {
		return P256.signHash(secret(2), digest.slice(0, 32));
	}
	if (operation == "p384-key") {
		return P384.publicKey(secret(2));
	}
	if (operation == "p384-ecdh") {
		return P384.sharedSecret(secret(2), secret(3));
	}
	if (operation == "p384-sign") {
		return P384.signHash(secret(2), digest);
	}
	if (operation == "aes" || operation == "chacha") {
		return seal(operation == "aes", secret(2), secret(3));
	}
	if (operation == "aes-refused" || operation == "chacha-refused") {
		return refuse(operation == "aes-refused", secret(2), secret(3), Runtime.arg(4).parseI64() || 0);
	}
	if (operation == "hmac-256") {
		return HMAC.compute(HashAlgorithm.SHA256, secret(2), secret(3));
	}
	if (operation == "hmac-384") {
		return HMAC.compute(HashAlgorithm.SHA384, secret(2), secret(3));
	}
	if (operation == "rsa-d") {
		return RSA.signPkcs1v15(RSAPrivateKey(number(2), number(3), number(4)), message);
	}
	if (operation == "rsa-crt") {
		return RSA.signPkcs1v15(RSAPrivateKey.fromCrt(number(2), number(3), number(4), number(5), number(6), number(7), number(8), number(9)), message);
	}
	throw InvalidArgumentError(f"no operation {operation}");
}

void main() {
	Console.print(Hex.encode(run(Runtime.arg(1))));
}
"""


class TestInternalArithmetic(_SharedStoreTestCase):
    def test_no_other_package_can_use_it(self) -> None:
        for module, name, code in (
            ("ShortWeierstrass", "NistCurve", "NistCurve c = NistCurve.p256();"), ("ShortWeierstrass", "CurvePoint", "CurvePoint p = CurvePoint(8);"),
            ("Edwards25519", "EdPoint", "EdPoint p = EdPoint();"), ("Field25519", "Field25519Memory", "Field25519Memory m = Field25519Memory(1);"),
            ("Limbs", "Limbs", "u64 z = Limbs.isZero(MemoryRange.allocate<u64>(1));"),
        ):
            found = self._build_diagnostics(CRYPTO, f"import Library.Crypto.{module};\nvoid main() {{ {code} }}\n")
            self.assertTrue(any(name in d for d in found), (code, found))


class TestNoBranchOnSecrets(_SharedStoreTestCase):
    """Runs one operation with two secrets and compares how often each branch of the generated C ran, as clang's counters say."""

    @classmethod
    def setUpClass(cls) -> None:
        super().setUpClass()
        clang = shutil.which("clang")
        version = clang and re.search(r"clang version ([0-9.]+)", subprocess.run([clang, "--version"], capture_output=True, text=True, check=True).stdout)
        tools = sorted(Path("/nix/store").glob(f"*-llvm-{version[1]}/bin/llvm-profdata")) if version else []
        if not clang or not tools:
            cls.tearDownClass()
            raise unittest.SkipTest("needs clang and the llvm-profdata of the same version")
        cls._profdata, folder = str(tools[0]), Path(cls._tmp.name) / "SecretOperations"
        folder.mkdir()
        (folder / "package.btrd").write_text("package SecretOperations;\ndependency Library.Core;\ndependency Library.Crypto;\n")
        (folder / "Main.btrc").write_text(SECRET_OPERATIONS)
        made = build(folder, cls._store, jobs=4)
        if made.diagnostics:
            raise AssertionError("\n".join(made.diagnostics))
        cls._counted = str(folder / "counted")
        subprocess.run([clang, "-std=c11", "-O1", "-w", "-fprofile-instr-generate", *map(str, (folder / "build" / "c").rglob("*.c")),
                        "-o", cls._counted, "-lm"], check=True, capture_output=True)

    def counts(self, operation: str, secrets: tuple[str, ...]) -> tuple[str, dict[str, str]]:
        """What the operation printed, and each function's counters."""
        raw, merged = Path(self._tmp.name) / "run.profraw", Path(self._tmp.name) / "run.profdata"
        done = subprocess.run([self._counted, operation, *secrets], env={**os.environ, "LLVM_PROFILE_FILE": str(raw)}, capture_output=True, text=True, check=True)
        subprocess.run([self._profdata, "merge", raw, "-o", merged], check=True)
        shown = subprocess.run([self._profdata, "show", "--all-functions", "--counts", merged], capture_output=True, text=True, check=True).stdout
        found = dict(re.findall(r"^  (\S+):\n    Hash: .*\n    Counters: .*\n    Function count: (.*(?:\n    Block counts: .*)?)", shown, re.M))
        self.assertGreater(len(found), 100)
        # A copy picks its direction from the two addresses, which differ from run to run.
        return done.stdout, {name: n for name, n in found.items() if "tryCopyRange" not in name}

    def same_branches(self, operation: str, first: tuple[str, ...], second: tuple[str, ...], same_result: bool = False) -> None:
        (out1, one), (out2, two) = self.counts(operation, first), self.counts(operation, second)
        self.assertEqual(out1 == out2, same_result)
        self.assertEqual({name: (n, two.get(name)) for name, n in one.items() if two.get(name) != n}, {}, operation)

    # The second secret of each pair has many leading zero bytes, which arithmetic that drops them gives away.
    def test_x25519_and_ed25519(self) -> None:
        full, small = "a5" * 32, "00" * 8 + "11" * 16 + "00" * 8
        self.same_branches("x25519-key", (full,), (small,))
        self.same_branches("x25519", (full, X25519_NON_CANONICAL[0][0]), (small, X25519_NON_CANONICAL[0][0]))
        self.same_branches("ed25519-key", (full,), (small,))
        self.same_branches("ed25519-sign", (full,), (small,))

    def test_p256(self) -> None:
        full, small = "7d" * 32, "00" * 31 + "03"
        self.same_branches("p256-key", (full,), (small,))
        self.same_branches("p256-ecdh", (full, ECDH_GR), (small, ECDH_GR))
        self.same_branches("p256-sign", (full,), (small,))

    def test_p384(self) -> None:
        full, small = "7d" * 48, "00" * 47 + "03"
        peer = P384_G
        self.same_branches("p384-key", (full,), (small,))
        self.same_branches("p384-ecdh", (full, peer), (small, peer))
        self.same_branches("p384-sign", (full,), (small,))

    def test_ciphers_and_macs(self) -> None:
        pick = random.Random(6)
        one, two = [(pick.randbytes(32).hex(), pick.randbytes(3000).hex()) for _ in range(2)]
        nothing = ("00" * 32, "00" * 3000)
        for operation in ("aes", "chacha", "hmac-256", "hmac-384"):
            self.same_branches(operation, one, two)
            self.same_branches(operation, one, nothing)
        for operation in ("aes-refused", "chacha-refused"):
            self.same_branches(operation, (*one, "01"), (*two, "15"), same_result=True)

    def test_rsa(self) -> None:
        order = (RSA_P - 1) * (RSA_Q - 1) // 2
        d = pow(65537, -1, order)
        public = (f"{RSA_N:0256x}", "010001")

        def key(p: int, q: int) -> tuple[str, ...]:
            return (*public, f"{d:0256x}", *(f"{x:0128x}" for x in (p, q, d % (p - 1), d % (q - 1), pow(q, -1, p))))
        self.same_branches("rsa-crt", key(RSA_P, RSA_Q), key(RSA_Q, RSA_P), same_result=True)
        self.same_branches("rsa-d", (*public, f"{d:0256x}"), (*public, f"{d + order:0256x}"), same_result=True)


if __name__ == "__main__":
    unittest.main()
