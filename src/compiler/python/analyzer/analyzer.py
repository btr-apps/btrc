"""Semantic-analysis composition root."""

from __future__ import annotations

from collections.abc import Mapping
from functools import partial

from src.compiler.python.abi.generated import GeneratedTargetRow
from src.compiler.python.frontend.native.models import NativeHeaderSource
from src.compiler.python.runtime.catalog import RuntimeHelperCatalog
from src.compiler.python.syntax.ast.generated import Program, RichEnumDecl, StructDecl, TypedefDecl

from .aggregates import AggregateAnalyzer
from .calls import CallAnalyzer
from .declarations import (
    AspectWeaver,
    DeclarationRegistry,
    HierarchyValidator,
    SignatureTypePolicy,
    StateAndLambdaLowerer,
)
from .dsp import DspAnalyzer, DspLowerer
from .exports import ExportAnalyzer
from .expressions import ExpressionAnalyzer
from .flow import ControlFlowAnalyzer
from .generated_symbols import GeneratedSymbolRegistry
from .generics import GenericAnalyzer
from .gpu import GpuAnalyzer
from .macros import SourceMacroAnalyzer
from .ownership import CallableValueSemantics, OwnershipAnalyzer
from .program import AnalysisSession, AnalyzedProgram, DeclarationIndex
from .reachability import StdlibReachability
from .realtime import RealtimeAnalyzer, UiEffectAnalyzer, VerifiabilityAnalyzer, VerificationRunner
from .statements import StatementAnalyzer
from .storage import StorageModel
from .types import NumericLiteralSemantics, TypeIdentity, TypeSystem
from .unsafe import check_source
from .wasm_imports import WasmImportAnalyzer


