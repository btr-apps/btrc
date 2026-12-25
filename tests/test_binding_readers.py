"""Tests for Step 14 declaration readers: C, Objective-C, Windows SAL, JVM .class/.jar, Web IDL."""

import io
import sys
import tempfile
import unittest
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "engine" / "python"))

from btrc import bind_classify, bind_emit, bind_eval, bind_scan, conventions, jobs  # noqa: E402
from foreign_files import found  # noqa: E402
from header_text import HeaderReader, compiles  # noqa: E402
from native_macos import live_macos  # noqa: E402
from test_preprocessor import read_c_headers  # noqa: E402


def build_synthetic_classfile(owner: str = "android/os/PowerManager", field: str = "PARTIAL_WAKE_LOCK",
                              descriptor: str = "(ILjava/lang/String;)Landroid/os/PowerManager$WakeLock;",
                              text: str = 'hi\n"ok" café') -> bytes:
    """Synthesizes a JVMS §4 `.class` binary with annotations. As it stands it's a valid one, and a test can give it
    a name, a descriptor or a text that isn't."""
    pool: list[bytes] = []

    def add(entry: bytes) -> int:
        pool.append(entry)
        return len(pool)

    def utf8(s: str) -> int:
        b = s.encode("utf-8")
        return add(b"\x01" + len(b).to_bytes(2, "big") + b)

    def cls(name: str) -> int:
        return add(b"\x07" + utf8(name).to_bytes(2, "big"))

    def cint(v: int) -> int:
        return add(b"\x03" + (v & 0xFFFFFFFF).to_bytes(4, "big"))

    def cstr(s: str) -> int:
        return add(b"\x08" + utf8(s).to_bytes(2, "big"))

    this_c = cls(owner)
    super_c = cls("java/lang/Object")
    closeable_c = cls("java/lang/AutoCloseable")
    f_name = utf8(field)
    f_desc = utf8("I")
    cv_attr = utf8("ConstantValue")
    f_val = cint(1)
    bf_name = utf8("FLAG_ON")
    bf_desc = utf8("Z")
    sf_name = utf8("GREET")
    sf_desc = utf8("Ljava/lang/String;")
    sf_val = cstr(text)
    m_name = utf8("newWakeLock")
    m_desc = utf8(descriptor)
    mp_attr = utf8("MethodParameters")
    p0_name = utf8("levelAndFlags")
    p1_name = utf8("tag")
    rva_attr = utf8("RuntimeVisibleAnnotations")
    rvpa_attr = utf8("RuntimeVisibleParameterAnnotations")
    ui_ann = utf8("Landroidx/annotation/UiThread;")
    req_ann = utf8("Landroidx/annotation/RequiresApi;")
    api_key = utf8("api")
    api_val = cint(29)
    nn_ann = utf8("Landroidx/annotation/NonNull;")
    nl_ann = utf8("Landroidx/annotation/Nullable;")

    def mk_const_field(ni: int, di: int, vi: int) -> bytes:
        return (
            (0x0019).to_bytes(2, "big") + ni.to_bytes(2, "big") + di.to_bytes(2, "big")
            + (1).to_bytes(2, "big") + cv_attr.to_bytes(2, "big") + (2).to_bytes(4, "big") + vi.to_bytes(2, "big")
        )

    fields_bytes = (
        mk_const_field(f_name, f_desc, f_val)
        + mk_const_field(bf_name, bf_desc, f_val)
        + mk_const_field(sf_name, sf_desc, sf_val)
    )
    # Method attrs: MethodParameters + RuntimeVisibleAnnotations(@UiThread, @RequiresApi(api=29), @Nullable) + ParamAnn
    mp_body = bytes([2]) + p0_name.to_bytes(2, "big") + b"\x00\x00" + p1_name.to_bytes(2, "big") + b"\x00\x00"
    rva_body = (
        (3).to_bytes(2, "big")
        + ui_ann.to_bytes(2, "big") + (0).to_bytes(2, "big")
        + req_ann.to_bytes(2, "big") + (1).to_bytes(2, "big") + api_key.to_bytes(2, "big") + b"I" + api_val.to_bytes(2, "big")
        + nl_ann.to_bytes(2, "big") + (0).to_bytes(2, "big")
    )
    rvpa_body = (
        bytes([2])
        + (0).to_bytes(2, "big")
        + (1).to_bytes(2, "big") + nn_ann.to_bytes(2, "big") + (0).to_bytes(2, "big")
    )
    m_attrs = (
        mp_attr.to_bytes(2, "big") + len(mp_body).to_bytes(4, "big") + mp_body
        + rva_attr.to_bytes(2, "big") + len(rva_body).to_bytes(4, "big") + rva_body
        + rvpa_attr.to_bytes(2, "big") + len(rvpa_body).to_bytes(4, "big") + rvpa_body
    )
    method_bytes = (
        (0x0001).to_bytes(2, "big") + m_name.to_bytes(2, "big") + m_desc.to_bytes(2, "big")
        + (3).to_bytes(2, "big") + m_attrs
    )
    return (
        b"\xCA\xFE\xBA\xBE" + (0).to_bytes(2, "big") + (55).to_bytes(2, "big")
        + (len(pool) + 1).to_bytes(2, "big") + b"".join(pool)
        + (0x0021).to_bytes(2, "big") + this_c.to_bytes(2, "big") + super_c.to_bytes(2, "big")
        + (1).to_bytes(2, "big") + closeable_c.to_bytes(2, "big")
        + (3).to_bytes(2, "big") + fields_bytes
        + (1).to_bytes(2, "big") + method_bytes
        + (0).to_bytes(2, "big")
    )


class BindingReaderTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.loaded = jobs.language({"language": str(ROOT / "spec"), "identity": "readers-test"})
        cls.convs = conventions.load_conventions(cls.loaded)
        mac = jobs.language({"language": str(ROOT / "spec"), "identity": "readers-test", "target": "macos"})
        cls.mac = cls.convs["apple"].compiled_for(mac.targets, "macos", [])
        cls.posix_mac = cls.convs["posix"].compiled_for(mac.targets, "macos", [])

    def test_the_c_compiler_refuses_incomplete_typedefs(self):
        """These headers are invalid C after preprocessing. Only the compiler checks the whole declaration."""
        for cn, hdr in (
            ("apple", "typedef int *CFMyLegacyRef CF_DEPRECATED_MAC(10_4, 10_10);\nvoid bad_leg1(CFMyLegacyRef p);\n"),
            ("apple", "typedef int (const MY_ATTR (CFBadConstRef));\nvoid f(CFBadConstRef p);\n"),
            ("apple", "typedef void DECLARE_CB(CFMyCallbackRef);\nvoid f(CFMyCallbackRef p);\n"),
            ("apple", "typedef int MY_ATTR (const CFBadQRef);\nvoid f(CFBadQRef p);\n"),
            ("apple", "typedef int MY_ATTR (const (CFBadRef));\nvoid f(CFBadRef p);\n"),
            ("apple", "typedef int MY_ATTR (const *IOPMAssertionID);\nvoid f(IOPMAssertionID p);\n"),
            ("apple", "typedef int MY_ATTR (volatile *CFBadVRef);\nvoid f(CFBadVRef p);\n"),
            ("apple", "typedef int MY_ATTR (_Atomic *IOPMAssertionID);\nvoid f(IOPMAssertionID p);\n"),
            ("apple", "typedef int *MY_ATTR (restrict *IOPMAssertionID);\nvoid f(IOPMAssertionID p);\n"),
            ("apple", "typedef struct _S { int x; } MY_ATTR (const (CFBadStructRef));\nvoid f(CFBadStructRef p);\n"),
            ("apple", "typedef enum { E_A = 1 } MY_ATTR (const (CFBadEnumRef));\nvoid f(CFBadEnumRef p);\n"),
            ("apple", "typedef int MY_ATTR (CFBadCommaRef, 16);\nvoid f(CFBadCommaRef p);\n"),
            ("apple", "typedef int MY_ATTR (16, CFBadC2Ref);\nvoid f(CFBadC2Ref p);\n"),
            ("apple", "typedef int MY_ATTR (CFBadSufRef) MY_SUFFIX;\nvoid f(CFBadSufRef p);\n"),
            ("apple", "typedef int MY_ATTR (CFBadRef *);\nvoid f(CFBadRef p);\n"),
            ("apple", "typedef int (*MY_ATTR)(const (CFBadPtrGRef));\nvoid f(CFBadPtrGRef p);\n"),
            ("apple", "typedef int (*MY_ATTR)(const *IOPMAssertionID);\nvoid f(IOPMAssertionID p);\n"),
            ("windows", "typedef int MY_ATTR (const (HANDLE));\nvoid f(HANDLE h);\n"),
            ("windows", "typedef int MY_ATTR (const *HANDLE);\nvoid f(HANDLE h);\n"),
            ("windows", "typedef int MY_ALIGN(16, HANDLE);\nvoid f(HANDLE h);\n"),
            ("windows", "typedef int MY_ATTR (HANDLE) MY_AVAIL(10_0);\nvoid f(HANDLE h);\n"),
            ("apple", "typedef int MY_ATTR (CFBadRef * const);\nvoid f(CFBadRef p);\n"),
            ("windows", "typedef int MY_ATTR (HANDLE * const) MY_AVAIL(10_0);\nvoid f(HANDLE h);\n"),
            ("apple", "typedef int MY_ATTR (IOPMAssertionID * volatile);\nvoid f(IOPMAssertionID p);\n"),
            ("apple", "typedef int MY_ATTR (CFBadRef * restrict);\nvoid f(CFBadRef p);\n"),
            ("apple", "typedef int MY_ATTR (CFBadRef * _Atomic);\nvoid f(CFBadRef p);\n"),
            ("apple", "typedef struct _S { int x; } MY_ATTR (CFBadStructRef * const);\nvoid f(CFBadStructRef p);\n"),
            ("apple", "typedef int (*MY_ATTR)(const *CFBadRef * const);\nvoid f(CFBadRef p);\n"),
            ("apple", "typedef int MY_ATTR (const (CFBadRef) * const);\nvoid f(CFBadRef p);\n"),
            ("apple", "typedef int MY_ATTR (_Atomic(CFBadRef));\nvoid f(CFBadRef p);\n"),
            ("windows", "typedef int MY_ATTR (_Atomic(const *HANDLE));\nvoid f(HANDLE h);\n"),
            ("windows", "typedef int MY_ATTR (_Atomic(16), HANDLE);\nvoid f(HANDLE h);\n"),
            ("windows", "typedef int MY_ATTR (_Atomic(int) 16, HANDLE);\nvoid f(HANDLE h);\n"),
            ("windows", "typedef int MY_ATTR (_Atomic(HANDLE)) MY_SUFFIX;\nvoid f(HANDLE h);\n"),
            ("windows", "typedef int MY_ATTR (16, _Atomic(HANDLE));\nvoid f(HANDLE h);\n"),
            ("apple", "typedef int MY_ATTR (_Atomic(CFBadRef) *);\nvoid f(CFBadRef p);\n"),
            ("windows", "typedef int MY_ATTR (, HANDLE);\nvoid f(HANDLE h);\n"),
            ("windows", "typedef int MY_ATTR (HANDLE, );\nvoid f(HANDLE h);\n"),
            ("windows", "typedef int MY_ATTR (int a, 16, _Atomic(HANDLE));\nvoid f(HANDLE h);\n"),
            ("windows", "typedef int MY_ATTR (size_t < HANDLE >);\nvoid f(HANDLE h);\n"),
        ):
            with self.subTest(header=hdr):
                self.assertFalse(compiles(self.convs[cn], hdr), hdr)

    def test_c_reader_parses_c_objc_and_windows_sal(self):
        # 1. C + Apple Objective-C header.
        apple_r = HeaderReader(self.convs["apple"])
        apple_r.read_text(
            "CF_ASSUME_NONNULL_BEGIN\n"
            "typedef uint32_t IOPMAssertionID;\n"
            "typedef CF_ENUM(uint32_t, MyMode) { MyModeOff = 0, MyModeOn = 255 };\n"
            "#define kWakeReason CFSTR(\"DisplaySleep\")\n"
            "typedef void (*EventCb)(void *ctx, int code);\n"
            "CFStringRef _Nullable CFStringCreateWithCString(CFAllocatorRef _Nullable alloc, const char *cStr, uint32_t enc) CF_RETURNS_RETAINED;\n"
            "void registerCb(EventCb cb, void *ctx);\n"
            "@interface NSString : NSObject\n"
            "- (NSUInteger)length;\n"
            "+ (instancetype)stringWithUTF8String:(const char *)nullTerminatedCString;\n"
            "@property (readonly) const char *UTF8String;\n"
            "@end\n"
            "CF_ASSUME_NONNULL_END\n"
        )
        u = apple_r.unit
        self.assertIn("CFStringCreateWithCString", u.functions)
        fn = u.functions["CFStringCreateWithCString"]
        self.assertTrue(fn.result.nullable)
        self.assertEqual(fn.result.ownership_attr, "retained")
        self.assertEqual(len(fn.params), 3)
        self.assertEqual(u.consts["MyModeOn"].value, "255")
        self.assertEqual(u.consts["kWakeReason"].type_hint, "CFStringRef")
        self.assertIn("NSString.length", u.functions)
        self.assertIn("NSString.stringWithUTF8String:", u.functions)
        self.assertTrue(u.functions["NSString.stringWithUTF8String:"].is_static)
        self.assertIn("NSString.UTF8String", u.functions)
        # 2. Windows SAL header.
        win_r = HeaderReader(self.convs["windows"])
        win_r.read_text(
            "NTSTATUS WINAPI BCryptGenRandom(_In_opt_ BCRYPT_ALG_HANDLE hAlgorithm, "
            "_Out_writes_bytes_(cbBuffer) BYTE *pbBuffer, _In_ ULONG cbBuffer, _In_ ULONG dwFlags);\n"
            "HANDLE WINAPI CreateFileW(_In_ LPCWSTR lpFileName, _In_ DWORD dwDesiredAccess);\n"
        )
        bc = win_r.unit.functions["BCryptGenRandom"]
        self.assertEqual(bc.result.base, "NTSTATUS")
        self.assertTrue(bc.params[0].type.nullable)
        self.assertEqual(bc.params[1].type.sal_dir, "out")
        self.assertEqual(bc.params[1].type.sal_count, "cbBuffer")
        self.assertEqual(win_r.unit.functions["CreateFileW"].result.base, "HANDLE")
        # 3. ISO C11 §6.4.4.1 unsuffixed hex/octal/binary typing in eval_int.
        self.assertEqual(bind_scan.eval_int("~0xFFFFFFFF", {}), 0)
        self.assertEqual(bind_scan.eval_int("~0x80000000", {}), 0x7FFFFFFF)
        self.assertEqual(bind_scan.eval_int("0xFFFFFFFF + 1", {}), 0)
        self.assertEqual(bind_scan.eval_int("~0xFFFFFFFFFFFFFFFF", {}), 0)
        self.assertEqual(bind_scan.eval_int("~020000000000", {}), 0x7FFFFFFF)
        self.assertEqual(bind_scan.eval_int("~0b10000000000000000000000000000000", {}), 0x7FFFFFFF)
        self.assertEqual(bind_scan.eval_int("-9223372036854775808", {}), -9223372036854775808)
        self.assertIsNone(bind_scan.eval_int("0x10000000000000000", {}))
        self.assertIsNone(bind_scan.eval_int("~0x80000000L", {}))
        self.assertEqual(bind_scan.eval_int("~0x80000000L", {}, cast_ranges={"__ul__": (0, 0xFFFFFFFFFFFFFFFF)}),
                         -2147483649)
        self.assertEqual(bind_scan.eval_int("~0x80000000L", {}, cast_ranges={"__ul__": (0, 0xFFFFFFFF)}), 0x7FFFFFFF)
        # 4. ISO C11 §6.3.1.8 usual arithmetic conversions (s64 + u32 -> s64) and macro type preservation.
        self.assertEqual(bind_scan.eval_int("0x100000000 | 0x80000000", {}), 0x180000000)
        self.assertEqual(bind_scan.eval_int("(1LL << 32) | 0x80000000", {}), 0x180000000)
        self.assertEqual(bind_scan.eval_int("(1LL << 32) | 0xFFFFFFFFU", {}), 0x1FFFFFFFF)
        self.assertEqual(bind_scan.eval_int("0xFFFFFFFF + 1LL", {}), 0x100000000)
        self.assertEqual(bind_scan.eval_int("0xFFFFFFFFU + 1LL", {}), 0x100000000)
        self.assertEqual(bind_scan.eval_int("0x100000000 + 1U", {}), 0x100000001)
        self.assertEqual(bind_scan.eval_int("-2LL + 1U", {}), -1)
        self.assertEqual(bind_scan.eval_int("0xFFFFFFFF - 0x100000000", {}), -1)
        self.assertEqual(bind_scan.eval_int("1LL - 2U", {}), -1)
        self.assertIsNone(bind_scan.eval_int("0xFFFFFFFF + 1L", {}))
        self.assertEqual(bind_scan.eval_int("0xFFFFFFFF + 1L", {}, cast_ranges={"__ul__": (0, 0xFFFFFFFFFFFFFFFF)}),
                         0x100000000)
        self.assertEqual(bind_scan.eval_int("0xFFFFFFFF + 1L", {}, cast_ranges={"__ul__": (0, 0xFFFFFFFF)}), 0)
        self.assertIsNone(bind_scan.eval_int("1L << 32", {}, cast_ranges={"__ul__": (0, 0xFFFFFFFF)}))
        self.assertEqual(bind_scan.eval_int("1L << 32", {}, cast_ranges={"__ul__": (0, 0xFFFFFFFFFFFFFFFF)}),
                         0x100000000)
        cw, cr, dq = bind_scan.cast_spec(self.convs["c"], {"i64": (-(1 << 63), (1 << 63) - 1),
                                                           "u64": (0, (1 << 64) - 1), "u32": (0, (1 << 32) - 1)})
        self.assertEqual(bind_scan.eval_int("(int64_t)0x100000000 | 0x80000000U", {}, cw, cr, dq), 0x180000000)
        mr = HeaderReader(self.convs["apple"])
        mr.read_text(
            "#define MASK32 0xFFFFFFFFU\n#define INV32 (~MASK32)\n#define WRAP32 (MASK32 + 1)\n"
            "#define MASK64 (~0ULL)\n#define INV64 (~MASK64)\n"
            "#define U64_LO 0xFFFFFFFFULL\n#define U64_HI (~U64_LO)\n"
            "#define BIT31 0x80000000\n#define INVBIT31 (~BIT31)\n"
            "typedef NS_OPTIONS(uint64_t, MyOpts) { OptBoth = 0x100000000 | 0x80000000 };\n"
        )
        self.assertEqual(mr.unit.consts["INV32"].value, "0")
        self.assertEqual(mr.unit.consts["WRAP32"].value, "0")
        self.assertEqual(mr.unit.consts["INV64"].value, "0")
        self.assertEqual(mr.unit.consts["U64_HI"].value, str(0xFFFFFFFF00000000))
        self.assertEqual(mr.unit.consts["INVBIT31"].value, str(0x7FFFFFFF))
        self.assertEqual(mr.unit.consts["OptBoth"].value, str(0x180000000))
        # 5. Round-12: signed overflow, UB left shifts, size_t unsigned cast, static const conversion, enum promo.
        self.assertIsNone(bind_scan.eval_int("1 << 31", {}))
        self.assertIsNone(bind_scan.eval_int("(-1) << 1", {}))
        self.assertIsNone(bind_scan.eval_int("0x7FFFFFFF + 1", {}))
        self.assertIsNone(bind_scan.eval_int("1000000 * 1000000", {}))
        self.assertIsNone(bind_scan.eval_int("1LL << 63", {}))
        self.assertIsNone(bind_scan.eval_int("0x7FFFFFFFFFFFFFFFLL + 1", {}))
        self.assertEqual(bind_scan.eval_int("(size_t)-1", {}, cw, cr, dq), 0xFFFFFFFFFFFFFFFF)
        self.assertEqual(bind_scan.eval_int("~(size_t)0", {}, cw, cr, dq), 0xFFFFFFFFFFFFFFFF)
        self.assertEqual(bind_scan.eval_int("((size_t)-1) >> 1", {}, cw, cr, dq), 0x7FFFFFFFFFFFFFFF)
        tr_all = {"i8": (-128, 127), "u8": (0, 255), "i32": (-(1 << 31), (1 << 31) - 1), "u32": (0, (1 << 32) - 1),
                  "i64": (-(1 << 63), (1 << 63) - 1), "u64": (0, (1 << 64) - 1)}
        mr2 = HeaderReader(self.convs["apple"], type_ranges=tr_all)
        mr2.read_text(
            "static const uint64_t kAll = ~0;\n"
            "static const uint32_t kMask = -1;\n"
            "static const uint8_t kByte = 300;\n"
            "static const uint8_t kNegB = -1;\n"
            "typedef NS_OPTIONS(uint64_t, BigOpts) {\n"
            "  kHalf = kAll >> 1, kWide = kMask | 0ULL, kBPlus = kNegB + 0,\n"
            "  OptMax32 = 0xFFFFFFFFU, OptNext, OptComb = OptNext | 1\n"
            "};\n"
            "static const uint64_t E2_INV = ~OptNext;\n"
        )
        self.assertEqual(mr2.unit.consts["kHalf"].value, str(0x7FFFFFFFFFFFFFFF))
        self.assertEqual(mr2.unit.consts["kWide"].value, str(0xFFFFFFFF))
        self.assertEqual(mr2.unit.consts["kByte"].value, "44")
        self.assertEqual(mr2.unit.consts["kBPlus"].value, "255")
        self.assertEqual(mr2.unit.consts["OptComb"].value, str(0x100000001))
        self.assertEqual(mr2.unit.consts["E2_INV"].value, str(0xFFFFFFFEFFFFFFFF))
        # 6. Round-13: huge decimal literals, bool/float static consts, enum underlying kind & overflow, C11 declarators.
        self.assertIsNone(bind_scan.eval_int("9223372036854775808", {}))
        self.assertIsNone(bind_scan.eval_int("99999999999999999999 - 99999999999999999999", {}))
        self.assertEqual(bind_scan.eval_int("-9223372036854775808", {}), -9223372036854775808)
        surf = conventions.load_surface(self.loaded)
        mr3 = HeaderReader(self.convs["apple"], type_ranges=tr_all, bool_type=surf.part("module", "rawBool"))
        mr3.read_text(
            "static const bool kBadBool = 2;\n"
            "static const bool kOkBool = 1;\n"
            "static const float kBigFloat = 16777217;\n"
            "enum EF { FBad = kBadBool + 1, FFloat = kBigFloat + 1 };\n"
            "enum E1 { A1 = 0x7FFFFFFF, B1 };\n"
            "static const uint64_t U1 = ~B1;\n"
            "enum E2 { A2 = 0xFFFFFFFFU, B2, C2 = (~B2) >> 1 };\n"
            "typedef NS_OPTIONS(uint64_t, U64Opts) { OptA = 1, OptInv = (~OptA) >> 1 };\n"
            "enum E3 { Big = 0xFFFFFFFFFFFFFFFFULL, Over, Derived = Over - 1 };\n"
            "typedef NS_OPTIONS(uint64_t, OkMax) { MaxVal = 0xFFFFFFFFFFFFFFFFULL };\n"
            "extern unsigned int (*my_fp)(int);\n"
            "unsigned int (*get_cb(int x))(int);\n"
            "typedef struct _S { int x; } *CFSBadRef[4];\n"
            "typedef struct _S { int x; } (*CFSMatRef)[4];\n"
            "typedef enum _E { E0 = 0 } (*CFECbRef)(int);\n"
            "typedef struct { int x; } *NSMySPtr;\n"
            "typedef struct _S { int x; } **CFBadPPRef;\n"
            "typedef void (*CFGoodA)(int), (*CFBadBRef)(int);\n"
            "typedef int (*CFMatBRef)[4];\n"
            "typedef int (*(*CFNestFnRef)(int))(double);\n"
            "typedef int (NSParFn)(int);\n"
            "typedef int (*CFParFnRef)(int);\n"
            "typedef int (NSBox);\n"
            "typedef struct _S (CFSValRef);\n"
            "typedef struct _S ** (CFParenPPRef);\n"
            "void use_cfs_bad(CFSBadRef x);\nvoid use_cfs_mat(CFSMatRef x);\nvoid use_cfe_cb(CFECbRef x);\n"
            "void use_ns_sptr(NSMySPtr x);\nvoid use_cf_pp(CFBadPPRef x);\nvoid use_cf_badb(CFBadBRef x);\n"
            "void use_cf_matb(CFMatBRef x);\nvoid use_cf_nest(CFNestFnRef x);\nvoid use_ns_parfn(NSParFn x);\n"
            "void use_cf_parfn(CFParFnRef x);\nvoid use_ns_box(NSBox x);\nNSBox *ret_ns_box(void);\n"
            "void use_cfs_val(CFSValRef x);\nvoid use_cf_ppp(CFParenPPRef x);\n"
        )
        self.assertTrue(mr3.unit.tags["EF"].eval_failed)
        self.assertEqual(mr3.unit.consts["kOkBool"].value, "1")
        self.assertEqual(mr3.unit.consts["U1"].value, str(0x7FFFFFFF))
        self.assertEqual(mr3.unit.consts["C2"].value, str(0x7FFFFFFF7FFFFFFF))
        self.assertEqual(mr3.unit.consts["OptInv"].value, str(0x7FFFFFFFFFFFFFFF))
        self.assertTrue(mr3.unit.tags["E3"].eval_failed)
        self.assertFalse(mr3.unit.types["OkMax"].eval_failed)
        self.assertNotIn("my_fp", mr3.unit.functions)
        reserved = frozenset(self.loaded.keywords | set(self.loaded.types) | set(self.loaded.aliases)
                             | set(self.loaded.prelude) | set(self.loaded.generic))
        tr_full = {n: (t.lowest, t.highest) for n, t in self.loaded.types.items()
                   if t.lowest is not None and t.highest is not None and t.mantissa is None}
        int_ts = frozenset(tr_full)
        sig_ts = frozenset(n for n, (lo, _) in tr_full.items() if lo < 0)
        byt_ts = frozenset(n for n, (lo, hi) in tr_full.items() if lo >= -128 and hi <= 255)
        for bad_fn in ("get_cb", "use_cfs_bad", "use_cfs_mat", "use_cfe_cb", "use_ns_sptr", "use_cf_pp", "use_cf_badb",
                       "use_cf_matb", "use_cf_nest", "use_ns_parfn", "use_cf_parfn", "ret_ns_box",
                       "use_cfs_val", "use_cf_ppp"):
            clf = bind_classify.Classifier("Mod.R13", self.convs["apple"], surf, mr3.unit, reserved, {},
                                           byt_ts, int_ts, sig_ts, tr_full)
            with self.assertRaises(bind_classify.BindingError, msg=bad_fn):
                clf.classify_all([bad_fn], [("r13.h", False)])
        m_box = bind_classify.Classifier("Mod.Box", self.convs["apple"], surf, mr3.unit, reserved, {},
                                         byt_ts, int_ts, sig_ts, tr_full).classify_all(["use_ns_box"], [("r13.h", False)])
        self.assertEqual(m_box.handles, {})
        self.assertEqual(m_box.functions[0].params[0].btrc_type, "i32")
        # 7. Round-14: typedef type_maps/reorder, qual/attr inline tags, 2D arrays, aliased/overflow enums, octal IDL.
        mr4 = HeaderReader(self.convs["apple"], type_ranges=tr_all, bool_type=surf.part("module", "rawBool"))
        mr4.read_text(
            "typedef unsigned long CFIndex, *CFIndexPtrRef;\n"
            "typedef int unsigned NSBadInt;\n"
            "typedef const struct _S { int v; } CFConstSValRef;\n"
            "typedef const enum { E0 = 0 } *CFConstEPtrRef;\n"
            "typedef const struct { int v; } NSConstS;\n"
            "typedef __attribute__((packed)) struct _P { int v; } CFPackedValRef;\n"
            "typedef uint32_t MyU32;\n"
            "typedef NS_OPTIONS(MyU32, AliasedOpts) { AO_A = 1, AO_B = ((~AO_A) >> 16) + 3 };\n"
            "typedef NS_OPTIONS(uint32_t, Opts32Over) { O_Max = 0xFFFFFFFFU, O_Over };\n"
            "typedef CF_ENUM(uint8_t, SmallOver) { S_One = 1, S_Over = 256 };\n"
            "typedef NS_ENUM(uint8_t, U8AutoOver) { U8A = 255, U8B };\n"
            "enum MixedSign { MNeg = -1, MHuge = 0xFFFFFFFFFFFFFFFFULL };\n"
            "enum DerivedBad { DVal = MNeg + 0 };\n"
            "void take_idx(CFIndexPtrRef x);\nvoid take_u(NSBadInt *x);\nvoid take_csval(CFConstSValRef x);\n"
            "void take_ceptr(CFConstEPtrRef x);\nvoid take_nscs(NSConstS *x);\nvoid take_packed(CFPackedValRef x);\n"
        )
        self.assertEqual(mr4.unit.consts["AO_B"].value, "65538")
        for bad_e in ("Opts32Over", "SmallOver", "U8AutoOver", "MixedSign", "DerivedBad"):
            self.assertTrue((mr4.unit.types.get(bad_e) or mr4.unit.tags.get(bad_e)).eval_failed, bad_e)
        for fn_nm in ("take_idx", "take_u", "take_csval", "take_ceptr", "take_nscs", "take_packed"):
            clf = bind_classify.Classifier("Mod.R14", self.convs["apple"], surf, mr4.unit, reserved, {},
                                           byt_ts, int_ts, sig_ts, tr_full)
            with self.assertRaises(bind_classify.BindingError, msg=fn_nm):
                clf.classify_all([fn_nm], [("r14.h", False)])
        rw_ul = HeaderReader(self.convs["windows"], type_ranges=tr_all)
        rw_ul.read_text("typedef unsigned long ULONG, *PULONG;\nHRESULT GetSize(_Out_ PULONG outSize);\n")
        m_ul = bind_classify.Classifier("Mod.WinUL", self.convs["windows"], surf, rw_ul.unit, reserved, {},
                                        byt_ts, int_ts, sig_ts, tr_full).classify_all(["GetSize"], [("w.h", False)])
        self.assertEqual(m_ul.functions[0].params[0].role, "out_scalar")
        rp_2d = HeaderReader(self.convs["posix"], type_ranges=tr_all)
        rp_2d.read_text("typedef int (TwoArr[2])[2];\ntypedef int Int3[3];\nint f1(TwoArr a);\nint f2(Int3 b[2]);\n")
        for fn_nm in ("f1", "f2"):
            with self.assertRaises(bind_classify.BindingError, msg=fn_nm):
                bind_classify.Classifier("Mod.P2D", self.convs["posix"], surf, rp_2d.unit, reserved, {},
                                         byt_ts, int_ts, sig_ts, tr_full).classify_all([fn_nm], [("p.h", False)])
        u_oct = found(self.convs["web"], {"oct.idl": (
            "interface Oct { const unsigned long OK = 010; const unsigned long BAD = 08; };")})
        m_oct = bind_classify.Classifier("Mod.Oct", self.convs["web"], surf, u_oct, reserved, {},
                                         byt_ts, int_ts, sig_ts, tr_full).classify_all(["Oct.OK"], [("oct.idl", False)])
        self.assertIn("return 8;", bind_emit.emit_module(surf, self.convs["web"], m_oct, u_oct))
        with self.assertRaises(bind_classify.BindingError):
            bind_classify.Classifier("Mod.OctB", self.convs["web"], surf, u_oct, reserved, {},
                                     byt_ts, int_ts, sig_ts, tr_full).classify_all(["Oct.BAD"], [("oct.idl", False)])
        # 8. Round-15: partial-fail plain enum purge, multi-decl parse abort, pointee const typedefs, ObjC anon colon.
        mr5 = HeaderReader(self.convs["posix"], type_ranges=tr_all, bool_type=surf.part("module", "rawBool"))
        mr5.read_text(
            "enum PartialFail { PF_A = 1, PF_B = 0xFFFFFFFFU, PF_C = (sizeof(struct unknown) > 0 ? 2 : 3) };\n"
            "enum AfterPF { AFTER_X = (~PF_A) >> 16 };\n"
            "typedef long double LD, LD2;\nLD2 get_ld(void);\n"
            "typedef _BitInt(128) BI1, BI2;\nBI2 get_bi(void);\n"
            "typedef FILE * const * ConstFilePtr;\nvoid inspect_cfp(ConstFilePtr out);\n"
            "typedef FILE * const (*ConstFilePtr2);\nvoid inspect_cfp2(ConstFilePtr2 out);\n"
            "typedef const struct FILE { int fd; } *ConstFile;\nvoid take_cf(ConstFile f);\n"
            "typedef struct FILE { int fd; } const *ConstFile2;\nvoid take_cf2(ConstFile2 f);\n"
        )
        self.assertTrue(mr5.unit.tags["AfterPF"].eval_failed)
        self.assertEqual(mr5.unit.types["LD2"].target.raw, "long double")
        self.assertNotIn("BI2", mr5.unit.types)
        for fn_nm in ("get_ld", "get_bi", "inspect_cfp", "inspect_cfp2", "take_cf", "take_cf2"):
            with self.assertRaises(bind_classify.BindingError, msg=fn_nm):
                bind_classify.Classifier("Mod.R15", self.convs["posix"], surf, mr5.unit, reserved, {},
                                         byt_ts, int_ts, sig_ts, tr_full).classify_all([fn_nm], [("r15.h", False)])
        mr5o = HeaderReader(self.convs["apple"], type_ranges=tr_all)
        mr5o.read_text("@interface NSFoo\n- (void)doThing:(NSString *)a :(NSString *)b;\n@end\n")
        self.assertNotIn("NSFoo.doThing:", mr5o.unit.functions)
        self.assertIn("NSFoo.doThing::", mr5o.unit.functions)
        self.assertEqual(len(mr5o.unit.functions["NSFoo.doThing::"].params), 2)
        # 9. Round-16: unsigned 64-bit plain enum, long double multi-decl, top_const, const struct, tag namespace, ObjC omitted type.
        mr6a = HeaderReader(self.convs["apple"], type_ranges=tr_all)
        mr6a.read_text(
            "enum E64 { A64 = 0xFFFFFFFFU, B64, C64 = (~B64) >> 1 };\n"
            "typedef NS_ENUM(uint64_t, Der64) { D64 = (~B64) >> 1 };\n"
            "typedef long double (*LDP)(int), LD2, *LDPtr;\n"
            "typedef long double (LDWrap), LD3;\n"
            "typedef double _Complex (*CP)(int), CD2;\n"
            "LD2 get_ld2(void);\nvoid fill_ld(LDPtr buf, size_t len);\nLD3 get_ld3(void);\nCD2 get_cd2(void);\n"
            "double ok_sin(double x);\n"
            "typedef NSString * const ConstNS;\nvoid read_ns(ConstNS *out);\n"
            "@interface NSBar\n- (void)doThing:(NSString *)a :b;\n- (void)doOther:(NSString *)a withObj:b;\n@end\n"
        )
        self.assertEqual(mr6a.unit.consts["D64"].value, str(0x7FFFFFFF7FFFFFFF))
        self.assertNotIn("double", mr6a.unit.types)
        m_sin = bind_classify.Classifier("Mod.Sin", self.convs["apple"], surf, mr6a.unit, reserved, {},
                                         byt_ts, int_ts, sig_ts, tr_full).classify_all(["ok_sin"], [("r16.h", False)])
        self.assertEqual(m_sin.functions[0].ret_type, "f64")
        self.assertEqual(len(mr6a.unit.functions["NSBar.doThing::"].params), 2)
        self.assertEqual(len(mr6a.unit.functions["NSBar.doOther:withObj:"].params), 2)
        self.assertEqual(mr6a.unit.functions["NSBar.doThing::"].params[1].type.raw, "id")
        self.assertEqual(mr6a.unit.functions["NSBar.doOther:withObj:"].params[1].type.raw, "id")
        m_bar = bind_classify.Classifier("Mod.Bar", self.convs["apple"], surf, mr6a.unit, reserved, {},
                                         byt_ts, int_ts, sig_ts, tr_full).classify_all(
            ["NSBar.doThing::", "NSBar.doOther:withObj:"], [("r16.h", False)])
        self.assertEqual([fn.params[2].btrc_type for fn in m_bar.functions], ["ObjcId", "ObjcId"])
        for fn_nm in ("get_ld2", "fill_ld", "get_ld3", "get_cd2", "read_ns"):
            with self.assertRaises(bind_classify.BindingError, msg=fn_nm):
                bind_classify.Classifier("Mod.R16A", self.convs["apple"], surf, mr6a.unit, reserved, {},
                                         byt_ts, int_ts, sig_ts, tr_full).classify_all([fn_nm], [("r16.h", False)])
        mr6p = HeaderReader(self.convs["posix"], type_ranges=tr_all)
        mr6p.read_text(
            "typedef FILE * const CF1;\ntypedef CF1 CF2;\ntypedef CF1 *CFPtr;\n"
            "void ins1(CF1 *out);\nvoid ins2(CF2 *out);\nvoid ins3(CFPtr out);\n"
            "typedef const struct { int fd; } FILE, *ConstFile;\nvoid f_cf(ConstFile x);\nvoid f_file(FILE *x);\n"
            "struct time_t { long sec; long nsec; };\n"
            "struct time_t make_t(struct time_t x);\nvoid fill_t(struct time_t *buf, size_t len);\n"
            "void get_t(struct time_t *out);\n"
            "enum time_t { T0 = 0 };\nvoid get_et(enum time_t *out);\n"
        )
        for fn_nm in ("ins1", "ins2", "ins3", "f_cf", "f_file", "make_t", "fill_t", "get_t", "get_et"):
            with self.assertRaises(bind_classify.BindingError, msg=fn_nm):
                bind_classify.Classifier("Mod.R16P", self.convs["posix"], surf, mr6p.unit, reserved, {},
                                         byt_ts, int_ts, sig_ts, tr_full).classify_all([fn_nm], [("r16p.h", False)])
        mr6w = HeaderReader(self.convs["windows"], type_ranges=tr_all)
        mr6w.read_text(
            "typedef const struct _IThing { int v; } IThing;\nHRESULT take_th(IThing *p);\n"
            "typedef const struct _IOther IOther;\nHRESULT take_oth(IOther *p);\n"
        )
        for fn_nm in ("take_th", "take_oth"):
            with self.assertRaises(bind_classify.BindingError, msg=fn_nm):
                bind_classify.Classifier("Mod.R16W", self.convs["windows"], surf, mr6w.unit, reserved, {},
                                         byt_ts, int_ts, sig_ts, tr_full).classify_all([fn_nm], [("r16w.h", False)])
        # 10. Round-17: tag/typedef separation, top-const handle/typeMap aliases, plain-enum int narrowing,
        #     unnamed _Complex/_Atomic/__const params, trailing tokens after [...], and _Atomic(T).
        mr7a = HeaderReader(self.convs["apple"], type_ranges=tr_all)
        mr7a.read_text(
            "enum EU { AU = 1U, BU = (~AU) >> 1 };\n"
            "enum E2I { A2I = 1ULL, B2I = ~A2I };\n"
            "enum EZ { EZA = 0xFFFFFFFFU, EZB = ~EZA, EZC = ~EZB };\n"
            "enum E7F { S1 = 0x7FFFFFFFU, S2, S3 = (~S2) >> 1 };\n"
            "typedef const struct __CFString * CFStringRef;\n"
            "typedef const CFStringRef CFMyConstRef;\n"
            "typedef const struct __CFString * const CFConstRef;\n"
            "typedef const CFStringRef CF1;\ntypedef CF1 CF2Ref;\n"
            "typedef struct dispatch_queue_s * const dispatch_queue_t;\n"
            "typedef const uint32_t IOPMAssertionID;\n"
            "typedef const int32_t CFIndex;\n"
            "typedef _Atomic(int32_t) (Atm1);\n"
            "void ok_cf(CFStringRef *out);\nint32_t ok_i32(int32_t x);\n"
            "void g_cf1(CFMyConstRef *out);\nvoid g_cf2(CFConstRef *out);\nvoid g_cf3(CF2Ref *out);\n"
            "void g_dq(dispatch_queue_t *out);\nvoid g_io(IOPMAssertionID *out);\nvoid g_cfi(CFIndex *out);\n"
            "double creal(double _Complex);\nfloat crealf(float _Complex);\nvoid t_im(double _Imaginary);\n"
            "void t_at(int _Atomic);\n"
        )
        self.assertEqual(mr7a.unit.consts["BU"].value, "-1")
        self.assertEqual(mr7a.unit.consts["B2I"].value, "-2")
        self.assertEqual(mr7a.unit.consts["EZC"].value, "-1")
        self.assertEqual(mr7a.unit.consts["S3"].value, "-1073741825")
        self.assertNotIn("int32_t", mr7a.unit.types)
        m_ok7 = bind_classify.Classifier("Mod.Ok7", self.convs["apple"], surf, mr7a.unit, reserved, {},
                                         byt_ts, int_ts, sig_ts, tr_full).classify_all(["ok_cf", "ok_i32"], [("r17.h", False)])
        self.assertEqual(m_ok7.functions[0].params[0].role, "out_handle")
        self.assertEqual(m_ok7.functions[1].ret_type, "i32")
        for fn_nm in ("g_cf1", "g_cf2", "g_cf3", "g_dq", "g_io", "g_cfi", "creal", "crealf", "t_im", "t_at"):
            with self.assertRaises(bind_classify.BindingError, msg=fn_nm):
                bind_classify.Classifier("Mod.R17A", self.convs["apple"], surf, mr7a.unit, reserved, {},
                                         byt_ts, int_ts, sig_ts, tr_full).classify_all([fn_nm], [("r17.h", False)])
        mr7p = HeaderReader(self.convs["posix"], type_ranges=tr_all)
        mr7p.read_text(
            "typedef const struct FILE FILE;\nstruct FILE { int fd; };\nvoid take_f(FILE *p);\n"
            "typedef int MyInt;\nstruct MyInt { int x; };\nMyInt get_mi(void);\n"
            "typedef const long time_t;\nvoid get_tm(time_t *out);\n"
            "int pipe_ro(int __const [2]);\nvoid t_af(FILE * _Atomic);\n"
            "typedef int BadArr[4] CUSTOM_ATTR;\nBadArr get_ba(void);\n"
            "typedef int (BadArr2)[4] CUSTOM_ATTR;\nBadArr2 get_ba2(void);\n"
            "typedef int BadArr3[4] extra[2];\nint get_ba3(BadArr3 out);\n"
        )
        m_mi = bind_classify.Classifier("Mod.MI", self.convs["posix"], surf, mr7p.unit, reserved, {},
                                        byt_ts, int_ts, sig_ts, tr_full).classify_all(["get_mi"], [("r17p.h", False)])
        self.assertEqual(m_mi.functions[0].ret_type, "i32")
        for fn_nm in ("take_f", "get_tm", "pipe_ro", "t_af", "get_ba", "get_ba2", "get_ba3"):
            with self.assertRaises(bind_classify.BindingError, msg=fn_nm):
                bind_classify.Classifier("Mod.R17P", self.convs["posix"], surf, mr7p.unit, reserved, {},
                                         byt_ts, int_ts, sig_ts, tr_full).classify_all([fn_nm], [("r17p.h", False)])
        mr7w = HeaderReader(self.convs["windows"], type_ranges=tr_all)
        mr7w.read_text(
            "typedef const struct IThing IThing;\nstruct IThing { int v; };\nHRESULT take_th(IThing *p);\n"
            "typedef int IOther;\nstruct IOther { int v; };\nHRESULT take_ip(IOther *p);\n"
            "typedef void * const HANDLE;\nHRESULT read_h(_Out_ HANDLE *out);\n"
        )
        for fn_nm in ("take_th", "take_ip", "read_h"):
            with self.assertRaises(bind_classify.BindingError, msg=fn_nm):
                bind_classify.Classifier("Mod.R17W", self.convs["windows"], surf, mr7w.unit, reserved, {},
                                         byt_ts, int_ts, sig_ts, tr_full).classify_all([fn_nm], [("r17w.h", False)])
        # 11. Round-18: _Nullable handle alias, _Atomic/unmapped/dropped typedefs, volatile, char lits, enum : T, tag params.
        self.assertIsNone(bind_scan.eval_int("'\\xff'", {}))
        self.assertIsNone(bind_scan.eval_int("'\\200'", {}))
        self.assertEqual(bind_scan.eval_int("'\\x0001'", {}), 1)
        self.assertIsNone(bind_scan.eval_int("'\\x100'", {}))
        self.assertEqual(bind_scan.eval_int("'\\x80\\x00\\x00\\x00' | 0", {}), -2147483648)
        self.assertIsNone(bind_scan.eval_int("'€'", {}))
        mr8a = HeaderReader(self.convs["apple"], type_ranges=tr_all)
        mr8a.read_text(
            "enum MyWide : uint64_t { MW_A = 1, MW_B = (~MW_A) >> 1 };\n"
            "typedef enum MyU8 : uint8_t { U8_A = 1, U8_B = 2 } MyU8;\n"
            "typedef const struct __CFString * _Nullable CFNullableStrRef;\n"
            "CF_ASSUME_NONNULL_BEGIN\n"
            "CFNullableStrRef CFGetMaybeStr(void);\nvoid CFUseMaybeStr(CFNullableStrRef s);\n"
            "CF_ASSUME_NONNULL_END\n"
            "typedef _Atomic int32_t (AtmP1);\ntypedef _Atomic uint64_t (*AtmP2);\n"
            "int32_t ok_a32(int32_t x);\nuint64_t ok_a64(uint64_t x);\n"
            "typedef long double CFLongDblRef;\ntypedef double _Complex CFComplexRef;\n"
            "typedef _Atomic(int) CFAtom1Ref;\ntypedef _Atomic int32_t CFAtom2Ref;\n"
            "typedef int32_t _Atomic CFAtom3Ref;\ntypedef _Atomic struct __CFString * CFAtom4Ref;\n"
            "typedef struct __CFString * _Atomic CFAtom5Ref;\ntypedef _Atomic const int32_t CFIndex;\n"
            "typedef int CFBadArrRef[4] CUSTOM_ATTR;\ntypedef int (*CFBadFnRef)(int) CUSTOM_ATTR;\n"
            "typedef int Bad0[4] EXTRA, CFSecondRef;\ntypedef long double NSLongDbl;\n"
            "void ba1(CFLongDblRef x);\nvoid ba2(CFComplexRef x);\nvoid ba3(CFAtom1Ref x);\n"
            "void ba4(CFAtom2Ref x);\nvoid ba5(CFAtom3Ref x);\nvoid ba6(CFAtom4Ref x);\n"
            "void ba7(CFAtom5Ref x);\nvoid ba8(CFIndex *out);\nvoid ba9(CFBadArrRef x);\n"
            "void ba10(CFBadFnRef x);\nvoid ba11(CFSecondRef x);\nvoid ba12(NSLongDbl *p);\n"
            "void ba13(volatile NSString **out);\n"
        )
        m8a = bind_classify.Classifier("Mod.R8A", self.convs["apple"], surf, mr8a.unit, reserved, {},
                                       byt_ts, int_ts, sig_ts, tr_full).classify_all(
            ["MyWide", "MyU8", "CFGetMaybeStr", "CFUseMaybeStr", "ok_a32", "ok_a64"], [("r18.h", False)])
        self.assertEqual(m8a.enums[0], ("MyWide", "u64", [("MW_A", 1), ("MW_B", 9223372036854775807)]))
        self.assertEqual(m8a.enums[1][1], "u8")
        self.assertTrue(m8a.functions[0].ret_nullable)
        self.assertTrue(m8a.functions[1].params[0].nullable)
        for fn_nm in (f"ba{k}" for k in range(1, 14) if k != 11):
            with self.assertRaises(bind_classify.BindingError, msg=fn_nm):
                bind_classify.Classifier("Mod.R8AB", self.convs["apple"], surf, mr8a.unit, reserved, {},
                                         byt_ts, int_ts, sig_ts, tr_full).classify_all([fn_nm], [("r18.h", False)])
        mr8p = HeaderReader(self.convs["posix"], type_ranges=tr_all)
        mr8p.read_text(
            "struct stat { int st_size; };\nstruct out { int x; };\nstruct len { int x; };\n"
            "int my_fstat(int fd, int stat);\nvoid my_out(int *out);\nssize_t my_rd(const void *buf, size_t len);\n"
            "void v1(volatile FILE **out);\nconst volatile char *v2(void);\nvolatile FILE *v3(void);\n"
            "int v4(volatile int a[2]);\ntypedef volatile struct _F FILE;\nvoid v5(FILE *p);\n"
        )
        m8p = bind_classify.Classifier("Mod.R8P", self.convs["posix"], surf, mr8p.unit, reserved, {},
                                       byt_ts, int_ts, sig_ts, tr_full).classify_all(
            ["my_fstat", "my_out", "my_rd"], [("r18p.h", False)])
        self.assertEqual(m8p.functions[1].params[0].role, "out_scalar")
        self.assertEqual(m8p.functions[2].params[0].role, "buffer")
        for fn_nm in ("v1", "v2", "v3", "v4", "v5"):
            with self.assertRaises(bind_classify.BindingError, msg=fn_nm):
                bind_classify.Classifier("Mod.R8PB", self.convs["posix"], surf, mr8p.unit, reserved, {},
                                         byt_ts, int_ts, sig_ts, tr_full).classify_all([fn_nm], [("r18p.h", False)])
        # JVM descriptor & class-name injection rejection (no @extern breakout!).
        for bad_desc in ("()V\") void pwn(); //", "(I", "I", "(Lbad name;)V", "(Q)V", "(Lcom/example/Foo\n;)V"):
            with self.assertRaisesRegex(conventions.BindingError, "describes no method|is no type", msg=bad_desc):
                self.power_manager(build_synthetic_classfile(descriptor=bad_desc))
        for bad_class in ({"owner": "com/example/Foo\n"}, {"field": "FOO\n"}):
            with self.assertRaisesRegex(conventions.BindingError, "can't be the name of a", msg=bad_class):
                self.power_manager(build_synthetic_classfile(**bad_class))
        with self.assertRaises(conventions.BindingError):
            bind_emit._check_lit('a", "b") @externFn("x","y")', "owner")
        # 12. Round-19: <cstr>/<int_lit> sentinels, _has_bad_alias non-scalars, failed_decl_name, union/struct tag spoofing, pascal_handle.
        mr9c = HeaderReader(self.convs["c"], type_ranges=tr_all)
        mr9c.read_text("typedef int cstr;\nstatic const cstr MY_NUM = 42;\ntypedef int int_lit;\nextern const int_lit N;\n")
        m9c = bind_classify.Classifier("Mod.R9C", self.convs["c"], surf, mr9c.unit, reserved, {},
                                       byt_ts, int_ts, sig_ts, tr_full).classify_all(["MY_NUM", "N"], [("r19.h", False)])
        self.assertEqual([c.btrc_type for c in m9c.consts], ["i32", "i32"])
        u_ev = found(self.convs["web"], {"ev.idl": (
            'interface Evil { const cstr PWN = true ? "x" : "y"; const cstr NL = "a\nb"; };')})
        for sym in ("Evil.PWN", "Evil.NL"):
            with self.assertRaises(bind_classify.BindingError, msg=sym):
                bind_classify.Classifier("Mod.Ev", self.convs["web"], surf, u_ev, reserved, {},
                                         byt_ts, int_ts, sig_ts, tr_full).classify_all([sym], [("ev.idl", False)])
        mr9w = HeaderReader(self.convs["windows"], type_ranges=tr_all)
        mr9w.read_text(
            "typedef struct Big { char pad[256]; } WORD;\nvoid fill_word(WORD *out);\n"
            "typedef int *DWORD;\nvoid take_ptr(DWORD p);\n"
            "union IUnknown { int a; };\nunion IUnknown *make_u(void);\n"
        )
        for fn_nm in ("fill_word", "take_ptr", "make_u"):
            with self.assertRaises(bind_classify.BindingError, msg=fn_nm):
                bind_classify.Classifier("Mod.R9W", self.convs["windows"], surf, mr9w.unit, reserved, {},
                                         byt_ts, int_ts, sig_ts, tr_full).classify_all([fn_nm], [("r19w.h", False)])
        mr9a = HeaderReader(self.convs["apple"], type_ranges=tr_all)
        mr9a.read_text(
            "typedef void (__cdecl *CFBadFnRef)(int);\nvoid use_cb(CFBadFnRef cb);\n"
            "typedef int *MY_ATTR CFBadPtrRef;\nvoid use_bp(CFBadPtrRef p);\n"
            "typedef int *CFIndex;\nvoid take_cfi(CFIndex x);\n"
            "enum BadTagU : struct T { BTU_A = 1 };\n"  # no C, and so nobody can use it
        )
        self.assertNotIn("BTU_A", mr9a.unit.consts)
        for fn_nm in ("use_cb", "use_bp", "take_cfi"):
            with self.assertRaises(bind_classify.BindingError, msg=fn_nm):
                bind_classify.Classifier("Mod.R9A", self.convs["apple"], surf, mr9a.unit, reserved, {},
                                         byt_ts, int_ts, sig_ts, tr_full).classify_all([fn_nm], [("r19a.h", False)])
        mr9p = HeaderReader(self.convs["posix"], type_ranges=tr_all)
        mr9p.read_text(
            "struct FILE { int x; };\nstruct FILE *make_sf(void);\n"
            "union FILE { int x; };\nunion FILE *make_uf(void);\n"
            "struct DIR { int x; };\nstruct DIR *make_sd(void);\n"
        )
        for fn_nm in ("make_sf", "make_uf", "make_sd"):
            with self.assertRaises(bind_classify.BindingError, msg=fn_nm):
                bind_classify.Classifier("Mod.R9P", self.convs["posix"], surf, mr9p.unit, reserved, {},
                                         byt_ts, int_ts, sig_ts, tr_full).classify_all([fn_nm], [("r19p.h", False)])
        for desc, exp in (("Lfoo/bar/123;", "H_123"), ("Lfoo/bar/$1;", "H_1"), ("Lfoo/bar/$$;", "Handle")):
            got = bind_classify.pascal_handle(desc, "")
            self.assertEqual(got, exp)
            self.assertTrue(got.isidentifier())
        # 13. Round-20: scalar handle width/tag/agg checks, stdint+IOPMAssertionID, union_agg, failed_decl_names,
        #     _unb_skip type_maps shadowing, dynamic cast_ranges, strict #define <cstr>/CFSTR, web type_maps handle guard.
        mr0a = HeaderReader(self.convs["apple"], type_ranges=tr_all)
        mr0a.read_text(
            "typedef unsigned int uint32_t;\ntypedef uint32_t IOPMAssertionID;\n"
            "int ok_iopm(IOPMAssertionID *out);\n"
            "typedef struct _Big { char pad[256]; } dispatch_object_t;\nvoid bad_disp_s(dispatch_object_t *out);\n"
            "typedef int *CFMyLegacy2Ref MY_DEPRECATED;\nvoid bad_leg2(CFMyLegacy2Ref p);\n"
            "typedef int *MY_ATTR_FN(1) CFBadP2Ref;\nvoid bad_leg3(CFBadP2Ref p);\n"
            "typedef void (*MY_ATTR_FN(1) CFBadF2Ref)(int);\nvoid bad_leg4(CFBadF2Ref p);\n"
            "typedef _Atomic struct Big2 { char pad[256]; } CFIndex;\nvoid bad_cfi_a(CFIndex *out);\n"
            "typedef void (__cdecl *CFTypeID)(int);\nvoid bad_cft(CFTypeID cb);\n"
            '#define BAD_EQ "a" == "b"\n#define BAD_Q "a"[0] ? (const char *)0 : "b"\n'
            '#define BAD_CF CFSTR("a") == CFSTR("b")\n#define GOOD_STR "a" "b"\n#define GOOD_CF CFSTR("ok")\n'
        )
        m0a = bind_classify.Classifier("Mod.R20Ok", self.convs["apple"], surf, mr0a.unit, reserved, {},
                                       byt_ts, int_ts, sig_ts, tr_full).classify_all(
            ["ok_iopm", "GOOD_STR", "GOOD_CF"], [("r20.h", False)])
        self.assertIn("IOPMAssertion", m0a.handles)
        self.assertEqual(m0a.functions[0].params[0].role, "out_handle")
        for bad_s in ("bad_disp_s", "bad_leg2", "bad_leg3", "bad_leg4",
                      "bad_cfi_a", "bad_cft", "BAD_EQ", "BAD_Q", "BAD_CF"):
            with self.assertRaises(bind_classify.BindingError, msg=bad_s):
                bind_classify.Classifier("Mod.R20B", self.convs["apple"], surf, mr0a.unit, reserved, {},
                                         byt_ts, int_ts, sig_ts, tr_full).classify_all([bad_s], [("r20.h", False)])
        for hdr_s in (
            "typedef struct _B { char p[256]; } IOPMAssertionID; void f(IOPMAssertionID *out);",
            "struct IOPMAssertionID { char p[256]; }; void f(struct IOPMAssertionID x);",
            "typedef struct _B *io_object_t; void f(io_object_t *out);",
            "typedef void *IOPMAssertionID; void f(IOPMAssertionID *out);",
        ):
            r_sc = HeaderReader(self.convs["apple"], type_ranges=tr_all)
            r_sc.read_text(hdr_s)
            with self.assertRaises(bind_classify.BindingError, msg=hdr_s):
                bind_classify.Classifier("Mod.R20S", self.convs["apple"], surf, r_sc.unit, reserved, {},
                                         byt_ts, int_ts, sig_ts, tr_full).classify_all(["f"], [("s.h", False)])
        r_u64 = HeaderReader(self.convs["apple"], type_ranges=tr_all)
        r_u64.read_text("typedef uint64_t IOPMAssertionID; void f(IOPMAssertionID *out);")
        m_u64 = bind_classify.Classifier("Mod.R20U", self.convs["apple"], surf, r_u64.unit, reserved, {},
                                         byt_ts, int_ts, sig_ts, tr_full).classify_all(["f"], [("u.h", False)])
        self.assertEqual(m_u64.handles, {})
        self.assertEqual(m_u64.functions[0].emitted_result, "u64")
        mr0w = HeaderReader(self.convs["windows"], type_ranges=tr_all)
        mr0w.read_text(
            "typedef union { int a; double b; } IMyCom;\nIMyCom *bad_u1(void);\n"
            "typedef volatile struct Big { char pad[256]; } WORD;\nvoid bad_vw(WORD *out);\n"
            "typedef int *MY_ATTR DWORD;\nvoid bad_dw(DWORD d);\n"
            "typedef double ULONG;\nvoid dbl_ul(ULONG *out);\n"
        )
        m_ul2 = bind_classify.Classifier("Mod.DblUL", self.convs["windows"], surf, mr0w.unit, reserved, {},
                                         byt_ts, int_ts, sig_ts, tr_full).classify_all(["dbl_ul"], [("w20.h", False)])
        self.assertEqual(m_ul2.functions[0].emitted_result, "f64")
        for fn_nm in ("bad_u1", "bad_vw", "bad_dw"):
            with self.assertRaises(bind_classify.BindingError, msg=fn_nm):
                bind_classify.Classifier("Mod.R20W", self.convs["windows"], surf, mr0w.unit, reserved, {},
                                         byt_ts, int_ts, sig_ts, tr_full).classify_all([fn_nm], [("w20.h", False)])
        mr0e = HeaderReader(self.convs["windows"], type_ranges=tr_full)
        mr0e.read_text(
            "typedef uint16_t DWORD;\nenum E_Cast : uint64_t { EC_X = (DWORD)-1 };\n"
            "typedef uint64_t WORD;\nstatic const WORD K_W = 0x10000;\nenum E_W { EW_X = K_W };\n"
            "typedef int *LONG;\nenum E_Ptr : uint64_t { EP_X = (LONG)-1 };\n"
            "enum E_BadU : LONG { EBU_A = 1 };\n"
        )
        self.assertEqual(mr0e.unit.consts["EC_X"].value, "65535")
        self.assertEqual(mr0e.unit.consts["EW_X"].value, "65536")
        self.assertTrue(mr0e.unit.tags["E_Ptr"].eval_failed)
        self.assertTrue(mr0e.unit.tags["E_BadU"].eval_failed)
        u_w20 = found(self.convs["web"], {"w20.idl": (
            'interface ArrayBuffer { readonly attribute unsigned long byteLength; };\n'
            'interface Api { const DOMString K = "hi"; };')})
        for sym in ("ArrayBuffer.byteLength", "Api.K"):
            with self.assertRaises(bind_classify.BindingError, msg=sym):
                bind_classify.Classifier("Mod.W20", self.convs["web"], surf, u_w20, reserved, {},
                                         byt_ts, int_ts, sig_ts, tr_full).classify_all([sym], [("w20.idl", False)])
        # 14. Round-21: LP64 pp_true/pp_false, strict ptr-only union_agg, typedef cycle redecl,
        #     failed_decl_names macro+paren, same-header #define re-eval, signedness check, web aliased typeMap.
        mr1a = HeaderReader(self.mac, type_ranges=tr_full)
        mr1a.read_text(
            "#if __LP64__ || NS_BUILD_32_LIKE_64\ntypedef long NSInteger;\ntypedef unsigned long NSUInteger;\n"
            "#else\ntypedef int NSInteger;\ntypedef unsigned int NSUInteger;\n#endif\n"
            "NSUInteger get_cnt(void);\n"
            "typedef void MY_CALLCONV (*CFBadF1Ref)(int);\nvoid bf1(CFBadF1Ref p);\n"
            "typedef void MY_ATTR_FN(1) (*CFBadF2Ref)(int);\nvoid bf2(CFBadF2Ref p);\n"
            "typedef int MY_ATTR (*CFBadA1Ref)[4];\nvoid bf4(CFBadA1Ref p);\n"
            "typedef int *MY_ATTR (CFBadP2Ref);\nvoid bf5(CFBadP2Ref p);\n"
            "typedef void (*CFMyCycRef)(int);\ntypedef CFMyCycRef CFMyCycRef;\nvoid bf6(CFMyCycRef cb);\n"
            "typedef CF_ENUM(uint16_t, CFIndex) { DW_A = 1 };\nenum E_CFI : uint64_t { ECFI_X = (CFIndex)-1 };\n"
        )
        m1a = bind_classify.Classifier("Mod.R21LP", self.convs["apple"], surf, mr1a.unit, reserved, {},
                                       byt_ts, int_ts, sig_ts, tr_full).classify_all(["get_cnt"], [("r21.h", False)])
        self.assertEqual(m1a.functions[0].emitted_result, "u64")
        self.assertEqual(mr1a.unit.consts["ECFI_X"].value, "65535")
        for fn_nm in ("bf1", "bf2", "bf4", "bf5", "bf6"):
            with self.assertRaises(bind_classify.BindingError, msg=fn_nm):
                bind_classify.Classifier("Mod.R21B", self.convs["apple"], surf, mr1a.unit, reserved, {},
                                         byt_ts, int_ts, sig_ts, tr_full).classify_all([fn_nm], [("r21.h", False)])
        for u_hdr in (
            "typedef union { void *p; char pad[256]; } dispatch_object_t; void f(dispatch_object_t *out);",
            "typedef union { struct { void *p; char pad[256]; } b; } dispatch_object_t; void f(dispatch_object_t *out);",
            "typedef union { void *p; struct { char pad[256]; }; } dispatch_object_t; void f(dispatch_object_t *out);",
            "typedef union { void *p; unsigned int bits : 3; } dispatch_object_t; void f(dispatch_object_t *out);",
            "typedef union { double big, *p; } dispatch_object_t; void f(dispatch_object_t *out);",
            "typedef struct _B { char p[256]; } IOPMAssertionID; typedef IOPMAssertionID IOPMAssertionID; void f(IOPMAssertionID *out);",
            "typedef struct _B { char p[256]; } IOPMAssertionID; typedef IOPMAssertionID Al; typedef Al IOPMAssertionID; void f(IOPMAssertionID *out);",
        ):
            ru = HeaderReader(self.convs["apple"], type_ranges=tr_full)
            ru.read_text(u_hdr)
            with self.assertRaises(bind_classify.BindingError, msg=u_hdr):
                bind_classify.Classifier("Mod.R21U", self.convs["apple"], surf, ru.unit, reserved, {},
                                         byt_ts, int_ts, sig_ts, tr_full).classify_all(["f"], [("u21.h", False)])
        mr1w = HeaderReader(self.convs["windows"], type_ranges=tr_full)
        mr1w.read_text(
            "typedef uint16_t DWORD;\n#define K_SHAD (DWORD)-1\n"
            "typedef int *LONG;\n#define K_PTR (LONG)-1\n"
            '#define X_R 10\n#define X_R "hi"\nenum E_XR { XR_A = X_R };\n'
            "typedef int32_t ULONG;\nstatic const ULONG K_NEG = -1;\nULONG get_ul(void);\nvoid out_ul(ULONG *out);\n"
            "typedef struct _Big { char p[256]; } WORD;\ntypedef WORD WORD;\nvoid bad_w(WORD *out);\n"
        )
        self.assertEqual(mr1w.unit.consts["K_SHAD"].value, "65535")
        self.assertNotIn("K_PTR", mr1w.unit.consts)
        self.assertTrue(mr1w.unit.tags["E_XR"].eval_failed)
        m_sig = bind_classify.Classifier("Mod.R21S", self.convs["windows"], surf, mr1w.unit, reserved, {},
                                         byt_ts, int_ts, sig_ts, tr_full).classify_all(
            ["K_NEG", "get_ul", "out_ul"], [("w21.h", False)])
        self.assertEqual([m_sig.consts[0].btrc_type, m_sig.functions[0].emitted_result, m_sig.functions[1].emitted_result],
                         ["i32", "i32", "i32"])
        with self.assertRaises(bind_classify.BindingError):
            bind_classify.Classifier("Mod.R21WB", self.convs["windows"], surf, mr1w.unit, reserved, {},
                                     byt_ts, int_ts, sig_ts, tr_full).classify_all(["bad_w"], [("w21.h", False)])
        u_w21 = found(self.convs["web"], {"w21.idl": (
            "typedef ArrayBuffer MyBuf;\ninterface MyBuf { readonly attribute unsigned long byteLength; };")})
        with self.assertRaises(bind_classify.BindingError):
            bind_classify.Classifier("Mod.W21", self.convs["web"], surf, u_w21, reserved, {},
                                     byt_ts, int_ts, sig_ts, tr_full).classify_all(["MyBuf.byteLength"], [("w21.idl", False)])
        rw_en = HeaderReader(self.convs["windows"], type_ranges=tr_all)
        rw_en.read_text("enum IMyEnum { IME_A = 1 };\nvoid use_win_enum(enum IMyEnum *p);\n")
        clf_w = bind_classify.Classifier("Mod.WinE", self.convs["windows"], surf, rw_en.unit, reserved, {},
                                         byt_ts, int_ts, sig_ts, tr_full)
        with self.assertRaises(bind_classify.BindingError):
            clf_w.classify_all(["use_win_enum"], [("w.h", False)])
        # 15. Round-22: tag/typedef same-name handles, non-poisoning failed_decl_names & macro-prefixed parens,
        #     same-header #define->enum/const re-eval, Kleene fn-like & ternary pp, WebIDL typedefs, ptr_union ABI.
        for cname, hdr, sym, exp_ct in (
            ("posix", "typedef struct FILE FILE;\nint use_f(FILE *f);\n", "use_f", "FILE *"),
            ("apple", "typedef struct CFMyRef *CFMyRef;\nvoid use_cf(CFMyRef x);\n", "use_cf", "CFMyRef"),
            ("windows", "typedef struct HANDLE *HANDLE;\nvoid use_h(HANDLE h);\n", "use_h", "HANDLE"),
            ("windows", "typedef struct IUnknown IUnknown;\nHRESULT CreateDev(IUnknown *dev);\n", "CreateDev", "IUnknown *"),
        ):
            r_sn = HeaderReader(self.convs[cname], type_ranges=tr_full)
            r_sn.read_text(hdr)
            m_sn = bind_classify.Classifier(f"Mod.SN_{sym}", self.convs[cname], surf, r_sn.unit, reserved, {},
                                            byt_ts, int_ts, sig_ts, tr_full).classify_all([sym], [("sn.h", False)])
            self.assertEqual(m_sn.functions[0].params[0].c_type, exp_ct)
        mr2a = HeaderReader(self.convs["apple"], type_ranges=tr_full)
        mr2a.read_text(
            "typedef void (MY_CALLCONV *MyCb)(size_t);\nsize_t get_len(void);\n"
            "typedef const struct __CFString *CFStringRef;\n"
            "typedef void MY_ATTR (*UnrelatedCb)(CFStringRef);\nvoid use_str(CFStringRef s);\n"
            "typedef const struct __CFData *CFDataRef;\n"
            "typedef void MyCallback(CFDataRef);\ntypedef void (*MyPtrCb)(CFDataRef d);\nvoid use_data(CFDataRef d);\n"
            "typedef int MY_ATTR (*CFBadPtrRef);\nvoid b2_1(CFBadPtrRef p);\n"
            "typedef int MY_ATTR (CFBadArrRef[4]);\nvoid b2_2(CFBadArrRef p);\n"
            "typedef void *MY_ATTR (**CFBadPPRef);\nvoid b2_3(CFBadPPRef p);\n"
            "typedef void MY_ATTR (CFBadFnRef(int));\nvoid b2_4(CFBadFnRef p);\n"
            "typedef int MY_ATTR ((CFBadP4Ref));\nvoid b2_5(CFBadP4Ref p);\n"
            "typedef int MY_ATTR (MY_CALLCONV *CFBadP7Ref);\nvoid b2_7(CFBadP7Ref p);\n"
            "typedef int MY_ATTR (MY_ATTR2 CFBadP8Ref);\nvoid b2_8(CFBadP8Ref p);\n"
            "typedef int MY_ATTR_FN(1) (CFBadA9Ref[4]);\nvoid b2_9(CFBadA9Ref p);\n"
            "typedef int MY_ATTR_FN(1) (CFBadF10Ref(int));\nvoid b2_10(CFBadF10Ref p);\n"
            "typedef int MY_ATTR_FN(1) (CFBadP11Ref);\nvoid b2_11(CFBadP11Ref p);\n"
        )
        for no_c in ("int (MY_MACRO) *CFBadP3Ref", "void (MY_ATTR)(*CFBadF3Ref)(int)", "int (MY_ATTR)(*CFBadP5Ref)",
                     "int (MY_ATTR)(CFBadA12Ref[4])", "int (MY_ATTR)(CFBadF13Ref(int))", "int (MY_ATTR)(CFBadP14Ref)"):
            self.assertFalse(compiles(self.convs["apple"], f"typedef {no_c};\n"), no_c)
        m2_ok = bind_classify.Classifier("Mod.R22OK", self.convs["apple"], surf, mr2a.unit, reserved, {},
                                         byt_ts, int_ts, sig_ts, tr_full).classify_all(
            ["get_len", "use_str", "use_data"], [("r22.h", False)])
        self.assertEqual(m2_ok.functions[0].emitted_result, "i64")
        numbers = bind_classify.Classifier("Mod.R22N", self.convs["apple"], surf, mr2a.unit, reserved, {}, byt_ts, int_ts, sig_ts,
                                           tr_full).classify_all(["b2_5", "b2_8", "b2_11"], [("r22.h", False)])
        self.assertEqual({"i32"}, {fn.params[0].btrc_type for fn in numbers.functions})  # each type is an int
        for fn_nm in (f"b2_{k}" for k in (1, 2, 3, 4, 7, 9, 10)):
            with self.assertRaises(bind_classify.BindingError, msg=fn_nm):
                bind_classify.Classifier("Mod.R22B", self.convs["apple"], surf, mr2a.unit, reserved, {},
                                         byt_ts, int_ts, sig_ts, tr_full).classify_all([fn_nm], [("r22.h", False)])
        mr2w = HeaderReader(self.convs["windows"], type_ranges=tr_full)
        mr2w.read_text(
            "typedef uint8_t LONG;\n#define K_B (LONG)-1\nenum E_B { EV_B = K_B };\n"
            "#define K2 (EV_B + 1)\nenum E2 { EV2 = K2 };\n"
            "static const int64_t K_S = K_B;\n#define K_AL K_S\nenum E_AL { EAL = K_AL };\n"
            "typedef uint16_t DWORD;\n#define K_SHAD (DWORD)-1\n"
            "enum E_SHAD : uint64_t { E_S = K_SHAD };\nstatic const int64_t K_REF = K_SHAD;\n"
        )
        self.assertEqual([mr2w.unit.consts[k].value for k in ("EV_B", "K2", "EV2", "K_S", "K_AL", "EAL", "E_S", "K_REF")],
                         ["255", "256", "256", "255", "255", "255", "65535", "65535"])
        mr2wp = HeaderReader(self.convs["windows"], type_ranges=tr_full)
        mr2wp.read_text(
            "typedef int *LONG;\n#define K_PTR (LONG)-1\nenum E_PTR { E_P = K_PTR };\n"
            "enum E_USE { E_U = E_P };\nstatic const int64_t K_BAD = K_PTR;\nenum E_AFTER { EA = K_BAD };\n"
        )
        for tn in ("E_PTR", "E_USE", "E_AFTER"):
            self.assertTrue(mr2wp.unit.tags[tn].eval_failed, tn)
        for cn in ("K_PTR", "E_P", "E_U", "EA"):
            self.assertNotIn(cn, mr2wp.unit.consts, cn)
            self.assertNotIn(cn, mr2wp.enum_vals, cn)
        self.assertNotIn("K_BAD", mr2wp.enum_vals)
        for expr, exp in (
            ("FOO == 1 ? 1 : 0 && __OBJC__", False), ("FOO == 1 ? 0 : 1 || __LP64__", True),
            ("__OBJC__ && __has_attribute(ns_returns_retained)", False),
            ("__has_feature(modules) || !__OBJC__", True), ("__LP64__ || __has_feature(foo)", True),
        ):
            mr_if = HeaderReader(self.mac)
            mr_if.read_text(f"#if {expr}\nint yes(void);\n#endif\n")
            self.assertEqual("yes" in mr_if.unit.functions, exp, expr)
        u_w22 = found(self.convs["web"], {"w22.idl": (
            "typedef sequence<unsigned long> MySeq;\ninterface MySeq { void f(); };\n"
            "typedef Promise<HTMLElement> MyProm;\ntypedef (DOMString or long) MyUnion;\n"
            "typedef HTMLElement? MyOpt;\ninterface MyOpt { void f(); };\n"
            "interface Api22 { void use_p(MyProm p); void use_u(MyUnion u); MyOpt get(); };\n")})
        for sym in ("MySeq.f", "MyOpt.f", "Api22.use_p", "Api22.use_u"):
            with self.assertRaises(bind_classify.BindingError, msg=sym):
                bind_classify.Classifier("Mod.W22", self.convs["web"], surf, u_w22, reserved, {},
                                         byt_ts, int_ts, sig_ts, tr_full).classify_all([sym], [("w22.idl", False)])
        m_w22 = bind_classify.Classifier("Mod.W22OK", self.convs["web"], surf, u_w22, reserved, {},
                                         byt_ts, int_ts, sig_ts, tr_full).classify_all(["Api22.get"], [("w22.idl", False)])
        self.assertEqual(m_w22.functions[0].emitted_result, "HTMLElement?")
        for u_hdr, sym, err_sub in (
            ("typedef union { void *p; void *q; } dispatch_object_t; void f(dispatch_object_t x);", "f", "cannot classify"),
            ("typedef union { void *p; } dispatch_object_t DISPATCH_TRANSPARENT_UNION; dispatch_object_t make_obj(void);", "make_obj", "union handle result"),
            ("typedef union { void *p; } _u DISPATCH_TRANSPARENT_UNION; typedef _u dispatch_object_t; dispatch_object_t make_obj(void);", "make_obj", "union handle result"),
            ("typedef union { void *p; } dispatch_object_t DISPATCH_TRANSPARENT_UNION; @interface NSFoo\n- (dispatch_object_t)getObj;\n@end\n", "NSFoo.getObj", "union handle result"),
            ("typedef union { void *p; } dispatch_object_t DISPATCH_TRANSPARENT_UNION; void get_obj(dispatch_object_t *out);", "get_obj", "cannot classify"),
            ("typedef union { void *p; } dispatch_object_t DISPATCH_TRANSPARENT_UNION; extern const dispatch_object_t kMyObj;", "kMyObj", "union handle constant"),
        ):
            ru2 = HeaderReader(self.convs["apple"], type_ranges=tr_full)
            ru2.read_text(u_hdr)
            if sym == "kMyObj":
                self.assertIn("kMyObj", ru2.unit.consts)
            with self.assertRaises(bind_classify.BindingError, msg=u_hdr) as ctx:
                bind_classify.Classifier("Mod.R22U", self.convs["apple"], surf, ru2.unit, reserved, {},
                                         byt_ts, int_ts, sig_ts, tr_full).classify_all([sym], [("u22.h", False)])
            self.assertIn(err_sub, str(ctx.exception), u_hdr)
        for ok_hdr in (
            "typedef union { void *p; void *q; } dispatch_object_t DISPATCH_TRANSPARENT_UNION; void dispatch_resume(dispatch_object_t o);",
            "typedef union { void *p; void *q; } dispatch_object_t __attribute__((__transparent_union__)); void dispatch_resume(dispatch_object_t o);",
            "typedef union __attribute__((__transparent_union__)) { void *p; void *q; } dispatch_object_t; void dispatch_resume(dispatch_object_t o);",
            # C passes the first member of these too, or refuses the call.
            "typedef union { void *p; _Alignas(256) void *q; } dispatch_object_t DISPATCH_TRANSPARENT_UNION; void dispatch_resume(dispatch_object_t o);",
            "typedef union __attribute__((aligned(256), __transparent_union__)) { void *p; } dispatch_object_t; void dispatch_resume(dispatch_object_t o);",
        ):
            ru_ok = HeaderReader(self.convs["apple"], type_ranges=tr_full)
            ru_ok.read_text(ok_hdr)
            m_uok = bind_classify.Classifier("Mod.R22UOK", self.convs["apple"], surf, ru_ok.unit, reserved, {},
                                             byt_ts, int_ts, sig_ts, tr_full).classify_all(["dispatch_resume"], [("u22.h", False)])
            self.assertEqual(m_uok.functions[0].params[0].c_type, "void *")

    def power_manager(self, data: bytes, file: str = "PowerManager.class"):
        """What the binder gets of the class PowerManager in a file."""
        return found(self.convs["android"], {file: data}, tuple(f"PowerManager.{name}" for name in (
            "PARTIAL_WAKE_LOCK", "FLAG_ON", "GREET", "newWakeLock")))

    def test_jvm_classfile_and_jar_reader(self):
        class_bytes = build_synthetic_classfile()
        jar = io.BytesIO()
        with zipfile.ZipFile(jar, "w") as zf:
            zf.writestr("android/os/PowerManager.class", class_bytes)
        u = self.power_manager(jar.getvalue(), "android.jar")
        self.assertTrue(u.types["PowerManager"].closeable)
        self.assertEqual(u.consts["PowerManager.PARTIAL_WAKE_LOCK"].value, "1")
        self.assertEqual(u.consts["PowerManager.FLAG_ON"].type_hint, "Z")
        self.assertEqual(u.consts["PowerManager.GREET"].value, '"hi\\n\\"ok\\" café"')
        fn = u.functions["PowerManager.newWakeLock"]
        self.assertEqual([p.name for p in fn.params], ["levelAndFlags", "tag"])
        self.assertTrue(fn.result.nullable)
        self.assertFalse(fn.params[1].type.nullable)
        self.assertEqual(fn.thread, "ui")
        self.assertEqual(fn.availability, "api 29")
        # 1. Corrupt MethodParameters pointing at an Integer pool slot (index 10 = f_val) is an error.
        corrupt = bytearray(class_bytes)
        mp_sig = bytes([2]) + (20).to_bytes(2, "big") + b"\x00\x00"
        idx = corrupt.find(mp_sig)
        self.assertGreater(idx, 0)
        corrupt[idx + 1:idx + 3] = (10).to_bytes(2, "big")
        with self.assertRaisesRegex(conventions.BindingError, "is no text"):
            self.power_manager(bytes(corrupt), "corrupt.class")
        # 2. Corrupt ConstantValue pointing at CONSTANT_Class (slot 2 = this_c) is an error (not bogus int!).
        corrupt_cv = bytearray(class_bytes)
        cv_sig = (9).to_bytes(2, "big") + (2).to_bytes(4, "big") + (10).to_bytes(2, "big")
        cv_idx = corrupt_cv.find(cv_sig)
        self.assertGreater(cv_idx, 0)
        corrupt_cv[cv_idx + 6:cv_idx + 8] = (2).to_bytes(2, "big")
        with self.assertRaisesRegex(conventions.BindingError, "a value that is no constant"):
            self.power_manager(bytes(corrupt_cv), "cv.class")
        # 3. A string constant with a control byte that no literal can have (< 0x20, e.g. \x07) isn't there to bind.
        self.assertNotIn("PowerManager.GREET", self.power_manager(build_synthetic_classfile(text="bad\x07bell")).consts)
        # 4. Truncated 8-byte JVM binary is an error (never silently register empty type!).
        with self.assertRaisesRegex(conventions.BindingError, "ends too early"):
            self.power_manager(b"\xCA\xFE\xBA\xBE\x00\x00\x00\x37", "trunc8.class")
        # 5. Mismatched ConstantValue (int field `I` pointing at CONSTANT_String) is an error.
        bad_str_cv = bytearray(class_bytes)
        bad_str_cv[cv_idx + 6:cv_idx + 8] = (16).to_bytes(2, "big")  # slot 16 = sf_val (CONSTANT_String)
        with self.assertRaisesRegex(conventions.BindingError, "its value is a text"):
            self.power_manager(bytes(bad_str_cv), "badcv.class")

    def test_webidl_reader(self):
        idl = (
            "[Exposed=Window]\n"
            "interface BatteryManager {\n"
            "  readonly attribute boolean charging;\n"
            "  readonly attribute double level;\n"
            "  Promise<undefined> disconnect(optional DOMString? reason);\n"
            "};\n"
            'enum WakeLockType { "screen", "system" };\n'
        )
        u = found(self.convs["web"], {"battery.idl": idl})
        self.assertIn("BatteryManager.charging", u.functions)
        self.assertEqual(u.functions["BatteryManager.charging"].thread, "ui")
        disc = u.functions["BatteryManager.disconnect"]
        self.assertTrue(disc.result.is_promise)
        self.assertTrue(disc.params[0].optional)
        self.assertTrue(disc.params[0].type.nullable)
        self.assertEqual(u.types["WakeLockType"].variants, [("screen", 0), ("system", 1)])

    @live_macos
    def test_c_reader_reads_live_macos_sdk_headers(self):
        u_posix = read_c_headers(self.posix_mac, [("unistd.h", True)])
        for sym in ("getpid", "pipe", "read", "write", "close"):
            self.assertIn(sym, u_posix.functions)
        self.assertEqual(u_posix.functions["pipe"].params[0].type.array_len, 2)
        self.assertEqual(len(u_posix.functions["read"].params), 3)
        u_apple = read_c_headers(self.mac, [
            ("CoreFoundation/CFBase.h", True),
            ("CoreFoundation/CFString.h", True),
            ("IOKit/pwr_mgt/IOPMLib.h", True),
            ("IOKit/ps/IOPowerSources.h", True),
            ("IOKit/IOKitLib.h", True),
        ])
        for sym in ("CFRetain", "CFRelease", "CFStringCreateWithCString", "CFStringGetLength",
                    "IOPMAssertionCreateWithName", "IOPMAssertionRelease",
                    "IOPSCopyPowerSourcesInfo", "IOServiceGetMatchingServices"):
            self.assertIn(sym, u_apple.functions, f"missing {sym}")
        self.assertIn("kCFStringEncodingUTF8", u_apple.consts)
        self.assertIn("kIOPMAssertionLevelOn", u_apple.consts)
        self.assertIn("kCFAllocatorDefault", u_apple.consts)
        tr_full = {n: (t.lowest, t.highest) for n, t in self.loaded.types.items()
                   if t.lowest is not None and t.highest is not None and t.mantissa is None}
        surf = conventions.load_surface(self.loaded)
        reserved = frozenset(self.loaded.keywords | set(self.loaded.types) | set(self.loaded.aliases)
                             | set(self.loaded.prelude) | set(self.loaded.generic))
        u_nsa = read_c_headers(self.mac, [("Foundation/NSArray.h", True)], type_ranges=tr_full)
        m_nsa = bind_classify.Classifier(
            "Mod.LiveLP64", self.convs["apple"], surf, u_nsa, reserved, {},
            frozenset(n for n, (lo, hi) in tr_full.items() if lo >= -128 and hi <= 255),
            frozenset(tr_full), frozenset(n for n, (lo, _) in tr_full.items() if lo < 0), tr_full,
        ).classify_all(["NSArray.count"], [("Foundation/NSArray.h", True)])
        self.assertEqual(m_nsa.functions[0].emitted_result, "u64")
        u_proto = read_c_headers(self.mac, [("objc/Protocol.h", True)], type_ranges=tr_full)
        self.assertEqual(u_proto.objc_headers, set())


if __name__ == "__main__":
    unittest.main()
