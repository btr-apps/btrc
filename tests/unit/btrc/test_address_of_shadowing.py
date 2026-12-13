"""Taking the address of a local or parameter must follow the nearest binding."""

from pathlib import Path

from tests.unit.btrc.dual_frontend_harness import compile_snippet_pair, strict_c11_matrix

PROGRAM = """
struct Message { int code; };
int event(int value) { return value + 1; }
int readMessage(const struct Message* message) { return message->code; }
int readNumber(const int* number) { return *number; }
int fromLocal() {
    struct Message event = {41};
    return readMessage(&event);
}
int fromParameter(int event) { return readNumber(&event); }
int main() {
    int (*callback)(int) = &event;
    if (callback(fromLocal()) != 42) { return 1; }
    if (fromParameter(7) != 7) { return 2; }
    return 0;
}
"""


def test_address_of_shadowed_function(semantic_btrcc: Path, tmp_path: Path) -> None:
    native, reference = compile_snippet_pair(semantic_btrcc, tmp_path, PROGRAM, "program")
    assert native[1].read_bytes() == reference[1].read_bytes()
    strict_c11_matrix(native, tmp_path)
    strict_c11_matrix(reference, tmp_path)
