"""Display binary data and the active enum member without exposing storage."""

from types import SimpleNamespace

from src.devex.debug.backend.values import BtrcValuePresenter, LldbLocals
from tests.unit.debug.test_debug_components import FakeValue, FakeValueType


def _bytes(values, *, capacity=None):
    fields = ("__arc", "data", "len", "cap")
    kind = FakeValueType("struct Bytes", fields=fields)
    data = FakeValue(
        value_type=FakeValueType("char *", pointee=FakeValueType("char")),
        children=[FakeValue(unsigned=v) for v in values],
    )
    buffer = FakeValue(
        value_type=kind,
        members={
            "len": FakeValue(signed=len(values)),
            "cap": FakeValue(signed=len(values) if capacity is None else capacity),
            "data": data,
        },
    )
    return FakeValue(name="payload", value_type=FakeValueType("Bytes *", pointee=kind), pointee=buffer)


def _reading(tag, *, tag_type="Reading_Tag"):
    field = FakeValue(name="amount", value="42")
    payload = FakeValue(children=[field], members={"amount": field})
    return FakeValue(
        name="reading",
        value_type=FakeValueType("Reading", fields=("tag", "data")),
        members={
            "tag": FakeValue(value_type=FakeValueType(tag_type), value=tag),
            "data": FakeValue(members={"Count": payload}),
        },
    )


def test_binary_summary_includes_embedded_zeroes_and_stops_at_limit():
    presenter = BtrcValuePresenter(max_elements=2)
    data = _bytes([0, -1, 18])
    assert presenter.summarize(data) == "Bytes[00 ff ... +1]  (len=3)"
    assert [key for key, _ in presenter.children(data)] == ["[0]", "[1]"]
    assert presenter.summarize(_bytes([])) == "Bytes[]  (len=0)"
    assert presenter.summarize(_bytes([1, 2], capacity=1)) == "<error: invalid Bytes storage>"
    assert presenter.children(_bytes([1, 2], capacity=1)) == []
    data.unsigned = 0
    assert presenter.summarize(data) == "null"
    assert presenter.children(data) == []


def test_enum_summary_and_children_never_show_an_inactive_variant():
    presenter = BtrcValuePresenter()
    count = _reading("Reading_Count_TAG")
    assert presenter.summarize(count) == "Reading.Count(amount=42)"
    assert [(key, value.GetValue()) for key, value in presenter.children(count)] == [("amount", "42")]
    empty = _reading("Reading_Empty_TAG")
    assert presenter.summarize(empty) == "Reading.Empty"
    assert presenter.children(empty) == []
    assert presenter.classify(_reading("Reading_Count_TAG", tag_type="int")) == "plain"
    assert presenter.classify(_reading("101")) == "plain"


def test_nullable_scalar_does_not_dereference_plain_nonzero_pointers():
    kind = FakeValueType("int *", pointee=FakeValueType("int"))
    presenter = BtrcValuePresenter()
    assert presenter.summarize(FakeValue(value_type=kind, value="0x0000", unsigned=0)) == "null"
    assert presenter.summarize(FakeValue(value_type=kind, value="0x0010", unsigned=16)) == "0x0010"
    assert presenter.summarize(FakeValue(value_type=kind, value=None, unsigned=0)) == ""


def test_terminal_locals_command_uses_adapter_summaries_and_hides_temporaries():
    values = [_bytes([0, 255]), FakeValue(name="__btrc_result", value="42"), _reading("Reading_Empty_TAG")]
    variables = SimpleNamespace(GetSize=lambda: len(values), GetValueAtIndex=values.__getitem__)
    frame = SimpleNamespace(IsValid=lambda: True, GetVariables=lambda *args: variables)
    messages = []
    command = LldbLocals(None, {})
    command(None, "", SimpleNamespace(GetFrame=lambda: frame), SimpleNamespace(AppendMessage=messages.append))
    assert messages == ["payload = Bytes[00 ff]  (len=2)", "reading = Reading.Empty"]
