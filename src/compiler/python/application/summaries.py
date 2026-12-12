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
from ..frontend.sources import CompilationGroups, ResolvedSource
from ..syntax.ast.generated import ClassDecl, FunctionDecl, ImportDecl, MethodDecl, PropertyDecl, TypedefDecl
from ..syntax.ast.interface_file import InterfaceFile, InterfaceIndex
from ..syntax.ast.summary_file import CallableSummary, SummaryFile
from .modules import ModuleUnitCompiler, ModuleUnitStore, ProgramInterface
from .parsed_imports import ParsedImports


class GroupSummaries:
    """Collect and write the summary file of every group."""

    PROGRAM_FILE = "program.bts"
    ROW_BYTES = 3 * 64
    SUMMARY_INPUT = "group-summary-input-v1"
    BORROW_INPUT = "group-borrow-input-v1"

    def __init__(self) -> None:
        self.digests: dict[str, str] = {}
        self.pending: dict[str, str] = {}
        self.reused: set[str] = set()
        self.borrow_keys: dict[str, str] = {}
        self.borrow_hints: dict[int, frozenset[int]] = {}
        self.replayed = 0

    def prepare_borrows(
        self,
        program,
        source: ResolvedSource,
        interfaces: ProgramInterface,
        interface_digest: str,
        store: ModuleUnitStore,
        input_path: str | None,
    ) -> None:
        """Only closed sets of source functions and typedefs can reuse a raw parameter proof."""
        if source.native_declarations or interfaces.remaining < 0:
            return
        groups = source.graph.compilation_groups(source.root_source_path)
        candidates: dict[str, dict[str, FunctionDecl]] = {}
        parameter_groups: set[str] = set()
        for declaration in program.declarations:
            if isinstance(declaration, (ImportDecl, TypedefDecl)):
                continue
            if (
                not isinstance(declaration, FunctionDecl)
                or declaration.body is None
                or declaration.gpu is not None
                or declaration.dsp_mode
                or declaration.decorators
            ):
                return
            group = groups.group_of(declaration.source_file)
            if group not in interfaces.summary_inputs:
                return
            if not declaration.params:
                continue
            parameter_groups.add(group)
            if any(param.type.pointer_depth > 0 for param in declaration.params):
                candidates.setdefault(group, {})[declaration.name] = declaration

        remaining = interfaces.remaining
        for group, functions in candidates.items():
            _, dependencies = interfaces.summary_inputs[group]
            if not dependencies <= interfaces.summary_inputs.keys():
                continue
            # A borrow edge needs a callee parameter. Filter only after
            # taking the full closure. Keep every parameter type since an
            # alias can hide a pointer. All headers still bind the key.
            dependencies = dependencies & parameter_groups
            digest = hashlib.sha256(interface_digest.encode("ascii"))
            for name in sorted(dependencies):
                ModuleUnitCompiler._append_key_field(digest, interfaces.summary_inputs[name][0])
            key = ProgramInterface.cache_key(self.BORROW_INPUT, group, digest.hexdigest())
            self.borrow_keys[group] = key
            if any("group:" + name not in interfaces.interface_hashes for name in dependencies):
                continue
            try:
                prior = ProgramInterface.cached_input(store, key, self.BORROW_INPUT, input_path)
                if prior is None:
                    continue
                data = ProgramInterface.load_binary(
                    store, "summary-file-v5", "group:" + group, prior, remaining, input_path
                )
                remaining -= len(data)
                rows = SummaryFile.read(data)
            except ValueError, OSError:
                continue
            for row in rows:
                function = functions.get(row.label)
                if function is None or not row.borrow_only:
                    continue
                if all(i < len(function.params) and function.params[i].type.pointer_depth > 0 for i in row.borrow_only):
                    self.borrow_hints[id(function)] = frozenset(row.borrow_only)

    def replay_borrow(self, declaration: FunctionDecl, index: int) -> bool:
        if index not in self.borrow_hints.get(id(declaration), ()):
            return False
        self.replayed += 1
        return True

    @staticmethod
    def file_name(group: str) -> str:
        return (
            GroupSummaries.PROGRAM_FILE
            if group == CompilationGroups.PROGRAM
            else f"{ModuleUnitCompiler.unit_name(group)}.bts"
        )

    def _input_key(self, group: str, interfaces: ProgramInterface, entries: dict[str, CallableSummary]) -> str:
        """Combine the group's exact interface inputs with the facts its imports export."""
        if group not in interfaces.summary_inputs:
            return ""
        source, dependencies = interfaces.summary_inputs[group]
        digest = hashlib.sha256()
        ModuleUnitCompiler._append_key_field(digest, str(len(dependencies)))
        for name in (CompilationGroups.PROGRAM, *sorted(dependencies - {group})):
            if name not in self.digests:
                return ""  # Missing predecessor. Never use an incomplete closure.
            ModuleUnitCompiler._append_key_field(digest, name)
            ModuleUnitCompiler._append_key_field(digest, self.digests[name])
        # Pruning can change the set of reached bodies without changing the source.
        ModuleUnitCompiler._append_key_field(digest, str(len(entries)))
        for label in sorted(entries):
            ModuleUnitCompiler._append_key_field(digest, label)
        return ProgramInterface.cache_key(self.SUMMARY_INPUT, group, source + digest.hexdigest())

    def _reuse(
        self,
        store: ModuleUnitStore,
        group: str,
        key: str,
        entries: dict[str, CallableSummary],
        remaining: int,
        input_path: str | None,
    ) -> bytes | None:
        """Require equality with every fresh fact while analysis still runs program-wide."""
        try:
            digest = ProgramInterface.cached_input(store, key, self.SUMMARY_INPUT, input_path)
            if digest is None:
                return None
            data = ProgramInterface.load_binary(
                store, "summary-file-v5", "group:" + group, digest, remaining, input_path
            )
            rows = SummaryFile.read(data)
            if len(rows) != len(entries) or any(entries.get(row.label) != row for row in rows):
                return None
        except ValueError, OSError:
            return None
        self.reused.add(group)
        self.digests[group] = digest
        return data

    def files(
        self,
        analyzed,
        groups: CompilationGroups,
        interfaces: ProgramInterface,
        store: ModuleUnitStore | None,
        input_path: str | None,
    ) -> dict[str, bytes]:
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
        files = {}
        remaining = interfaces.remaining if store is not None else -1
        for group, entries in by_group.items():
            data = None
            if store is not None and remaining >= 0:
                key = self._input_key(group, interfaces, entries)
                if key:
                    data = self._reuse(store, group, key, entries, remaining, input_path)
                    if data is None:
                        self.pending[group] = key
            if data is None:
                data = SummaryFile.write(entries.values())
                if remaining >= len(data):
                    self.digests[group] = hashlib.sha256(data).hexdigest()
            remaining -= len(data)
            files[self.file_name(group)] = data
        return files

    def publish(
        self,
        store: ModuleUnitStore,
        identity: str,
        groups: CompilationGroups,
        files: dict[str, bytes],
        interfaces: ProgramInterface,
        input_path: str | None,
        parsed_imports: ParsedImports | None = None,
    ) -> None:
        """Each group binds the name, summary and interface hashes of the files just written."""
        remaining = interfaces.remaining - sum(map(len, files.values()))
        if len(files) > ProgramInterface.MAX_SNAPSHOT_GROUPS or remaining < 0:
            return
        interfaces.store_indexes(store, input_path)
        rows = []
        for group in (CompilationGroups.PROGRAM, *sorted(groups.names())):
            name = self.file_name(group)
            owner = "group:" + group if group else "<stdlib>"
            summary = self.digests[group]
            if group not in self.reused:
                ProgramInterface.store_binary(store, "summary-file-v5", owner, files[name], input_path)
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
        receipt = "".join(rows)
        store.store_module_unit(identity, "summary-generation-v1", receipt, input_path)
        if store.load_module_unit(identity, input_path) != ("summary-generation-v1", receipt):
            return
        interfaces.publish_inputs(store, input_path)
        if parsed_imports is not None:
            parsed_imports.publish(remaining)
        for group, key in self.pending.items():
            binding = ProgramInterface.input_receipt(key, self.digests[group])
            store.store_module_unit(key, self.SUMMARY_INPUT, binding, input_path)
        for group, key in self.borrow_keys.items():
            binding = ProgramInterface.input_receipt(key, self.digests[group])
            if store.load_module_unit(key, input_path) != (self.BORROW_INPUT, binding):
                store.store_module_unit(key, self.BORROW_INPUT, binding, input_path)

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
