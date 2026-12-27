"""Step 14 C11/ObjC declarator validator, macro invalidation, cast-graph O(N), and live SDK tests."""

import os
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "engine" / "python"))

from bound import bound
from btrc import conventions, jobs as bjobs
from foreign_files import found
from header_text import HeaderReader, compiles
from test_preprocessor import read_c_headers


KNOWN = {"windows": "typedef void *HANDLE;\ntypedef unsigned long DWORD;\ntypedef unsigned char BYTE;\ntypedef long LONG;\n",
         "apple": "typedef const struct __CFBad *CFBadRef;\ntypedef const struct __CFString *CFStringRef;\ntypedef long CFIndex;\n",
         "c": "", "posix": ""}


class BindingCDeclAndPerfTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        loaded = bjobs.language({"language": str(ROOT / "spec"), "identity": "bind-c-decl-test"})
        cls.convs = conventions.load_conventions(loaded)
        mac = bjobs.language({"language": str(ROOT / "spec"), "identity": "bind-c-decl-test", "target": "macos"})
        cls.convs["apple"] = cls.convs["apple"].compiled_for(mac.targets, "macos", [])
        cls.tr = {n: (t.lowest, t.highest) for n, t in loaded.types.items()
                  if t.lowest is not None and t.highest is not None and t.mantissa is None}

    def _classify(self, conv_name: str, hdr: str, syms: list[str], fname: str = "t.h"):
        r = HeaderReader(self.convs[conv_name], type_ranges=self.tr)
        r.read_text(hdr)
        return r, bound(self.convs[conv_name], r.unit, syms)

    def _refused(self, conv_name: str, hdr: str) -> None:
        """Checks that no program gets a wrong binding of `hdr`, whose last line has a function. The binder refuses it, or C
        does. If C takes it behind the types of the system's headers, then its other lines don't change that function."""
        try:
            _, mod = self._classify(conv_name, hdr, ["f"])
        except conventions.BindingError:
            return
        self.assertFalse(compiles(self.convs[conv_name], hdr), f"neither the binder nor C refuses {hdr}")
        if compiles(self.convs[conv_name], KNOWN[conv_name] + hdr):
            _, plain = self._classify(conv_name, hdr.splitlines()[-1] + "\n", ["f"])
            self.assertEqual(plain, mod, hdr)

    def test_shadowed_known_types_bare_qualifiers_and_c11_validator_soundness(self) -> None:
        for cn, hdr in (
            # Shadowed known scalar/handle types inside failed macro parens must be poisoned.
            ("windows", "typedef int MY_ATTR (*DWORD);\nvoid f(DWORD x);\n"),
            ("windows", "typedef int MY_ATTR (const *DWORD);\nvoid f(DWORD x);\n"),
            ("windows", "typedef int MY_ATTR (*DWORD)[4];\nvoid f(DWORD x);\n"),
            ("windows", "typedef int MY_ATTR (*DWORD)(void);\nvoid f(DWORD x);\n"),
            ("windows", "typedef int MY_ATTR (DWORD)[4];\nvoid f(DWORD x);\n"),
            ("windows", "typedef int MY_ALIGN(16, DWORD);\nvoid f(DWORD x);\n"),
            ("windows", "typedef int MY_ATTR (, DWORD);\nvoid f(DWORD x);\n"),
            ("windows", "typedef int MY_ATTR (DWORD, );\nvoid f(DWORD x);\n"),
            ("windows", "typedef int MY_ATTR (const (DWORD) * const);\nvoid f(DWORD x);\n"),
            ("windows", "typedef int MY_ATTR (_Atomic(const *DWORD));\nvoid f(DWORD x);\n"),
            ("windows", "typedef int MY_ATTR (16, _Atomic(DWORD));\nvoid f(DWORD x);\n"),
            ("apple", "typedef int MY_ATTR (*size_t);\nvoid f(size_t x);\n"),
            ("apple", "typedef int MY_ATTR (const *size_t);\nvoid f(size_t x);\n"),
            ("apple", "typedef int MY_ALIGN(16, size_t);\nvoid f(size_t x);\n"),
            ("apple", "typedef int MY_ATTR (*CFIndex);\nvoid f(CFIndex x);\n"),
            ("apple", "typedef const struct __CFString *CFStringRef;\ntypedef int MY_ATTR (*CFStringRef)(int);\nvoid f(CFStringRef x);\n"),
            ("windows", "typedef void *HANDLE;\ntypedef int MY_ATTR (*HANDLE)[4];\nvoid f(HANDLE x);\n"),
            # Bare ObjC qualifiers must not swallow following `(...)`.
            ("apple", "typedef void __strong (*CFBadRef)(int);\nvoid f(CFBadRef x);\n"),
            ("apple", "typedef void __weak (*CFBadRef)(int);\nvoid f(CFBadRef x);\n"),
            ("apple", "typedef void __unsafe_unretained (*CFBadRef)(int);\nvoid f(CFBadRef x);\n"),
            ("apple", "typedef void __autoreleasing (*CFBadRef)(int);\nvoid f(CFBadRef x);\n"),
            ("apple", "typedef void __kindof (*CFBadRef)(int);\nvoid f(CFBadRef x);\n"),
            ("apple", "typedef void NS_NOESCAPE (^CFBadRef)(int);\nvoid f(CFBadRef x);\n"),
            ("apple", "typedef void DISPATCH_NOESCAPE (^CFBadRef)(int);\nvoid f(CFBadRef x);\n"),
            ("windows", "typedef void WINAPI (*HANDLE)(int);\nvoid f(HANDLE x);\n"),
            ("windows", "typedef void CALLBACK (*HANDLE)(int);\nvoid f(HANDLE x);\n"),
            ("windows", "typedef void __stdcall (*HANDLE)(int);\nvoid f(HANDLE x);\n"),
            ("windows", "typedef void __cdecl (*HANDLE)(int);\nvoid f(HANDLE x);\n"),
            ("windows", "typedef void FAR (*HANDLE)(int);\nvoid f(HANDLE x);\n"),
            ("windows", "typedef int __extension__ (*DWORD);\nvoid f(DWORD x);\n"),
            # Nested failed macro groups & leading qualifiers before `*`.
            ("windows", "typedef int MY_ATTR (MY_WRAP(void *, HANDLE))[4];\nvoid f(HANDLE h);\n"),
            ("windows", "typedef int MY_ATTR (MY_WRAP(void *, HANDLE))(int);\nvoid f(HANDLE h);\n"),
            ("windows", "typedef int (16, MY_WRAP(void *, HANDLE));\nvoid f(HANDLE h);\n"),
            ("windows", "typedef int (*)(MY_WRAP(void *, HANDLE));\nvoid f(HANDLE h);\n"),
            ("windows", "typedef MY_TYPEDEF(16, MY_WRAP(int, HANDLE));\nvoid f(HANDLE h);\n"),
            ("windows", "typedef int (const *MY_WRAP(void *, HANDLE));\nvoid f(HANDLE h);\n"),
            # Non-ObjC `^` and over-permissive ObjC `<...>` rejections.
            ("windows", "typedef int MY_ATTR (int, DWORD ^ HANDLE);\nvoid f(HANDLE h);\n"),
            ("windows", "typedef int MY_ATTR (DWORD ^ HANDLE) MY_TAIL;\nvoid f(HANDLE h);\n"),
            ("windows", "typedef int MY_ATTR (int (^HANDLE)) MY_TAIL;\nvoid f(HANDLE h);\n"),
            ("windows", "typedef int MY_ATTR (int (^HANDLE)(int));\nvoid f(HANDLE h);\n"),
            ("apple", "typedef int MY_ATTR (int, Foo < CFBadRef >);\nvoid f(CFBadRef p);\n"),
            ("apple", "typedef int MY_ATTR (int a, X < CFBadRef > Y);\nvoid f(CFBadRef p);\n"),
            ("apple", "typedef int MY_ATTR (int, CFBadRef < int >);\nvoid f(CFBadRef p);\n"),
            ("apple", "@class NSArray;\ntypedef int MY_ATTR (NSArray < int, CFBadRef >);\nvoid f(CFBadRef p);\n"),
            ("apple", "typedef uint32_t MyU32;\ntypedef int MY_ATTR (int, MyU32 < CFBadRef >);\nvoid f(CFBadRef p);\n"),
            # Round-30: qualifiers as declarator names, unclosed `<`, bare_avail/ignored_blocks/__extension__/__typeof__.
            ("windows", "typedef int (const (int, HANDLE));\nvoid f(HANDLE h);\n"),
            ("windows", "typedef int (volatile)(void *, HANDLE);\nvoid f(HANDLE h);\n"),
            ("windows", "typedef int (restrict)(void *, HANDLE);\nvoid f(HANDLE h);\n"),
            ("windows", "typedef int (const(void *, HANDLE));\nvoid f(HANDLE h);\n"),
            ("windows", "typedef struct S { int x; } A, const(void *, HANDLE);\nvoid f(HANDLE h);\n"),
            ("apple", "typedef Foo < Bar, CFBadRef;\nvoid f(CFBadRef x);\n"),
            ("apple", "typedef int OK, Foo < Bar, CFBadRef;\nvoid f(CFBadRef x);\n"),
            ("apple", "typedef void AVAILABLE_MAC_OS_X_VERSION_10_6_AND_LATER (*CFBadRef)(int);\nvoid f(CFBadRef x);\n"),
            ("apple", "typedef void DISPATCH_TRANSPARENT_UNION (*CFBadRef)(int);\nvoid f(CFBadRef x);\n"),
            ("apple", "typedef void CF_EXTERN_C_BEGIN (*CFBadRef)(int);\nvoid f(CFBadRef x);\n"),
            ("windows", "__extension__ typedef int (*HANDLE)(void);\nvoid f(HANDLE h);\n"),
            ("windows", "__extension__ typedef int *DWORD;\nvoid f(DWORD x);\n"),
            ("windows", "typedef __typeof__(int *) DWORD;\nvoid f(DWORD x);\n"),
            ("apple", "typedef int MY_ATTR (id < id (int, CFBadRef) > x);\nvoid f(CFBadRef p);\n"),
            ("apple", "@class NSArray;\ntypedef int MY_ATTR (NSArray < id (*)(int, CFBadRef) > *x);\nvoid f(CFBadRef p);\n"),
            ("apple", "typedef int MY_ATTR (SEL < id (int, CFBadRef) > x);\nvoid f(CFBadRef p);\n"),
            ("apple", "typedef Foo < 16, CFBadRef >;\nvoid f(CFBadRef p);\n"),
            ("windows", "typedef _Atomic(MY_WRAP(int, HANDLE));\nvoid f(HANDLE h);\n"),
            ("windows", "typedef int _Atomic(HANDLE);\nvoid f(HANDLE h);\n"),
            ("windows", "typedef int MY_ATTR (void *)(HANDLE);\nvoid f(HANDLE h);\n"),
            ("windows", "typedef int (16 * 4)(HANDLE);\nvoid f(HANDLE h);\n"),
            ("windows", "typedef int (16, *FOO)(HANDLE);\nvoid f(HANDLE h);\n"),
            ("windows", "typedef int MY_ATTR (int ()(HANDLE));\nvoid f(HANDLE h);\n"),
            ("windows", "typedef int MY_ATTR (int (void)(HANDLE));\nvoid f(HANDLE h);\n"),
            ("windows", "typedef int MY_ATTR (int [4](HANDLE));\nvoid f(HANDLE h);\n"),
            ("windows", "typedef int MY_ATTR (int (*p)(void)(HANDLE));\nvoid f(HANDLE h);\n"),
            # Round-31: parenthesized fn-ret-fn/arr-of-fn, failed_decl_names saw_id resets, bad base_spec, typeof, cycles.
            ("windows", "typedef int MY_ATTR (int (p(void))(HANDLE));\nvoid f(HANDLE h);\n"),
            ("windows", "typedef int MY_ATTR (int ((*p)(void))(HANDLE));\nvoid f(HANDLE h);\n"),
            ("windows", "typedef int MY_ATTR (int ((void))(HANDLE));\nvoid f(HANDLE h);\n"),
            ("windows", "typedef int MY_ATTR (int (p[4])(HANDLE));\nvoid f(HANDLE h);\n"),
            ("windows", "typedef int MY_ATTR (int ([4])(HANDLE));\nvoid f(HANDLE h);\n"),
            ("windows", "typedef int MY_ATTR (int ((*p)[4])(HANDLE));\nvoid f(HANDLE h);\n"),
            ("windows", "typedef int MY_ATTR (int (HANDLE(void))[4]);\nvoid f(HANDLE h);\n"),
            ("windows", "typedef int (foo(void))(int, HANDLE);\nvoid f(HANDLE h);\n"),
            ("windows", "typedef int (foo(void))(DWORD);\nvoid f(DWORD x);\n"),
            ("windows", "typedef int ((*p)(void))(HANDLE);\nvoid f(HANDLE h);\n"),
            ("windows", "typedef int (foo[4])(int, HANDLE);\nvoid f(HANDLE h);\n"),
            ("windows", "typedef int ((*p)[4])(HANDLE);\nvoid f(HANDLE h);\n"),
            ("windows", "typedef int (foo(void))[4];\nvoid f(foo h);\n"),
            ("windows", "typedef int * MY_ALIGN(16) (DWORD);\nvoid f(DWORD x);\n"),
            ("apple", "typedef int * MY_ALIGN(16) (size_t);\nvoid f(size_t x);\n"),
            ("apple", "typedef int * MY_ALIGN(16) (CFStringRef);\nvoid f(CFStringRef x);\n"),
            ("windows", "typedef int (*p)(void)(int, HANDLE);\nvoid f(HANDLE h);\n"),
            ("windows", "typedef int (*p)(void)(DWORD);\nvoid f(DWORD x);\n"),
            ("windows", "typedef int p[4](int, HANDLE);\nvoid f(HANDLE h);\n"),
            ("windows", "typedef int MY_ATTR(void)(int, HANDLE);\nvoid f(HANDLE h);\n"),
            ("windows", "typedef int (16, *FOO)(DWORD);\nvoid f(DWORD x);\n"),
            ("windows", "typedef int (16, *FOO)(int, HANDLE);\nvoid f(HANDLE h);\n"),
            ("windows", "typedef int (*FOO, 16)(int, HANDLE);\nvoid f(HANDLE h);\n"),
            ("windows", "typedef _Atomic(MY_WRAP(int, HANDLE)) MyAlias;\nvoid f(HANDLE h);\n"),
            ("windows", "typedef int _Atomic(HANDLE) MyAlias;\nvoid f(HANDLE h);\n"),
            ("windows", "typedef _Atomic(MY_WRAP(int, HANDLE)) (16);\nvoid f(HANDLE h);\n"),
            ("windows", "typedef int _Atomic(16, HANDLE) *;\nvoid f(HANDLE h);\n"),
            ("windows", "typedef _Atomic(const *DWORD) (16);\nvoid f(DWORD x);\n"),
            ("apple", "typedef Foo < 16, CFBadRef > MyAlias;\nvoid f(CFBadRef x);\n"),
            ("apple", "typedef size_t < 16, CFBadRef > MyAlias;\nvoid f(CFBadRef x);\n"),
            ("apple", "typedef NSArray < 16, CFBadRef > *MyAlias;\nvoid f(CFBadRef x);\n"),
            ("apple", "typedef Foo < 16, CFBadRef > *;\nvoid f(CFBadRef x);\n"),
            ("apple", "typedef Foo < 16, CFBadRef > (16);\nvoid f(CFBadRef x);\n"),
            ("apple", "typedef int MY_ATTR (instancetype < NSString * > x);\nvoid f(NSString *x);\n"),
            ("windows", "typedef __typeof__(x) (DWORD);\nvoid f(DWORD x);\n"),
            ("windows", "typedef void *HANDLE;\ntypedef __typeof__(x) (HANDLE);\nvoid f(HANDLE h);\n"),
            ("windows", "typedef int B;\ntypedef B *A;\ntypedef A B;\nvoid f(B x);\n"),
            ("windows", "typedef int B;\ntypedef B A[4];\ntypedef A B;\nvoid f(B x);\n"),
            ("windows", "typedef int B;\ntypedef B *C;\ntypedef C A;\ntypedef A B;\nvoid f(B x);\n"),
            ("apple", "typedef void __SWIFT_UNAVAILABLE (*CFBadRef)(int);\nvoid f(CFBadRef x);\n"),
            # Round-32: qual-only base_spec, MY_ALIGN(A*B), malformed ptr groups, cross-bracket, non-ptr is_fnptr, trailing _Atomic(, typeof.
            ("windows", "typedef const (DWORD);\nvoid f(DWORD x);\n"),
            ("windows", "typedef restrict (DWORD);\nvoid f(DWORD x);\n"),
            ("windows", "typedef const *A, DWORD;\nvoid f(DWORD x);\n"),
            ("windows", "typedef const (HANDLE);\nvoid f(HANDLE h);\n"),
            ("windows", "typedef const *A, HANDLE;\nvoid f(HANDLE h);\n"),
            ("windows", "typedef int * MY_ALIGN(A * B) (DWORD);\nvoid f(DWORD x);\n"),
            ("apple", "typedef int * MY_ALIGN(A * B) (size_t);\nvoid f(size_t x);\n"),
            ("apple", "typedef const struct __CFString *CFStringRef;\ntypedef int * MY_ALIGN(A * B) (CFStringRef);\nvoid f(CFStringRef x);\n"),
            ("windows", "typedef int FOO 16 (DWORD);\nvoid f(DWORD x);\n"),
            ("windows", "typedef int FOO + (int, HANDLE);\nvoid f(HANDLE h);\n"),
            ("windows", "typedef int FOO const (DWORD);\nvoid f(DWORD x);\n"),
            ("windows", "typedef int FOO int (int, HANDLE);\nvoid f(HANDLE h);\n"),
            ("windows", "typedef int (*16)(HANDLE);\nvoid f(HANDLE h);\n"),
            ("windows", "typedef int (*16)(DWORD);\nvoid f(DWORD x);\n"),
            ("windows", "typedef int (*p + 1)(HANDLE);\nvoid f(HANDLE h);\n"),
            ("windows", "typedef int (*)(HANDLE);\nvoid f(HANDLE h);\n"),
            ("windows", "typedef int (*const)(HANDLE);\nvoid f(HANDLE h);\n"),
            ("windows", "typedef int (*p(void)(void))(HANDLE);\nvoid f(HANDLE h);\n"),
            ("windows", "typedef int (A * B + 1)(DWORD);\nvoid f(DWORD x);\n"),
            ("windows", "typedef int (A * B + 1)(int, HANDLE);\nvoid f(HANDLE h);\n"),
            ("windows", "typedef int (A * (16))(DWORD);\nvoid f(DWORD x);\n"),
            ("windows", "typedef int (A * const 16)(DWORD);\nvoid f(DWORD x);\n"),
            ("windows", "typedef int MY_ATTR (int a[(][)], HANDLE);\nvoid f(HANDLE h);\n"),
            ("windows", "typedef int MY_ATTR (int (a[(][)]), HANDLE);\nvoid f(HANDLE h);\n"),
            ("windows", "typedef int a[(] HANDLE;\nvoid f(HANDLE h);\n"),
            ("windows", "typedef int MY_ATTR (int MY_WRAP(HANDLE));\nvoid f(HANDLE h);\n"),
            ("windows", "typedef int MY_ATTR (int (MY_WRAP)(HANDLE));\nvoid f(HANDLE h);\n"),
            ("apple", "typedef int ^(MY_MACRO)(CFBadRef);\nvoid f(CFBadRef h);\n"),
            ("windows", "typedef Foo _Atomic(*cb)(HANDLE);\nvoid f(HANDLE h);\n"),
            ("windows", "typedef struct S _Atomic(*cb)(HANDLE);\nvoid f(HANDLE h);\n"),
            ("windows", "typedef Foo _Atomic(int (*p)(HANDLE));\nvoid f(HANDLE h);\n"),
            ("windows", "typedef _Atomic(int) _Atomic(int (*p)(HANDLE));\nvoid f(HANDLE h);\n"),
            ("windows", "typedef int MY_ATTR (int a, __typeof__(*HANDLE));\nvoid f(HANDLE h);\n"),
            # Round-33: req_name abstract ptr groups, failed_decl_names known_fn/after_grp, _parse_tag_decls _Atomic(.
            ("windows", "typedef int (*(DWORD x))(HANDLE);\nvoid f(HANDLE h);\n"),
            ("windows", "typedef int (*(DWORD *))(HANDLE);\nvoid f(HANDLE h);\n"),
            ("windows", "typedef int (*(DWORD [4]))(HANDLE);\nvoid f(DWORD x);\n"),
            ("windows", "typedef int (*(int [4]))(HANDLE);\nvoid f(HANDLE h);\n"),
            ("windows", "typedef int (*(DWORD a, int b))(HANDLE);\nvoid f(HANDLE h);\n"),
            ("windows", "typedef int (int (*p)(HANDLE));\nvoid f(HANDLE h);\n"),
            ("windows", "typedef int (struct S (*p)(HANDLE));\nvoid f(HANDLE h);\n"),
            ("windows", "typedef int (DWORD (*p)(HANDLE));\nvoid f(HANDLE h);\n"),
            ("windows", "typedef int * _Atomic(int (*p)(HANDLE));\nvoid f(HANDLE h);\n"),
            ("windows", "typedef int * __typeof__(int (*p)(HANDLE));\nvoid f(HANDLE h);\n"),
            ("windows", "typedef int * MY_ALIGN(16) (A * B) (DWORD);\nvoid f(DWORD x);\n"),
            ("windows", "typedef int [4] (A * B) (DWORD);\nvoid f(DWORD x);\n"),
            ("windows", "typedef struct S { int x; } _Atomic(*cb)(HANDLE);\nvoid f(HANDLE h);\n"),
            ("windows", "typedef struct S { int x; } _Atomic(int (*p)(HANDLE));\nvoid f(HANDLE h);\n"),
            ("windows", "typedef enum E { A } _Atomic(*cb)(HANDLE);\nvoid f(HANDLE h);\n"),
            # Round-34: failed_decl_names seen_ptr + after_grp on prev_ptr_g / invalid prefix tokens.
            ("windows", "typedef int * MY_ALIGN(16) (*B) (DWORD);\nvoid f(DWORD x);\n"),
            ("windows", "typedef int [4] (*B) (DWORD);\nvoid f(DWORD x);\n"),
            ("windows", "typedef int * (int) (*B) (HANDLE);\nvoid f(HANDLE h);\n"),
            ("windows", "typedef int (*a) (*B) (HANDLE);\nvoid f(HANDLE h);\n"),
            ("windows", "typedef int * _Atomic(int) (*cb)(HANDLE);\nvoid f(HANDLE h);\n"),
            ("windows", "typedef int [4] FOO (DWORD);\nvoid f(DWORD x);\n"),
            ("windows", "typedef int * MY_ALIGN(16) FOO (DWORD);\nvoid f(DWORD x);\n"),
            ("windows", "typedef int A, _Atomic(*cb)(HANDLE);\nvoid f(HANDLE h);\n"),
            ("windows", "typedef struct S { int x; } A, _Atomic(*cb)(HANDLE);\nvoid f(HANDLE h);\n"),
            ("windows", "typedef int A, __typeof__(*cb)(HANDLE);\nvoid f(HANDLE h);\n"),
            ("windows", "typedef int * __typeof__(*cb)(HANDLE);\nvoid f(HANDLE h);\n"),
            ("windows", "typedef struct S { int x; } __typeof__(*cb)(HANDLE);\nvoid f(HANDLE h);\n"),
            ("windows", "typedef int A, int (*cb)(HANDLE);\nvoid f(HANDLE h);\n"),
            ("windows", "typedef int A, const (*cb)(HANDLE);\nvoid f(HANDLE h);\n"),
            ("windows", "typedef int * + (*cb)(HANDLE);\nvoid f(HANDLE h);\n"),
            ("windows", "typedef int MY_ATTR * (*cb)(HANDLE);\nvoid f(HANDLE h);\n"),
            # Round-35: seen_ptr reset on identifiers, known_fn prefix latch, non-ObjC angle rejection.
            ("windows", "typedef int * MY_ATTR const * (*cb)(HANDLE);\nvoid f(HANDLE h);\n"),
            ("windows", "typedef int * MY_ATTR const (*cb)(HANDLE);\nvoid f(HANDLE h);\n"),
            ("windows", "typedef int * MY_ATTR const (MY_CALLCONV *cb)(DWORD);\nvoid f(DWORD x);\n"),
            ("windows", "typedef int * MY_ATTR const FOO (DWORD);\nvoid f(DWORD x);\n"),
            ("windows", "typedef int * MY_ATTR volatile (*cb)(HANDLE);\nvoid f(HANDLE h);\n"),
            ("windows", "typedef int * MY_ATTR _Atomic const (*cb)(HANDLE);\nvoid f(HANDLE h);\n"),
            ("windows", "typedef int * MY_ATTR _Atomic * (*cb)(HANDLE);\nvoid f(HANDLE h);\n"),
            ("windows", "typedef struct S { int x; } * MY_ATTR const (*cb)(HANDLE);\nvoid f(HANDLE h);\n"),
            ("windows", "typedef int A, DWORD (*cb)(HANDLE);\nvoid f(HANDLE h);\n"),
            ("windows", "typedef int DWORD (*cb)(HANDLE);\nvoid f(HANDLE h);\n"),
            ("windows", "typedef int (* DWORD (*cb)(HANDLE));\nvoid f(HANDLE h);\n"),
            ("apple", "typedef const struct __CFString *CFStringRef;\ntypedef int A, size_t (*cb)(CFStringRef);\nvoid f(CFStringRef s);\n"),
            ("windows", "void f(HANDLE<int> h);\n"),
            # Round-36: nested `{` in param/later decls, trailing tokens after `)` in failed_decl_names.
            ("windows", "typedef struct S (*HANDLE)(struct T { int x; });\nvoid f(HANDLE h);\n"),
            ("windows", "typedef struct S (*DWORD)(struct T { int x; });\nvoid f(DWORD x);\n"),
            ("windows", "typedef struct S *DWORD, (*p)(struct T { int x; });\nvoid f(DWORD x);\n"),
            ("windows", "typedef enum E (*HANDLE)(struct T { int x; });\nvoid f(HANDLE h);\n"),
            ("apple", "typedef struct __CFString *CFStringRef;\ntypedef struct S (*CFStringRef)(struct T { int x; });\nvoid f(CFStringRef s);\n"),
            ("windows", "typedef int MY_ATTR (DWORD) *;\nvoid f(DWORD y);\n"),
            ("windows", "typedef int MY_ATTR (DWORD) *x;\nvoid f(DWORD y);\n"),
            ("windows", "typedef int MY_ATTR (int, HANDLE) *x;\nvoid f(HANDLE h);\n"),
            ("windows", "typedef int MY_ATTR (DWORD) const;\nvoid f(DWORD y);\n"),
            ("windows", "typedef int MY_ATTR (DWORD) + 1;\nvoid f(DWORD y);\n"),
            ("windows", "typedef int MY_ATTR (DWORD) MyAlias;\nvoid f(DWORD y);\n"),
            ("windows", "typedef int MY_ATTR (int, HANDLE) MyAlias;\nvoid f(HANDLE h);\n"),
            ("windows", "typedef int (*cb)(HANDLE) *x;\nvoid f(HANDLE h);\n"),
            ("windows", "typedef int (*cb)(HANDLE) const;\nvoid f(HANDLE h);\n"),
            ("windows", "typedef int (MY_ATTR (DWORD)) *;\nvoid f(DWORD y);\n"),
            ("windows", "typedef int (* MY_ATTR (DWORD)) *;\nvoid f(DWORD y);\n"),
            ("windows", "typedef int (MY_CC *cb)(DWORD) *;\nvoid f(DWORD y);\n"),
            ("windows", "typedef int (MY_CC *cb)(DWORD) const;\nvoid f(DWORD y);\n"),
            ("windows", "typedef int A, MY_ATTR (DWORD) *;\nvoid f(DWORD y);\n"),
            ("windows", "typedef struct S { int x; } MY_ATTR (DWORD) *;\nvoid f(DWORD y);\n"),
            # Round-37: _parse_enum mismatched/ifdef body poisoning + nested/trailing failed_decl_names bypasses.
            ("windows", "typedef int DWORD;\ntypedef enum { A = (1] } DWORD;\nvoid f(DWORD x);\n"),
            ("windows", "typedef int (* MY_ATTR (DWORD))(int) MY_SUFFIX;\nvoid f(DWORD y);\n"),
            ("windows", "typedef int (* MY_ATTR1 MY_ATTR2 (DWORD))[4];\nvoid f(DWORD y);\n"),
            ("windows", "typedef int (* MY_ATTR1 MY_ATTR2 (DWORD))(int);\nvoid f(DWORD y);\n"),
            ("windows", "typedef void * (MY_ATTR1 MY_ATTR2 (DWORD));\nvoid f(DWORD y);\n"),
            ("windows", "typedef int (* MY_ATTR (DWORD))(int) *;\nvoid f(DWORD y);\n"),
            ("windows", "typedef int (* MY_ATTR (DWORD))[4] *;\nvoid f(DWORD y);\n"),
            ("windows", "typedef int (* MY_ATTR (DWORD))(int) const;\nvoid f(DWORD y);\n"),
            ("windows", "typedef int (* MY_ATTR (DWORD))(int) + 1;\nvoid f(DWORD y);\n"),
            ("windows", "typedef int (* MY_ATTR (DWORD)) [;\nvoid f(DWORD y);\n"),
            ("windows", "typedef int (* MY_ATTR (DWORD))(16);\nvoid f(DWORD y);\n"),
            ("windows", "typedef int (* (*cb)(HANDLE))(int) *;\nvoid f(HANDLE h);\n"),
            ("windows", "typedef int (* (*cb)(HANDLE))[4] *;\nvoid f(HANDLE h);\n"),
            ("windows", "typedef int (* (MY_CC *cb)(DWORD))(int) *;\nvoid f(DWORD y);\n"),
            ("windows", "typedef int (* (*cb)(HANDLE))(16);\nvoid f(HANDLE h);\n"),
            ("windows", "typedef int (* (*cb)(HANDLE))(int) const;\nvoid f(HANDLE h);\n"),
            ("windows", "typedef int (* (*cb)(HANDLE) MY_SUFFIX)(int);\nvoid f(HANDLE h);\n"),
            # Round-38: C11 §6.7.2.4p4 `_Atomic(` after `*` in parse_c_declarator.
            ("windows", "typedef int * _Atomic(*cb)(HANDLE);\nvoid f(HANDLE h);\n"),
            ("windows", "typedef int * _Atomic(*cb)(DWORD);\nvoid f(DWORD x);\n"),
            ("windows", "typedef int * _Atomic(cb)(DWORD);\nvoid f(DWORD x);\n"),
            ("windows", "typedef int A, * _Atomic(*cb)(HANDLE);\nvoid f(HANDLE h);\n"),
            ("windows", "typedef struct S { int x; } * _Atomic(*cb)(HANDLE);\nvoid f(HANDLE h);\n"),
            ("windows", "typedef int (* _Atomic(*cb)(int))(HANDLE);\nvoid f(HANDLE h);\n"),
            ("windows", "typedef int (* _Atomic(cb))(HANDLE);\nvoid f(HANDLE h);\n"),
            # C11 §6.7.2.4p3 `_Atomic`, duplicate specifiers, non-ObjC `<...>`, nested failed macros.
            ("windows", "typedef int MY_ATTR (_Atomic(int) int HANDLE);\nvoid f(HANDLE h);\n"),
            ("windows", "typedef int MY_ATTR (struct Foo int HANDLE);\nvoid f(HANDLE h);\n"),
            ("windows", "typedef int MY_ATTR (_Atomic(_Atomic(int)), HANDLE);\nvoid f(HANDLE h);\n"),
            ("windows", "typedef int MY_ATTR (_Atomic(const int), HANDLE);\nvoid f(HANDLE h);\n"),
            ("windows", "typedef int MY_ATTR (_Atomic(int [4]), HANDLE);\nvoid f(HANDLE h);\n"),
            ("windows", "typedef int MY_ATTR (_Atomic(int * const), HANDLE);\nvoid f(HANDLE h);\n"),
            ("windows", "typedef int MY_ATTR (int, size_t < HANDLE >);\nvoid f(HANDLE h);\n"),
            ("windows", "typedef int (*MY_ATTR)(size_t < HANDLE >);\nvoid f(HANDLE h);\n"),
            ("windows", "typedef int MY_ATTR (a, HANDLE < b >);\nvoid f(HANDLE h);\n"),
            ("apple", "typedef int MY_ATTR (int, size_t < CFBadRef >);\nvoid f(CFBadRef p);\n"),
            ("windows", "typedef int MY_ATTR (16, MY_WRAP(int, HANDLE));\nvoid f(HANDLE h);\n"),
            ("windows", "typedef int MY_ATTR (MY_WRAP(void *, HANDLE));\nvoid f(HANDLE h);\n"),
        ):
            self._refused(cn, hdr)
        # A condition inside an enumerator's value: only the lines that count are read.
        r_if, mod = self._classify("windows", "typedef enum { E1 = (\n#ifdef FOO\n1)\n#else\n2)\n#endif\n} HANDLE;\n"
                                "void f(HANDLE h);\n", ["f", "E1"])
        self.assertIn("public void f(i32 h)", mod)
        self.assertEqual("2", r_if.unit.consts["E1"].value)
        # Multi-variant WebIDL enum with an unclosed escaped string must set eval_failed (never shift indices).
        for idl in ('enum Bad { "a\\"\n, "ok" };\n', 'enum Bad { "ok", "a\\"\n };\n', 'enum Bad { "a\\"\n "ok" };\n',
                    'enum Bad { "ok", "a\\" };\n', 'enum Bad { "a\\" };\n', 'enum Bad { "ok", "bad"\n',
                    'enum Bad { "ok" "bad" };\n', 'enum Bad { , "ok" };\n', 'enum Bad { "ok", , "bad" };\n'):
            u_idl = found(self.convs["web"], {"bad.idl": idl})
            self.assertTrue(u_idl.types["Bad"].eval_failed, idl)
        for open_call in ('DISPATCH_DECL(bad_op, extra\n', 'int f_av(void) CF_AVAILABLE(10, 11\n'):
            with self.assertRaisesRegex(conventions.BindingError, "unterminated"):
                HeaderReader(self.convs["apple"], type_ranges=self.tr).read_text(open_call)
        _, real_u = self._classify("apple", "union RealU { void *p; } __attribute__((__transparent_union__));\nvoid f(union RealU x);\n", ["f"])
        self.assertIn("public class RealU {", real_u)
        self.assertIn('raw_f(@abiInside("union RealU") Address<u8> x)', real_u)
        self._refused("apple", "DISPATCH_DECL(foo);\ntypedef foo_t *foo_s;\nvoid f(foo_s x);\n")
        for bad in ("int (bad[(]);\nvoid f(bad x);\n", "int bad2[(][)];\nvoid f(bad2 x);\n"):
            self._refused("windows", f"typedef {bad}")
        # Valid C11 parenthesized declarators and `_Atomic(const int (*)(...))`.
        for hdr in (
            "typedef void MY_ATTR MyCb(int (a), HANDLE h);\nvoid f(HANDLE h);\n",
            "typedef void MY_ATTR MyCb(int (a)[4], HANDLE h);\nvoid f(HANDLE h);\n",
            "typedef void MY_ATTR MyCb(void (*(int))(int), HANDLE h);\nvoid f(HANDLE h);\n",
            "typedef void MY_ATTR MyCb(_Atomic(const int (*)(int)) p, HANDLE h);\nvoid f(HANDLE h);\n",
            "typedef void MY_ATTR MyCb(_Atomic(const int (*)[4]) p, HANDLE h);\nvoid f(HANDLE h);\n",
        ):
            self._classify("windows", hdr, ["f"])

    @unittest.skipUnless(sys.platform == "darwin" and os.environ.get("SDKROOT"), "needs the headers of a Mac")
    def test_what_headers_of_the_mac_declare(self) -> None:
        for nm, hdr, syms, clean in (
            ("disp", "#include <dispatch/dispatch.h>\nstatic inline size_t my_buf_fn(const uint8_t *buffer, size_t size) { return size; }\n",
             ["my_buf_fn", "dispatch_get_main_queue", "dispatch_get_global_queue"], ("buffer", "size", "offset", "region")),
            ("nsex", "#include <Foundation/NSException.h>\n",
             ["NSException.reason"], ("NSException", "exception")),
            ("metal", "#include <Metal/Metal.h>\n",
             ["MTLBinaryArchive.addComputePipelineFunctionsWithDescriptor:error:"],
             ("NSError", "MTLRenderPipelineState", "MTLComputePipelineState", "MTLDeviceNotificationName")),
            ("appkit", "#include <AppKit/NSCollectionViewCompositionalLayout.h>\n",
             ["NSCollectionLayoutGroupCustomItem.zIndex"], ("NSArray", "NSCollectionLayoutGroupCustomItem", "NSObject")),
            ("cg", "#include <CoreGraphics/CGPattern.h>\n", [], ("info", "context")),
        ):
            r = HeaderReader(self.convs["apple"], type_ranges=self.tr)
            r.read_text(hdr, names=[])
            for fb in clean:  # the name of a class or of a parameter is no typedef, and no typedef is empty
                self.assertTrue((known := r.unit.types.get(fb)) is None or known.target.base, (nm, fb))
            if syms:
                bound(self.convs["apple"], r.unit, syms)
        u_ak = read_c_headers(self.convs["apple"], [("AppKit/AppKit.h", True)], [], self.tr)
        for fb in ("NSObject", "NSSecureCoding", "NSArray", "NSError"):
            self.assertNotIn(fb, u_ak.types)
        self.assertEqual(u_ak.types["NSExceptionName"].target.base, "NSString")
        u_sec = read_c_headers(self.convs["apple"], [("Security/Security.h", True)], [], self.tr)
        for fb in ("size_t", "Boolean", "SecCertificateRef", "CFErrorDomain"):
            self.assertTrue(u_sec.types[fb].target.base, fb)
        u_cg = read_c_headers(self.convs["apple"], [("CoreGraphics/CoreGraphics.h", True)], [], self.tr)
        for fb in ("CGPoint", "CGSize", "CGVector", "CGRect"):
            self.assertEqual(u_cg.tags[fb].kind, "aggregate", fb)
        self.assertNotIn("CG_AVAILABLE_STARTING", u_cg.functions)
        self.assertIn("kCGColorSpaceSRGB", u_cg.consts)
        self.assertNotEqual(u_cg.functions["CGColorSpaceCreateDeviceRGB"].availability, "")
        self.assertNotIn("NS_ENUM", u_ak.functions)
        self.assertNotIn("NSColor.NS_SWIFT_UI_ACTOR", u_ak.functions)
        self.assertIn("NSColor.ignoresAlpha", u_ak.functions)
        self.assertIn("NSHapticFeedbackPattern", u_ak.types)
        bound(self.convs["apple"], u_cg, ["CGColorSpaceCreateDeviceRGB", "kCGColorSpaceSRGB"])
        fn_ax = u_ak.functions["NSAccessibilityPostNotificationWithUserInfo"]
        self.assertEqual((len(fn_ax.params), fn_ax.params[2].name, fn_ax.params[2].type.base,
                          fn_ax.params[2].type.pointers), (3, "userInfo", "NSDictionary", 1))
        bound(self.convs["apple"], u_ak, ["NSProtocolChecker.target", "NSObject.attemptRecoveryFromError:optionIndex:"])


if __name__ == "__main__":
    unittest.main()
