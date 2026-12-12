"""A sequenced read copies a value without changing the indexed storage's qualifiers."""

from pathlib import Path

import pytest

from tests.harness.toolchains import requires_host_c_compiler
from tests.unit.btrc.dual_frontend_harness import compile_snippet_pair, strict_c11_matrix

SAMPLE = """
const float* samples(const float* data) { return data; }

int main() {
    const float data[2] = {0.0f, 1.0f};
    uint j = 1u;
    return samples(data)[j] == 1.0f ? 0 : 1;
}
"""

ALIASED_SAMPLE = """
typedef const float Reading;
typedef Reading Sample;

Sample* samples(Sample* data) { return data; }

int main() {
    Sample data[2] = {0.0f, 1.0f};
    uint j = 1u;
    return samples(data)[j] == 1.0f ? 0 : 1;
}
"""

ORDERED_READ = """
int sequence = 0;

const float* samples(const float* data) {
    sequence = sequence * 10 + 1;
    return data;
}

int offset() {
    sequence = sequence * 10 + 2;
    return 1;
}

int main() {
    const float data[2] = {2.0f, 3.0f};
    float result = samples(data)[offset()];
    return result == 3.0f && sequence == 12 ? 0 : 1;
}
"""

POINTER_RESULT = """
const float** channels(const float** data) { return data; }

int main() {
    const float sample = 4.0f;
    const float* data = &sample;
    int j = 0;
    const float* selected = channels(&data)[j];
    return selected == data && *selected == 4.0f ? 0 : 1;
}
"""


@requires_host_c_compiler
@pytest.mark.parametrize(
    "source",
    [SAMPLE, ALIASED_SAMPLE, ORDERED_READ, POINTER_RESULT],
    ids=["scalar", "typedef", "ordered", "pointer"],
)
def test_sequenced_const_index_result(semantic_btrcc: Path, tmp_path: Path, source: str) -> None:
    selfhost, reference = compile_snippet_pair(semantic_btrcc, tmp_path, source, "program")
    assert selfhost[1].read_bytes() == reference[1].read_bytes()
    for artifact in (selfhost, reference):
        strict_c11_matrix(artifact, tmp_path)
