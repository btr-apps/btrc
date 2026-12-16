"""Writable inline record arguments must stay inside the call on both frontends."""

from pathlib import Path

import pytest

from tests.unit.btrc.dual_frontend_harness import compile_snippet_pair
from tests.unit.btrc.production_readiness_harness import compile_diagnostic_pair, run_strict_pair

RECORDS = """
struct Channel { int samples[2]; int cursor; };
struct History { struct Channel left; int count; };
"""

UPDATE = """
class Update {
    class int push(struct Channel* channel, int sample) {
        int pos = channel->cursor;
        channel->samples[pos] = sample;
        channel->cursor = (pos + 1) & 1;
        return channel->samples[pos];
    }

    class int step(struct History* state, int sample) {
        if (state == null) { return 0; }
        struct Channel previous = state->left;
        state->left = previous;
        state->count++;
        return Update.push(&state->left, sample) + state->count;
    }
}
"""


def test_inline_record_writes_and_nested_array_forwarding(semantic_btrcc: Path, tmp_path: Path) -> None:
    source = RECORDS + UPDATE + """
class Meter {
    private struct History history;
    public int feed(int sample) { return Update.step(&self.history, sample); }
}
int main() {
    Meter meter = new Meter();
    if (meter.feed(4) != 5) { return 1; }
    return meter.feed(5) == 7 ? 0 : 2;
}
"""
    compiled = compile_snippet_pair(semantic_btrcc, tmp_path, source, "program")
    assert compiled[0][1].read_bytes() == compiled[1][1].read_bytes()
    run_strict_pair(compiled, tmp_path)


@pytest.mark.parametrize(
    "source",
    [
        pytest.param(
            UPDATE + """
class Meter { public struct History history; }
int main() {
    Meter meter = new Meter();
    Update.step(&meter.history, 1);
    return Update.step((struct History*)meter, 2);
}
""",
            id="mutable-proof-does-not-authorize-cast-of-owner",
        ),
        pytest.param(
            """
struct Channel* retained;
void leak(struct Channel* channel) { channel->cursor++; retained = channel; }
void step(struct History* state) { state->count++; leak(&state->left); }
class Meter { public struct History history; }
int main() { Meter meter = new Meter(); step(&meter.history); return 0; }
""",
            id="nested-callee-retains-address",
        ),
        pytest.param(
            """
void step(struct History* state) { ((int*)state)[0] = 1; }
class Meter { public struct History history; }
int main() { Meter meter = new Meter(); step(&meter.history); return 0; }
""",
            id="write-through-representation-cast",
        ),
    ],
)
def test_inline_record_does_not_permit_escape_or_reinterpretation(
    semantic_btrcc: Path, tmp_path: Path, source: str
) -> None:
    for result in compile_diagnostic_pair(semantic_btrcc, tmp_path, RECORDS + source):
        assert result.returncode != 0
        assert "parameter is not proven borrow-only" in result.stderr
