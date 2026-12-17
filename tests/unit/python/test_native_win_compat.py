import os
import shutil
import subprocess
from pathlib import Path

import pytest

from tests.harness.toolchains import RUN_TIMEOUT, ZIG_CROSS_COMPILE_TIMEOUT
from tests.native.win_compat.build import build as build_compat

ROOT = Path(__file__).resolve().parents[3]
WIN = ROOT / "src" / "runtime" / "windows-posix"
NATIVE_TESTS = ROOT / "tests" / "native"
# A cold wine prefix initializes before the first program runs.
WINE_RUN_TIMEOUT = 300


def _run_windows_binary(executable: Path) -> None:
    if os.name == "nt":
        subprocess.run([str(executable)], check=True, timeout=RUN_TIMEOUT)
        return
    wine = shutil.which("wine64") or shutil.which("wine")
    if wine:
        subprocess.run([wine, str(executable)], check=True, timeout=WINE_RUN_TIMEOUT)


def test_windows_filesystem_shims_never_follow_reparse_points() -> None:
    source = (WIN / "btrc_win_compat.h").read_text()
    realpath_source = (WIN / "btrc_win_realpath.h").read_text()
    assert "#include <windows.h>" not in source
    assert "#define BTRC_WIN_GET_FILE_ATTRIBUTES GetFileAttributesA" in source
    assert '#include "btrc_win_errors.h"' in source
    assert "FILE_ATTRIBUTE_REPARSE_POINT" in source
    assert "BTRC_WIN_REMOVE_DIRECTORY(path)" in source
    assert "#define lstat stat" not in source
    assert "btrc_lstat" in source
    assert "btrc_unlink" in source
    assert "#define mkdir(path, mode) ((void)(mode), _mkdir(path))" in source
    assert '#include "btrc_win_realpath.h"' in source
    assert "GetFinalPathNameByHandleW" in realpath_source
    assert "CreateFileW" in realpath_source
    assert "MultiByteToWideChar" in realpath_source
    assert "_MAX_PATH" not in realpath_source
    assert "_fullpath" not in realpath_source
    assert '#include "WinPathPolicy.generated.h"' in realpath_source
    policy = (WIN / "WinPathPolicy.btrc").read_text()
    assert "path == null || resolved != null" in policy
    assert "memcpy(resolved" not in policy
    create_file = policy.index("void* file = win_open_directory(input)")
    capture_error = policy.index("win_path_status()", create_file)
    free_input = policy.index("free(input)", create_file)
    map_error = policy.index("win_path_error(", free_input)
    assert create_file < capture_error < free_input < map_error
    assert "#define O_CLOEXEC _O_NOINHERIT" in source
    assert "flags & (O_DIRECTORY | O_NOFOLLOW)" in source
    assert "errno = ENOTSUP" in source
    assert "btrc_win_popen" in source
    assert "#define popen btrc_win_popen" in source
    assert "btrc_win_pclose" in source
    assert "#define pclose btrc_win_pclose" in source
    assert "btrc_win_localeconv" in source
    assert "#define localeconv btrc_win_localeconv" in source
    assert "btrc_win_fsync" in source
    assert "#define fsync btrc_win_fsync" in source


def test_windows_posix_overlays_keep_real_shims_and_prune_empty_stubs() -> None:
    """Real Windows POSIX overlays stay present; empty tombstone stubs stay pruned."""
    for header in (
        "btrc_win_compat.h",
        "btrc_win_errors.h",
        "btrc_win_match_bytes.h",
        "MatchBytesPolicy.generated.h",
        "RegexPolicy.generated.h",
        "GlobPolicy.generated.h",
        "FnmatchPolicy.generated.h",
        "btrc_win_realpath.h",
        "WinPathPolicy.generated.h",
        "fnmatch.h",
        "glob.h",
        "regex.h",
        "sys/file.h",
    ):
        assert (WIN / header).is_file(), header
    for pruned in (
        "arpa/inet.h",
        "grp.h",
        "netinet/in.h",
        "poll.h",
        "pwd.h",
        "sys/resource.h",
        "sys/select.h",
        "sys/socket.h",
        "sys/wait.h",
        "termios.h",
    ):
        assert not (WIN / pruned).exists(), pruned


@pytest.mark.parametrize("declared_mkdtemp", [False, True], ids=["legacy-crt", "declared-crt"])
def test_windows_compat_header_is_safe_across_translation_units(
    tmp_path: Path,
    declared_mkdtemp: bool,
) -> None:
    zig = shutil.which("zig")
    if not zig:
        pytest.skip("zig cross compiler is unavailable")
    declarations = []
    if declared_mkdtemp:
        # Newer MinGW declares mkdtemp before our forced compatibility include.
        # Keep that boundary exercised even when CI uses older CRT headers.
        header = tmp_path / "crt-declarations.h"
        header.write_text("#include <stdlib.h>\nchar *__cdecl mkdtemp(char *template_path);\n")
        declarations = ["-include", str(header)]
    executable = tmp_path / "win-compat.exe"
    build_compat(zig, executable, declarations)
    _run_windows_binary(executable)


def test_windows_error_and_open_flag_seams_fail_closed(tmp_path: Path) -> None:
    zig = shutil.which("zig")
    if not zig:
        pytest.skip("zig cross compiler is unavailable")
    executable = tmp_path / "win-compat-error-seam.exe"
    subprocess.run(
        [
            zig,
            "cc",
            "-target",
            "x86_64-windows-gnu",
            "-std=c11",
            "-Wall",
            "-Wextra",
            "-Werror",
            "-pedantic",
            "-DBTRC_WIN_GET_LAST_ERROR=btrc_test_get_last_error",
            "-DBTRC_WIN_GET_FILE_ATTRIBUTES=btrc_test_get_file_attributes",
            "-DBTRC_WIN_REMOVE_DIRECTORY=btrc_test_remove_directory",
            "-I",
            str(WIN),
            "-include",
            str(WIN / "btrc_win_compat.h"),
            str(NATIVE_TESTS / "win_compat_error_seam.c"),
            "-o",
            str(executable),
        ],
        check=True,
        timeout=ZIG_CROSS_COMPILE_TIMEOUT,
    )
    _run_windows_binary(executable)
