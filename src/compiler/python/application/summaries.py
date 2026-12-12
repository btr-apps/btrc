"""Per-group summaries of an analyzed program (modular compilation, stage M1).

docs/design/modular-compilation.md, section 5. Each group's file holds, for
every callable with an analyzed body the group declares, the facts a caller
in another group may use without reading that body. Stage M1 computes them
from whole-program analysis and writes them on request; nothing reads them
yet. btrcc writes the same bytes (pipeline/GroupSummaries.btrc).
"""

from __future__ import annotations

from ..analyzer.ownership import OwnershipAnalyzer
from ..frontend.sources import CompilationGroups
from ..syntax.ast.generated import ClassDecl, FunctionDecl, MethodDecl
from ..syntax.ast.summary_file import CallableSummary, SummaryFile
from .modules import ModuleUnitCompiler


class GroupSummaries:
    """Collect and write the summary file of every group."""

    PROGRAM_FILE = "program.bts"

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

        def add(group: str, label: str, callable_: FunctionDecl | MethodDecl) -> None:
            if callable_.body is None or id(callable_.body) in unreached:
                return
            category, operation, path = realtime.get(label, ("", "", ()))
            summary = CallableSummary(
                label,
                blocking.get(label, ""),
                category,
                operation,
                path,
                id(callable_) in nonreturning,
                tuple(sorted(OwnershipAnalyzer.owned_transfer_param_indices(callable_))),
                analyzed.borrow_only_parameters.get(id(callable_), ()),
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
        return {cls.file_name(group): SummaryFile.write(entries.values()) for group, entries in by_group.items()}
