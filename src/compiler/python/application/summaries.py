"""Per-group summaries of an analyzed program (modular compilation, stage M1).

docs/design/modular-compilation.md, section 5. Each group's file holds, for
every callable with an analyzed body the group declares, the facts a caller
in another group may use without reading that body. An exact cache hit
restores the requested files after verifying the generation's receipt.
btrcc writes the same bytes (pipeline/GroupSummaries.btrc).
"""

from __future__ import annotations

import hashlib

from ..analyzer.ownership import OwnershipAnalyzer
from ..frontend.sources import CompilationGroups
from ..syntax.ast.generated import ClassDecl, FunctionDecl, MethodDecl, PropertyDecl
from ..syntax.ast.interface_file import InterfaceFile, InterfaceIndex
from ..syntax.ast.summary_file import CallableSummary, SummaryFile
from .modules import ModuleUnitCompiler, ModuleUnitStore, ProgramInterface


class GroupSummaries:
    """Collect and write the summary file of every group."""

    PROGRAM_FILE = "program.bts"
    ROW_BYTES = 3 * 64

    @staticmethod
    def file_name(group: str) -> str:
        return (
            GroupSummaries.PROGRAM_FILE
            if group == CompilationGroups.PROGRAM
            else f"{ModuleUnitCompiler.unit_name(group)}.bts"
        )

    @classmethod
    def files(cls, analyzed, groups: CompilationGroups) -> dict[str, bytes]:
        """File name to bytes, one file per group, the program group included."""
        by_group: dict[str, dict[str, CallableSummary]] = {
            name: {} for name in (CompilationGroups.PROGRAM, *groups.names())
        }
        unreached = analyzed.unreached_stdlib_bodies
        blocking = analyzed.inferred_blocking_effects
        realtime = analyzed.realtime_witnesses
        nonreturning = analyzed.nonreturning_callable_ids

        def add(group: str, label: str, callable_: FunctionDecl | MethodDecl | None = None) -> None:
            if callable_ is not None and (callable_.body is None or id(callable_.body) in unreached):
                return
            category, operation, path = realtime.get(label, ("", "", ()))
            summary = CallableSummary(
                label,
                blocking.get(label, ""),
                category,
                operation,
                path,
                callable_ is not None and id(callable_) in nonreturning,
                tuple(sorted(OwnershipAnalyzer.owned_transfer_param_indices(callable_))) if callable_ else (),
                analyzed.borrow_only_parameters.get(id(callable_), ()) if callable_ else (),
            )
            by_group.setdefault(group, {}).setdefault(label, summary)

        for declaration in analyzed.program.declarations:
            group = groups.group_of(getattr(declaration, "source_file", None))
            if isinstance(declaration, FunctionDecl):
                add(group, declaration.name, declaration)
            elif isinstance(declaration, ClassDecl) and not declaration.is_aspect:
                for member in declaration.members:
                    if isinstance(member, MethodDecl):
                        add(group, f"{declaration.name}.{member.name}", member)
                    elif isinstance(member, PropertyDecl):
                        # Auto accessors have implicit bodies. A managed property still performs ARC.
                        if member.has_getter and id(member.getter_body) not in unreached:
                            add(group, f"{declaration.name}.{member.name}.get")
                        if member.has_setter and id(member.setter_body) not in unreached:
                            add(group, f"{declaration.name}.{member.name}.set")
        return {cls.file_name(group): SummaryFile.write(entries.values()) for group, entries in by_group.items()}

    @classmethod
    def publish(
        cls,
        store: ModuleUnitStore,
        identity: str,
        groups: CompilationGroups,
        files: dict[str, bytes],
        interfaces: ProgramInterface,
        input_path: str | None,
    ) -> None:
        """Publish the receipt last. Each group binds the name, summary and interface hashes."""
        remaining = interfaces.remaining - sum(map(len, files.values()))
        if len(files) > ProgramInterface.MAX_SNAPSHOT_GROUPS or remaining < 0:
            return
        rows = []
        for group in (CompilationGroups.PROGRAM, *sorted(groups.names())):
            name = cls.file_name(group)
            owner = "group:" + group if group else "<stdlib>"
            summary = ProgramInterface.store_binary(store, "summary-file-v5", owner, files[name], input_path)
            index = interfaces.interface_hashes.get(owner)
            if index is None:
                # A source group may declare nothing. Give it a real, empty
                # index so a missing receipt field is never a valid shortcut.
                empty = InterfaceFile.write((), ProgramInterface.callable_body)
                remaining -= len(empty)
                if remaining < 0:
                    return
                index = ProgramInterface.store_binary(store, "group-interface-file-v1", owner, empty, input_path)
            rows.append(hashlib.sha256(name.encode()).hexdigest() + summary + index)
        store.store_module_unit(identity, "summary-generation-v1", "".join(rows), input_path)

    @classmethod
    def restore(
        cls, store: ModuleUnitStore, identity: str, groups: CompilationGroups, input_path: str | None
    ) -> dict[str, bytes] | None:
        """A missing or corrupt group invalidates the whole generation."""
        names = groups.names()
        if len(names) >= ProgramInterface.MAX_SNAPSHOT_GROUPS:
            return None
        receipt = store.load_module_unit(identity, input_path)
        if (
            receipt is None
            or receipt[0] != "summary-generation-v1"
            or len(receipt[1]) != cls.ROW_BYTES * (1 + len(names))
        ):
            return None
        remaining = ProgramInterface.MAX_SNAPSHOT_BYTES
        files = {}
        try:
            for i, group in enumerate((CompilationGroups.PROGRAM, *sorted(names))):
                name = cls.file_name(group)
                owner = "group:" + group if group else "<stdlib>"
                row = receipt[1][cls.ROW_BYTES * i : cls.ROW_BYTES * (i + 1)]
                if row[:64] != hashlib.sha256(name.encode()).hexdigest():
                    return None
                data = ProgramInterface.load_binary(store, "summary-file-v5", owner, row[64:128], remaining, input_path)
                SummaryFile.read(data)
                remaining -= len(data)
                files[name] = data
                data = ProgramInterface.load_binary(
                    store, "group-interface-file-v1", owner, row[128:], remaining, input_path
                )
                InterfaceIndex(data)
                remaining -= len(data)
        except ValueError, OSError:
            return None
        return files
