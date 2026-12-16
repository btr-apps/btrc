"""A program header belongs to its readers. Native tables still bind every open unit."""

from dataclasses import replace

import pytest

from src.compiler.python.application.modules import ModularHeaderIndex, ModuleUnitRecord
from src.compiler.python.ir.nodes import IRInclude
from tests.unit.python.test_module_record_interchange import (
    _driver,
    _record,
    module_record_driver,  # noqa: F401
)


def _index(*symbols, wrapper="provider", closed=False):
    index = ModularHeaderIndex.__new__(ModularHeaderIndex)
    index.freestanding = False
    index.closed_groups = {"Shared"} if closed else set()
    index.user_directives = []
    index.native_header_names = {"service.h": {"readValue"}, "config.h": {"mode"}}
    index.native_includes = [IRInclude(header=h, is_system=False) for h in index.native_header_names]
    index.native_handle_tags = set()
    index.native_wrapper_owners = {"readValue": wrapper}
    index.set_program_header_symbols(frozenset(symbols), bool(symbols))
    return index


def _unit(index):
    return replace(
        _record("Shared"),
        defines_entry=False,
        declaration_table=index.group_prologue_digest("Shared"),
        headers=(("shared.h", "c" * 64, "header-key", True),),
    )


@pytest.mark.parametrize("closed", [True, False])
@pytest.mark.parametrize("producer_symbol", ["", "EditorModel"])
def test_prologue_reuse_checks_both_ends_and_preserves_native_ownership(closed, producer_symbol):
    seed = _index(*([producer_symbol] if producer_symbol else []), closed=closed)
    client = _index("PlayerModel", closed=closed)
    headers = {"shared.h": "struct Track;\n"}
    original = _unit(seed)
    candidate = seed.bind_prologue("Shared", original, headers)
    assert candidate.declaration_table != client.group_prologue_digest("Shared")
    assert client.accepts_seed_prologue("Shared", candidate, headers)
    assert not client.accepts_seed_prologue("Shared", replace(candidate, uses_program_header=True), headers)
    assert not client.accepts_seed_prologue("Shared", replace(candidate, defines_entry=True), headers)
    assert not client.accepts_seed_prologue("Shared", candidate, {})
    for symbol in ("Track", "marker"):
        reader = _index(symbol, closed=closed)
        assert not reader.accepts_seed_prologue("Shared", candidate, headers)
        assert not reader.bind_prologue("Shared", _unit(reader), headers).independent_table
    other = _index("OtherModel", wrapper="different", closed=closed)
    assert other.accepts_seed_prologue("Shared", candidate, headers) == closed
    if not closed:
        client.native_includes.reverse()
        client.set_program_header_symbols(client.program_header_symbols, True)
        assert not client.accepts_seed_prologue("Shared", candidate, headers)
        client.native_includes.reverse()
        client.native_header_names["service.h"].add("anotherBinding")
        client.set_program_header_symbols(client.program_header_symbols, True)
        assert not client.accepts_seed_prologue("Shared", candidate, headers)


def test_independence_receipt_is_shared_and_malformed_digests_miss(tmp_path, module_record_driver):
    seed = _index("EditorModel")
    record = seed.bind_prologue("Shared", _unit(seed), {"shared.h": "struct Track;\n"})
    assert record.independent_table
    path = tmp_path / "receipt.txt"
    metadata = record.to_text()
    path.write_text(metadata)
    exchange = _driver(module_record_driver, "read", path, record.group)
    assert exchange.returncode == 0, exchange.stderr
    assert exchange.stdout == metadata + "\n"
    assert ModuleUnitRecord.from_text(exchange.stdout[:-1], record.text, record.group) == record
    for digest in ("", "bad", "F" * 64):
        broken = metadata.replace(record.independent_table, digest)
        path.write_text(broken)
        assert ModuleUnitRecord.from_text(broken, record.text, record.group) is None
        assert _driver(module_record_driver, "read", path, record.group).returncode == 2


def test_generic_class_and_method_keys_keep_their_real_headers():
    def inputs(index, argument="point.h"):
        index.group_rank = {"Shared": 0, "Point": 1}
        index.group_headers = {"Shared": "shared.h", "Point": argument}
        index.inst_arg_groups = {"Box_Point": ("Point",), "Box_Point_get": ("Point",)}
        index.method_owner_generic_class = {"Box_Point_get": "Box_Point"}
        index.inst_header_by_class = {"Box_Point": "box.h"}
        return (
            index.instance_inputs("class", "Box_Point", "Shared"),
            index.instance_inputs("method", "Box_Point_get", "Shared"),
        )

    seed = inputs(_index("EditorModel"))
    assert seed == inputs(_index("PlayerModel"))
    assert seed[0][1:] == ("shared.h", "point.h")
    assert seed[1][1:] == ("shared.h", "point.h", "box.h")
    assert seed != inputs(_index("PlayerModel"), "other.h")
    assert seed != inputs(_index("PlayerModel", wrapper="other"))
