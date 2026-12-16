"""Strict-C checks for minimal managed-string helper closures."""

import subprocess
import sys
from pathlib import Path

import pytest

from src.compiler.python.runtime.catalog import RuntimeHelperCatalog
from tests.harness.toolchains import HOST_C_COMPILERS

RUNTIME_CATALOG = RuntimeHelperCatalog()
STRING_OWNERSHIP = {helper.name: helper for helper in RUNTIME_CATALOG.definitions_in_category("string_ownership")}

NO_C11_COMPILER = not HOST_C_COMPILERS or sys.platform == "win32"

HEADERS = """\
#include <limits.h>
#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>
#include <stdatomic.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
"""

ROOT_PROGRAMS = {
    "__btrc_string_registry": """
int main(void) {
    BtrcStringEntry entry = {NULL, 0, 0, NULL};
    bool valid = entry.value == NULL && __btrc_string_shards[0].buckets == NULL
            && __btrc_string_shards[0].bucket_count == 0;
    return valid ? 0 : 1;
}
""",
    "__btrc_string_registry_lock_state": """
int main(void) {
    int was_set = atomic_exchange_explicit(
            &__btrc_string_shard_locks[0].word, 1, memory_order_acquire);
    atomic_store_explicit(
            &__btrc_string_shard_locks[0].word, 0, memory_order_release);
    return was_set ? 1 : 0;
}
""",
    "__btrc_string_registry_lock": """
int main(void) { __btrc_string_shard_acquire(0); __btrc_string_shard_release(0); return 0; }
""",
    "__btrc_string_registry_hash": """
int main(void) { const char value = 0; return __btrc_string_registry_hash(&value, 64) < 64 ? 0 : 1; }
""",
    "__btrc_string_registry_slot": """
int main(void) { BtrcStringShard shard = {0}; const char value = 0; return *__btrc_string_registry_slot(&shard, &value) == NULL ? 0 : 1; }
""",
    "__btrc_string_batch_state": """
int main(void) { return 0; }
""",
    "__btrc_string_registry_resize": """
int main(void) {
    BtrcStringShard shard = {0};
    __btrc_string_registry_resize(&shard, __btrc_string_registry_capacity(&shard));
    if (shard.buckets != NULL || shard.bucket_count != 0) return 2;
    __btrc_string_registry_resize(&shard, 97);
    BtrcStringEntry** original = shard.buckets;
    __btrc_string_registry_resize(&shard, 128);
    bool valid = shard.bucket_count == 128
        && original == shard.buckets;
    free(shard.buckets);
    return valid ? 0 : 1;
}
""",
    "__btrc_string_adopt": """
int main(void) {
    char* value = (char*)__btrc_safe_realloc(NULL, 2);
    value[0] = 'x'; value[1] = '\\0';
    return __btrc_string_adopt(value) == value ? 0 : 1;
}
""",
    "__btrc_string_retain": """
int main(void) {
    const char value[] = "borrowed";
    return __btrc_string_retain(value) == value ? 0 : 1;
}
""",
    "__btrc_string_release": """
int main(void) { const char value[] = "borrowed"; __btrc_string_release(value); return 0; }
""",
    "__btrc_string_live_count": """
int main(void) { return __btrc_string_live_count() == 0 ? 0 : 1; }
""",
    "__btrc_string_alloc": """
int main(void) { char* value = __btrc_string_alloc(0); return value[0] == '\\0' ? 0 : 1; }
""",
    "__btrc_string_or_empty": """
int main(void) { return __btrc_string_or_empty(NULL)[0] == '\\0' ? 0 : 1; }
""",
    "__btrc_repeat": """
int main(void) {
    char* repeated = __btrc_repeat("ab", 3);
    char* empty = __btrc_repeat("", INT_MAX);
    char* null_string = __btrc_repeat(NULL, 1);
    return strcmp(repeated, "ababab") == 0 && empty[0] == '\\0'
            && null_string[0] == '\\0' ? 0 : 1;
}
""",
}


@pytest.mark.skipif(NO_C11_COMPILER, reason="requires a C11 compiler")
@pytest.mark.parametrize("c_compiler", HOST_C_COMPILERS, ids=lambda path: Path(path).name)
@pytest.mark.parametrize("root", ROOT_PROGRAMS)
def test_minimal_string_helper_root_is_warning_clean(tmp_path: Path, c_compiler: str, root: str):
    helpers = RUNTIME_CATALOG.definitions_for({root})
    names = {helper.name for helper in helpers}
    if root == "__btrc_string_retain":
        assert "__btrc_string_registry" in names
        assert "__btrc_string_live_count" not in names

    if root in {"__btrc_string_registry_slot", "__btrc_string_registry_resize"}:
        assert "__btrc_string_registry_lock_state" not in names
    runtime = "\n\n".join(helper.c_source for helper in helpers)
    _compile_and_run(tmp_path, c_compiler, runtime, ROOT_PROGRAMS[root], root.removeprefix("__btrc_"))


@pytest.mark.skipif(NO_C11_COMPILER, reason="requires a C11 compiler")
@pytest.mark.parametrize("c_compiler", HOST_C_COMPILERS, ids=lambda path: Path(path).name)
def test_string_storage_survives_duplicate_adoption_and_rehash(tmp_path: Path, c_compiler: str):
    roots = {
        "__btrc_allocation_count",
        "__btrc_string_alloc",
        "__btrc_string_retain",
        "__btrc_string_release",
        "__btrc_string_live_count",
    }
    runtime = "\n\n".join(helper.c_source for helper in RUNTIME_CATALOG.definitions_for(roots))
    program = r"""
int main(void) {
    unsigned long long before = __btrc_allocation_count();
    char* text = __btrc_string_alloc(3);
    if (__btrc_allocation_count() != before + 1 || text[3] != '\0') return 1;
    memcpy(text, "abc", 3);
    char* external = (char*)__btrc_safe_realloc(NULL, 4);
    memcpy(external, "def", 4);
    if (__btrc_string_adopt(external) != external || __btrc_string_adopt(text) != text) return 2;
    if (__btrc_string_live_count() != 2) return 3;
    __btrc_string_registry_resize(&__btrc_string_shards[__btrc_string_shard_index(text, __BTRC_STRING_SHARD_COUNT)], 16);
    __btrc_string_registry_resize(&__btrc_string_shards[__btrc_string_shard_index(external, __BTRC_STRING_SHARD_COUNT)], 16);
    __btrc_string_retain(text);
    __btrc_string_release(text);
    if (strcmp(text, "abc") || strcmp(external, "def")) return 4;
    __btrc_string_release(text);
    __btrc_string_release(external);
    return __btrc_string_live_count() == 0 ? 0 : 5;
}
"""
    _compile_and_run(tmp_path, c_compiler, runtime, program, "string_storage")


def _compile_and_run(tmp_path: Path, c_compiler: str, runtime: str, program: str, name: str):
    source = tmp_path / f"{name}.c"
    binary = source.with_suffix("")
    source.write_text(f"{HEADERS}\n{runtime}\n{program}")
    compiled = subprocess.run(
        [
            c_compiler,
            "-std=c11",
            "-pedantic-errors",
            "-Wall",
            "-Wextra",
            "-Werror",
            str(source),
            "-o",
            str(binary),
        ],
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert compiled.returncode == 0, compiled.stderr
    executed = subprocess.run([binary], capture_output=True, text=True, timeout=15)
    assert executed.returncode == 0, executed.stderr


def test_every_managed_string_ownership_helper_has_a_minimal_c11_case():
    assert set(STRING_OWNERSHIP) <= ROOT_PROGRAMS.keys()