class SemanticAnalyzer:
    """Compose and run one isolated semantic-analysis session."""

    def __init__(
        self,
        *,
        record_occurrences: bool = False,
        seed: AnalyzedProgram | None = None,
        numeric_literals: NumericLiteralSemantics | None = None,
        type_identity: TypeIdentity | None = None,
        runtime_catalog: RuntimeHelperCatalog | None = None,
        target: GeneratedTargetRow | None = None,
    ) -> None:
        """``target`` is the selected row whose data model types literals; the host's when unset."""
        session = AnalysisSession()
        identity = type_identity if type_identity is not None else TypeIdentity()
        literal_semantics = (
            numeric_literals if numeric_literals is not None else NumericLiteralSemantics.for_target(target)
        )
        runtime_helpers = runtime_catalog if runtime_catalog is not None else RuntimeHelperCatalog()
        session.source_visible_runtime_names = runtime_helpers.source_visible_names
        index = DeclarationIndex()
        declarations = DeclarationRegistry(session, index, identity, seed=seed)
        types = TypeSystem(session, index, numeric_literals=literal_semantics, type_identity=identity)
        aggregates = AggregateAnalyzer(session, index, types)
        storage = StorageModel(session, index, types, aggregates)
        callable_values = CallableValueSemantics(session, index, types)
        ownership = OwnershipAnalyzer(session, index, types, storage, callable_values)
        gpu = GpuAnalyzer(session, index, types)
        types.gpu_typed_calls = gpu.typed_calls
        macros = SourceMacroAnalyzer(session, index, types)
        generics = GenericAnalyzer(session, index, types)
        generated_symbols = GeneratedSymbolRegistry(session, index, types, storage, macros, runtime_helpers)
        calls = CallAnalyzer(
            session,
            index,
            types,
            aggregates,
            storage,
            ownership,
            gpu,
            macros,
            generics,
            generated_symbols,
        )
        flow = ControlFlowAnalyzer(session, types, index)
        expressions = ExpressionAnalyzer(
            session, declarations, index, types, aggregates, storage, ownership, calls, gpu, generics, flow
        )
        realtime = RealtimeAnalyzer(session, index, runtime_helpers, literal_semantics)
        ui_effects = UiEffectAnalyzer(session, index)
        verifiability = VerifiabilityAnalyzer(session, index)
        statements = StatementAnalyzer(
            session,
            declarations,
            index,
            types,
            aggregates,
            storage,
            ownership,
            expressions,
            flow,
            gpu,
            generics,
            generated_symbols,
        )
        signature_types = SignatureTypePolicy(session, index, identity)
        hierarchy = HierarchyValidator(session, index, signature_types)
        session.record_occurrences = record_occurrences
        if seed is not None:
            session.generic_instances = {name: list(instances) for name, instances in seed.generic_instances.items()}
            session.generic_class_callable_instances = {
                callable_identity: list(instances)
                for callable_identity, instances in seed.generic_class_callable_instances.items()
            }
            session.generic_class_callable_dependencies = {
                callable_identity: list(dependencies)
                for callable_identity, dependencies in seed.generic_class_callable_dependencies.items()
            }
            session.generic_class_lifecycle_dependencies = {
                owner: list(dependencies) for owner, dependencies in seed.generic_class_lifecycle_dependencies.items()
            }
            session.generic_method_callable_dependencies = {
                callable_identity: list(dependencies)
                for callable_identity, dependencies in seed.generic_method_callable_dependencies.items()
            }
        self.session = session
        # Web imports are valid only for this row's operating system; none means the host.
        self.target_operating_system = target.operating_system if target is not None else ""
        self.index = index
        self.declarations = declarations
        self.types = types
        self.aggregates = aggregates
        self.expressions = expressions
        self.calls = calls
        self.statements = statements
        self.flow = flow
        self.storage = storage
        self.callable_values = callable_values
        self.ownership = ownership
        self.generics = generics
        self.gpu = gpu
        self.macros = macros
        self.generated_symbols = generated_symbols
        self.realtime = realtime
        self.ui_effects = ui_effects
        self.verifiability = verifiability
        self.signature_types = signature_types
        self.hierarchy = hierarchy

    def analyze(
        self,
        program: Program,
        *,
        prune_stdlib: bool = False,
        report_ui_escapes: bool = False,
        warn_unmarked_blocking: bool = False,
        error_unmarked_blocking: bool = False,
        exported_package_files: frozenset[str] = frozenset(),
        dsp_only_roots: tuple[tuple[str, str], ...] = (),
        collect_blocking_effects: bool = False,
        external_blocking_effects: Mapping[str, str] | None = None,
        warn_nullable: bool = False,
        summarize: bool = False,
        summary_group_of=None,
        summary_borrow=None,
        elided_bodies: Mapping[int, str] | None = None,
        external_realtime_witnesses: Mapping[str, tuple[str, str, tuple[str, ...]]] | None = None,
        external_diverges: frozenset[str] | None = None,
        external_borrow_only: Mapping[str, frozenset[int]] | None = None,
        verification_runner: VerificationRunner | None = None,
        bootstrap_runtime_imports: tuple[str, ...] = (),
        runtime_primitives: bool = False,
        unsafe: bool = False,
        stdlib_root: str | None = None,
    ) -> AnalyzedProgram:
        """Register declarations, analyze bodies, and freeze the result.

        ``summarize`` also computes every callable's facts for its group's
        summary file (modular compilation, stage M1). With ``summary_group_of``
        too, each fact is recomputed per group from the group's bodies and the
        other groups' summaries and checked against whole-program analysis;
        the mismatches land in ``summary_check``.
        """
        state = self.session
        state.begin(program)
        state.bootstrap_runtime_imports = frozenset(bootstrap_runtime_imports)
        state.runtime_primitives = runtime_primitives
        state.warn_nullable = warn_nullable
        if elided_bodies:
            state.elided_bodies = dict(elided_bodies)
            state.unreached_stdlib_bodies = frozenset(state.elided_bodies)
        if external_realtime_witnesses:
            state.external_realtime_witnesses = external_realtime_witnesses
        if external_diverges:
            state.external_diverges = external_diverges
        if external_borrow_only:
            state.external_borrow_only = external_borrow_only
        self.ownership.begin()
        self.statements.begin()
        self.declarations.register(program, verification_runner)
        if not self._parallel_signatures(program, verification_runner, parameters=True):
            self.declarations.validate_void_and_unnamed_parameters(program)
        check_source(state, program, self.types, stdlib_root, unsafe=unsafe)
        AspectWeaver(self.session, self.index).weave_program(program)
        StateAndLambdaLowerer(self.session, self.index, self.declarations).lower_program(program)
        dsp_lowerer = DspLowerer(self.session, self.index, self.declarations)
        dsp_lowerer.lower_program(program)
        self.generated_symbols.configure_unmodeled_includes(program)
        self.types.normalize_declarations(program)
        self.statements.validate_declarations(program)
        self.declarations.resolve_interface_parents(program)
        contracts = self._parallel_signatures(program, verification_runner, parameters=False)
        if not contracts:
            self.hierarchy.validate(program)
        self.ownership.compute_cyclable_flags()
        self.aggregates.validate_declarations(
            program, signatures_checked=contracts, layouts=self._layout_plan(program, verification_runner)
        )
        self.flow.compute_nonreturning_callables(program, verification_runner)
        if prune_stdlib:
            self._update_stdlib_reachability(program, initial=True)
        for declaration in state.declarations(program):
            if isinstance(declaration, RichEnumDecl):
                self.statements.analyze_rich_enum_defaults(declaration)
        for declaration in state.declarations(program):
            self.statements.analyze_declaration(declaration)
        # Borrow-only proofs need the type facts of every selected callee body.
        if not prune_stdlib:
            self.ownership.settle_raw_borrow_obligations()
        self.generics.collect_native_callback_instances(program)
        if prune_stdlib:
            self._close_reached_bodies(program)
            self.ownership.settle_raw_borrow_obligations()
        else:
            self.generics.close_generic_instance_graph()
        self.ownership.validate_native_invocations(program)
        DspAnalyzer(self.session, self.index, dsp_lowerer).analyze(program, dsp_only_roots=dsp_only_roots)
        ExportAnalyzer(self.session, self.index, self.types).analyze(program)
        WasmImportAnalyzer(
            self.session,
            self.index,
            self.types,
            stdlib_root=stdlib_root,
            target_operating_system=self.target_operating_system,
        ).analyze(program)
        realtime_safe_callables = self.realtime.analyze(
            program,
            external_blocking_effects=external_blocking_effects,
            summarize=summarize,
            runner=verification_runner,
        )
        inferred_blocking_effects = self.ui_effects.analyze(
            program,
            report_escapes=report_ui_escapes,
            warn_unmarked_blocking=warn_unmarked_blocking,
            error_unmarked_blocking=error_unmarked_blocking,
            exported_package_files=exported_package_files,
            collect_blocking_effects=collect_blocking_effects or summarize,
            summarize=summarize,
            external_blocking_effects=external_blocking_effects,
            runner=verification_runner,
        )
        self.verifiability.analyze(program, verification_runner)
        self.ownership.validate_generic_type_facts(self.declarations, verification_runner)
        self.generated_symbols.validate_program_symbols(program)
        self.ownership.settle_raw_borrow_obligations()
        borrow_only = (
            self.ownership.summary_borrow_only(program, state.unreached_stdlib_bodies, summary_borrow)
            if summarize
            else {}
        )
        realtime_witnesses = self.realtime.summary_witnesses() if summarize else {}
        summary_check: list[str] = []
        if summarize and summary_group_of is not None:
            realtime_lines, realtime_gaps = self.realtime.summary_check(summary_group_of, realtime_witnesses)
            blocking_lines, blocking_gaps = self.ui_effects.summary_check(summary_group_of, inferred_blocking_effects)
            borrow_lines, borrow_walks = self.ownership.summary_check_borrows(
                program, state.unreached_stdlib_bodies, summary_group_of, borrow_only
            )
            summary_check = [
                *realtime_lines,
                *blocking_lines,
                *self.flow.summary_check(summary_group_of),
                *borrow_lines,
                f"gaps: calls missing exported effects: realtime {realtime_gaps}, "
                f"blocking {blocking_gaps}; borrow proofs into other groups' bodies {borrow_walks}",
            ]
        gpu_program = self.gpu.analyze_program(program)
        return AnalyzedProgram(
            program=program,
            gpu_program=gpu_program,
            unreached_stdlib_bodies=state.unreached_stdlib_bodies - frozenset(state.elided_bodies),
            unreached_stdlib_declarations=state.unreached_stdlib_declarations,
            callable_owner_demands=frozenset(state.callable_owner_demands),
            external_lexical_type_names=set(state.external_lexical_type_names),
            generic_instances=state.generic_instances,
            class_table=self.index.class_table,
            generic_class_callable_instances=state.generic_class_callable_instances,
            generic_class_callable_dependencies=state.generic_class_callable_dependencies,
            generic_class_lifecycle_dependencies=state.generic_class_lifecycle_dependencies,
            generic_method_callable_dependencies=state.generic_method_callable_dependencies,
            generic_method_instances=state.generic_method_instances,
            generic_method_call_args=state.generic_method_call_args,
            function_table=self.index.function_table,
            global_var_types={
                name: declaration.type
                for name, declaration in self.index.global_declarations.items()
                if declaration.type is not None
            },
            global_initializers={
                name: declaration.initializer
                for name, declaration in self.index.global_declarations.items()
                if getattr(declaration, "initializer", None) is not None
            },
            defined_global_names=frozenset(self.index.global_definitions),
            weak_globals=frozenset(
                name
                for name, declaration in self.index.global_declarations.items()
                if getattr(declaration, "is_weak", False)
            ),
            weak_target_bases=frozenset(base for _, base in state.weak_target_sites),
            weak_target_sites=tuple(state.weak_target_sites),
            native_type_spellings={
                declaration.alias: declaration.source_file.type_spelling
                for declaration in program.declarations
                if isinstance(declaration, TypedefDecl)
                and isinstance(declaration.source_file, NativeHeaderSource)
                and declaration.source_file.type_spelling
            },
            native_owned_globals=frozenset(
                name
                for name, declaration in self.index.global_declarations.items()
                if isinstance(getattr(declaration, "source_file", None), NativeHeaderSource)
                and declaration.type is not None
                and declaration.type.base in self.index.class_table
                and (
                    self.index.class_table[declaration.type.base].native_language == "objective-c"
                    or (
                        declaration.source_file.call_contract is not None
                        and declaration.source_file.call_contract.resource_result
                    )
                )
            ),
            hosted_call_ids=set(state.hosted_call_ids),
            realtime_context_ids=set(state.realtime_context_ids),
            gpu_value_call_ids=set(state.gpu_value_call_ids),
            realtime_safe_callables=realtime_safe_callables,
            realtime_bounded_loop_ids=set(state.realtime_bounded_loop_ids),
            positive_divisor_ids=set(state.positive_divisor_ids),
            inferred_blocking_effects=inferred_blocking_effects,
            realtime_witnesses=realtime_witnesses,
            nonreturning_callable_ids=self.flow.nonreturning_callable_ids(),
            borrow_only_parameters=borrow_only,
            summary_check=tuple(summary_check),
            typedef_table=self.index.typedef_table,
            struct_table=self.index.struct_table,
            node_types=state.node_types,
            enum_table=self.index.enum_table,
            interface_table=self.index.interface_table,
            rich_enum_table=self.index.rich_enum_table,
            rich_enum_unsafe_default_ids=set(state.rich_enum_unsafe_default_ids),
            array_iteration_capacity_ids=set(state.array_iteration_capacity_ids),
            constant_array_bound_ids=set(state.constant_array_bound_ids),
            jump_body_ids=set(state.jump_body_ids),
            array_bound_values=dict(state.array_bound_values),
            constant_global_reads=dict(state.constant_global_reads),
            initializer_slot_plans=dict(state.initializer_slot_plans),
            designator_index_values=dict(state.designator_index_values),
            source_macros=self.index.source_macros,
            errors=state.errors,
            warnings=state.warnings,
            diags=state.diagnostics,
            occurrences=state.occurrences,
        )

    def _parallel_signatures(self, program: Program, runner: VerificationRunner | None, *, parameters: bool) -> bool:
        """Run only diagnostic scans. The owner still normalizes types and binds names.

        Parameter checks visit nested callable types and lambdas. Class and
        by-value contracts need the later, resolved interface tables. Each
        wave closes before the next phase can borrow the same worker budget.
        """
        if runner is None or self.session.errors:
            return False
        declarations = program.declarations
        if parameters:
            declarations = self.declarations.type_views(declarations, runner.jobs)
        spans = self.declarations.verification_ranges(declarations, runner.jobs, nested=parameters)
        if not spans:
            return False

        def validate(first: int, last: int) -> None:
            view = Program(declarations=declarations[first:last])
            if parameters:
                self.declarations.validate_void_and_unnamed_parameters(view)
            else:
                self.hierarchy.validate(view)
                self.aggregates.validate_signatures(view)

        # Any worker diagnostic requests the original serial cascade, including
        # aggregate cycle checks, so ordering and file provenance are unchanged.
        checks = [partial(validate, *span) for span in spans]
        phase = "signature-parameters" if parameters else "signature-contracts"
        return runner.run(checks, self.session, phase=phase)

    def _layout_plan(self, program: Program, runner: VerificationRunner | None) -> dict[str, set[str]] | None:
        """Build by-value edges in independent ranges. Only the owner reports cycles."""
        if runner is None or runner.jobs < 2 or self.session.errors:
            return None
        records = [
            decl
            for decl in program.declarations
            if isinstance(decl, RichEnumDecl) or (isinstance(decl, StructDecl) and not decl.is_forward)
        ]
        spans = self.declarations.verification_ranges(records, runner.jobs, nested=False, layouts=True)
        if not spans:
            return None

        def inspect(first: int, last: int) -> str:
            rows = []
            for declaration in records[first:last]:
                with self.session.source(declaration.source_file):
                    targets = self.aggregates.layout_dependencies(declaration)
                rows.append("\t".join((declaration.name, str(len(targets)), *sorted(targets))))
            return "\n".join((*rows, "!"))

        replies: list[str] = []
        checks = [partial(inspect, *span) for span in spans]
        if not runner.run(checks, self.session, phase="aggregate-layouts", results=replies):
            return None
        if len(replies) != len(spans):
            return None
        graph: dict[str, set[str]] = {}
        for (first, last), reply in zip(spans, replies, strict=True):
            rows = reply.split("\n")
            if len(rows) != last - first + 1 or rows.pop() != "!":
                return None
            for index, row in enumerate(rows, first):
                fields = row.split("\t")
                if len(fields) < 2 or fields[1] != str(len(fields) - 2):
                    return None
                name, targets = fields[0], fields[2:]
                if not name or name != records[index].name or name in graph:
                    return None
                if any(t not in self.index.struct_definitions and t not in self.index.rich_enum_table for t in targets):
                    return None
                graph[name] = set(targets)
        return graph

    def _stdlib_reachability_plan(self, program: Program):
        state = self.session
        owners = set(state.generic_instances) | state.callable_owner_demands
        arguments = [
            argument for instances in state.generic_instances.values() for args in instances for argument in args
        ]
        for (owner, method), instances in state.generic_method_instances.items():
            owners.update((owner, method))
            arguments.extend(
                argument for class_args, method_args in instances for argument in (*class_args, *method_args)
            )
        return StdlibReachability(program.declarations, instantiated_owners=owners, instantiated_types=arguments).plan

    def _update_stdlib_reachability(self, program: Program, *, initial: bool = False) -> tuple[bool, frozenset[int]]:
        state = self.session
        plan = self._stdlib_reachability_plan(program)
        elided = frozenset(state.elided_bodies)
        proposed_bodies = plan.unreached_bodies(program.declarations) | elided
        proposed_decls = plan.unreached_declarations(program.declarations)
        if initial:
            state.unreached_stdlib_bodies = proposed_bodies
            state.unreached_stdlib_declarations = proposed_decls
            return True, frozenset()
        selected_bodies = (state.unreached_stdlib_bodies & proposed_bodies) | elided
        selected_decls = state.unreached_stdlib_declarations & proposed_decls
        newly_reached = state.unreached_stdlib_declarations - selected_decls
        changed = (
            selected_bodies != state.unreached_stdlib_bodies or selected_decls != state.unreached_stdlib_declarations
        )
        state.unreached_stdlib_bodies = selected_bodies
        state.unreached_stdlib_declarations = selected_decls
        return changed, newly_reached

    def _close_reached_bodies(self, program: Program) -> None:
        """Alternate body checking and specialization until neither discovers another body."""
        state = self.session
        while not state.errors:
            changed, newly_reached = self._update_stdlib_reachability(program)
            if changed:
                self.statements.analyze_pending_bodies(program, newly_reached)
                self.generics.collect_native_callback_instances(program)
                continue
            self.generics.close_generic_instance_graph()
            changed, newly_reached = self._update_stdlib_reachability(program)
            if not changed:
                return
            self.statements.analyze_pending_bodies(program, newly_reached)
            self.generics.collect_native_callback_instances(program)


__all__ = ["SemanticAnalyzer"]
