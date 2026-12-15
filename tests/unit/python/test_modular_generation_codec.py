"""The incremental generation writer must emit the exact v9 bytes of a full encode."""

from dataclasses import replace

from src.compiler.python.application.modular import (
    ModularCachedWarning,
    ModularGenerationRecord,
    ModularGenGroupRow,
    ModularGroupRecord,
    ModularTextWriter,
)
from src.compiler.python.application.modules import ModularGenUnitRow


def _generation() -> ModularGenerationRecord:
    generation = ModularGenerationRecord(context="context", program_exports=["export"])
    for name in ("é", "changing", "Å", "sibling"):
        generation.group_rows.append(ModularGenGroupRow(name, "source", "", "key", "", "", "", "", 1))
        generation.group_records.append(
            ModularGroupRecord(
                group=name,
                symbol_names=[name],
                symbol_files=[name + ".btrc"],
                warnings=[ModularCachedWarning("café\n", name, 1, 3, "line", True)],
            )
        )
        generation.unit_rows.append(
            ModularGenUnitRow(name, name, name, "key", "text", True, "scope", headers=((name, "hash", "key", False),))
        )
    return generation


def test_incremental_rows_match_full_encoding(monkeypatch):
    original = _generation().to_text()
    prior = ModularGenerationRecord.from_text(original, incremental=True)
    assert prior is not None
    groups, records, units = list(prior.group_rows), list(prior.group_records), list(prior.unit_rows)
    groups[1] = replace(groups[1], source_digest="new source")
    records[1] = replace(records[1], symbol_names=["renamed"])
    units[1] = replace(units[1], headers=(), module_roots=("newRoot",))
    prior.program_exports.append("trailing change")
    expected = replace(prior, group_rows=groups, group_records=records, unit_rows=units).to_text()
    copied = []
    append = ModularTextWriter.append_rows

    def observe(writer, data, offsets, start, end):
        copied.extend(range(start, end))
        append(writer, data, offsets, start, end)

    monkeypatch.setattr(ModularTextWriter, "append_rows", observe)
    assert prior.next_text(groups, records, units) == expected
    assert copied == [0, 2, 3] * 3
    assert (
        prior.next_text(groups[::-1], records[:-1], units[::-1])
        == replace(prior, group_rows=groups[::-1], group_records=records[:-1], unit_rows=units[::-1]).to_text()
    )


def test_noncanonical_rows_reencode_and_damaged_generations_miss():
    original = _generation().to_text()
    assert ModularGenerationRecord.from_text(original[:-1], incremental=True) is None
    assert ModularGenerationRecord.from_text(original.replace("2:é", "3:é", 1), incremental=True) is None
    noncanonical = original.replace("2:é", "02:é", 1)
    prior = ModularGenerationRecord.from_text(noncanonical, incremental=True)
    assert prior is not None
    assert prior.next_text(list(prior.group_rows), list(prior.group_records), list(prior.unit_rows)) == original
    decoded = ModularGenerationRecord.from_text(original, incremental=True)
    assert decoded is not None
    decoded.group_records[0].symbol_names[0] = "in place"
    assert decoded.next_text(decoded.group_rows, decoded.group_records, decoded.unit_rows) == decoded.to_text()
    assert ModularGenerationRecord.from_text(decoded.to_text()) == decoded
