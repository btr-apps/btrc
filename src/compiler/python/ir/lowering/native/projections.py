"""Call adapters for the safe C projections (package-manifest.md, "Safe C projections").

The adapter converts text arguments, declares output storage, calls the C
function (in a retry loop when a text output grows), tests the declared
status and assembles the BTRC result. A failing ``failure = "throw"`` status
raises ``PlatformError: <function> (<code>): <message>``, which
``PlatformError.parse`` reads back. The self-hosted compiler's
``IrSafeProjectionLowerer`` (src/compiler/btrc/ir/lowering/native/Projections.btrc)
builds the same IR in the same order, so both emit byte-identical C.
"""

from __future__ import annotations

import json
from typing import TYPE_CHECKING

from src.compiler.python.ir.nodes import (
    CType,
    IRAddressOf,
    IRAssign,
    IRBinOp,
    IRBlock,
    IRBreak,
    IRCall,
    IRCast,
    IRExprStmt,
    IRFieldAccess,
    IRIf,
    IRIndex,
    IRInitializerList,
    IRLiteral,
    IRReturn,
    IRSizeof,
    IRTernary,
    IRUnaryOp,
    IRVar,
    IRVarDecl,
    IRWhile,
)
from src.compiler.python.syntax.ast.generated import TypeExpr

if TYPE_CHECKING:
    from ..exceptions import ExceptionLowerer
    from ..session import LoweringSession
    from ..types import CTypeLowerer
    from .boundary import NativeBoundaryLowerer

# Units of the call-scoped scratch a text argument or output starts with.
WIDE_SCRATCH_UNITS = "512"
TEXT_SCRATCH_UNITS = "256"
# Retries a growing text output allows before it gives up.
TEXT_GROW_ATTEMPTS = "8"
UTF8_CODE_PAGE = "65001"


def _var(name):
    return IRVar(name)


def _lit(text):
    return IRLiteral(text)


def _bin(left, op, right):
    return IRBinOp(left, op, right)


def _call(callee, *args, never_returns=False):
    return IRCall(callee, list(args), never_returns=never_returns)


def _cast(spelling, value):
    return IRCast(CType(spelling), value)


def _if(condition, *statements):
    return IRIf(condition, IRBlock(list(statements)))


def _stmt(expression):
    return IRExprStmt(expression)


class SafeProjectionLowerer:
    """Lower one projected C call; the generic C adapter owns leases, spans and records."""

    def __init__(
        self,
        session: LoweringSession,
        types: CTypeLowerer,
        exceptions: ExceptionLowerer,
        boundary: NativeBoundaryLowerer,
    ) -> None:
        self._session = session
        self._types = types
        self._exceptions = exceptions
        self._boundary = boundary

    @staticmethod
    def names(parameters, projection):
        """Adapter locals, kept clear of the parameter names in one fixed order."""
        taken = {parameter.name for parameter in parameters}
        stems = []
        for text in projection.text_parameters:
            if text.wide:
                stems.extend(
                    f"wide_{text.parameter_index}{suffix}" for suffix in ("", "_storage", "_units", "_bytes")
                )
        stems.extend(f"output_{output.parameter_index}" for output in projection.outputs)
        if projection.text_output is not None:
            stems.extend(
                f"text{suffix}"
                for suffix in (
                    "",
                    "_storage",
                    "_capacity",
                    "_reported",
                    "_size",
                    "_attempt",
                    "_need",
                    "_grown",
                    "_length",
                    "_bytes",
                    "_result",
                )
            )
        stems.extend(
            (
                "native_value",
                "native_code",
                "native_ok",
                "native_message",
                "native_wide_message",
                "native_system_message",
                "native_message_units",
                "native_message_bytes",
                "native_values",
            )
        )
        names = {}
        for stem in stems:
            name = "__btrc_" + stem
            while name in taken:
                name += "_"
            taken.add(name)
            names[stem] = name
        return names

    def inputs(self, declaration, contract, native_arguments, names, statements):
        """Convert text arguments and point hidden positions at adapter storage.

        Returns the statements that release call-scoped scratch after the call.
        """
        projection = contract.safe_projection
        realtime = contract.realtime_safe
        function = contract.native_callee or declaration.name
        parameter_names = self._parameter_names(declaration, contract)
        scratch = []
        # Every embedded-NUL check runs before any scratch is allocated, so a
        # throw leaves nothing to free.
        if not realtime:
            for text in projection.text_parameters:
                value = native_arguments[text.parameter_index]
                self._session.require_helper("__btrc_string_length")
                statements.append(
                    _if(
                        _bin(
                            _bin(value, "!=", _lit("NULL")),
                            "&&",
                            _bin(
                                _call("strlen", value),
                                "!=",
                                _cast("size_t", _call("__btrc_string_length", value)),
                            ),
                        ),
                        _stmt(
                            self._boundary.throw_call(
                                _lit(
                                    json.dumps(
                                        f"Native call {function}: text argument "
                                        f"{parameter_names[text.parameter_index]} holds U+0000"
                                    )
                                )
                            )
                        ),
                    )
                )
        if realtime and any(text.wide for text in projection.text_parameters):
            for external in ("strlen", "MultiByteToWideChar", "__builtin_trap"):
                self._session.module.realtime_safe_externals.add(external)
        for text in projection.text_parameters:
            if not text.wide:
                continue
            index = text.parameter_index
            value = native_arguments[index]
            wide = _var(names[f"wide_{index}"])
            storage = names[f"wide_{index}_storage"]
            units = _var(names[f"wide_{index}_units"])
            length = _var(names[f"wide_{index}_bytes"])
            if realtime:
                overflow = _stmt(_call("__builtin_trap", never_returns=True))
            else:
                overflow = IRBlock(
                    [
                        IRAssign(
                            wide,
                            _cast(
                                "wchar_t*",
                                _call(
                                    "malloc",
                                    _bin(
                                        _bin(_cast("size_t", units), "+", _lit("1")),
                                        "*",
                                        IRSizeof(CType("wchar_t")),
                                    ),
                                ),
                            ),
                        ),
                        _if(
                            _bin(wide, "==", _lit("NULL")),
                            _stmt(
                                self._boundary.throw_call(
                                    _lit(
                                        json.dumps(
                                            f"Native call {function}: out of memory converting "
                                            f"{parameter_names[index]}"
                                        )
                                    )
                                )
                            ),
                        ),
                    ]
                )
            statements.extend(
                [
                    IRVarDecl(CType("wchar_t"), storage, array_size=_lit(WIDE_SCRATCH_UNITS)),
                    IRVarDecl(CType("wchar_t*"), wide.name, init=_var(storage)),
                    IRVarDecl(CType("int"), units.name, init=_lit("0")),
                    _if(
                        _bin(value, "!=", _lit("NULL")),
                        IRVarDecl(CType("int"), length.name, init=_cast("int", _call("strlen", value))),
                        _if(
                            _bin(length, "!=", _lit("0")),
                            IRAssign(
                                units,
                                _call(
                                    "MultiByteToWideChar",
                                    _lit(UTF8_CODE_PAGE),
                                    _lit("0"),
                                    value,
                                    length,
                                    _lit("NULL"),
                                    _lit("0"),
                                ),
                            ),
                        ),
                        IRIf(
                            _bin(units, ">=", _lit(WIDE_SCRATCH_UNITS)),
                            overflow if isinstance(overflow, IRBlock) else IRBlock([overflow]),
                        ),
                        _if(
                            _bin(units, "!=", _lit("0")),
                            _stmt(
                                _call("MultiByteToWideChar", _lit(UTF8_CODE_PAGE), _lit("0"), value, length, wide, units)
                            ),
                        ),
                        IRAssign(IRIndex(wide, units), _lit("0")),
                    ),
                ]
            )
            native_arguments[index] = IRTernary(
                _bin(value, "!=", _lit("NULL")), _cast("const void*", wide), _lit("NULL")
            )
            if not realtime:
                scratch.append(_if(_bin(wide, "!=", _var(storage)), _stmt(_call("free", wide))))
        for output in projection.outputs:
            name = names[f"output_{output.parameter_index}"]
            if output.resource:
                spelling, init = self._boundary.native_spellings[output.resource], _lit("NULL")
            else:
                spelling = self._types.render(output.value_type)
                init = IRInitializerList([]) if output.is_record else _lit("0")
            statements.append(IRVarDecl(CType(spelling), name, init=init))
            native_arguments[output.parameter_index] = IRAddressOf(_var(name))
        text = projection.text_output
        if text is not None:
            unit = "wchar_t" if text.wide else "char"
            buffer = _var(names["text"])
            capacity = _var(names["text_capacity"])
            statements.extend(
                [
                    IRVarDecl(CType("size_t"), capacity.name, init=_lit(TEXT_SCRATCH_UNITS)),
                    IRVarDecl(CType(unit), names["text_storage"], array_size=_lit(TEXT_SCRATCH_UNITS)),
                    IRVarDecl(CType(unit + "*"), buffer.name, init=_var(names["text_storage"])),
                ]
            )
            native_arguments[text.buffer_index] = _cast("void*", buffer) if text.wide else buffer
            if text.capacity_in_out:
                statements.append(
                    IRVarDecl(CType(self._types.render(text.capacity_type)), names["text_size"], init=_lit("0"))
                )
                native_arguments[text.capacity_index] = IRAddressOf(_var(names["text_size"]))
            else:
                native_arguments[text.capacity_index] = _cast(self._types.render(text.capacity_type), capacity)
            if text.length == "parameter" and text.length_index != text.capacity_index:
                statements.append(
                    IRVarDecl(CType(self._types.render(text.length_type)), names["text_reported"], init=_lit("0"))
                )
                native_arguments[text.length_index] = IRAddressOf(_var(names["text_reported"]))
        return scratch

    def call(self, declaration, contract, callee, arguments, names, scratch, statements, releases, cleanup):
        """Call, test the status and return the projected result."""
        projection = contract.safe_projection
        status = projection.status
        text = projection.text_output
        function = contract.native_callee or declaration.name
        parameter_names = self._parameter_names(declaration, contract)
        value = _var(names["native_value"])
        code = _var(names["native_code"])
        ok = _var(names["native_ok"])
        native_return = self._native_return(contract)
        text_result = None
        if text is not None:
            self._session.require_helper("__btrc_string_alloc")
            text_type = TypeExpr(base="string")
            slot = IRVarDecl(CType(self._types.render(text_type)), names["text_result"], init=_lit("NULL"))
            statements.extend([slot, self._boundary.protect_slot(slot, text_type)])
            text_result = _var(names["text_result"])
        captures_code = status is not None and status.error in ("errno", "last-error")
        if captures_code:
            statements.append(IRVarDecl(CType("long long"), code.name, init=_lit("0")))
        invocation = IRCall(callee, arguments)

        def call_statements(declare):
            body = []
            if text is not None and text.capacity_in_out:
                body.append(
                    IRAssign(
                        _var(names["text_size"]), _cast(self._types.render(text.capacity_type), _var(names["text_capacity"]))
                    )
                )
            if native_return is None:
                body.append(_stmt(invocation))
            elif declare:
                body.append(IRVarDecl(CType(native_return), value.name, init=invocation))
            else:
                body.append(IRAssign(value, invocation))
            if captures_code:
                body.append(
                    IRAssign(
                        code,
                        _cast("long long", _var("errno") if status.error == "errno" else _call("GetLastError")),
                    )
                )
            return body

        text_free = []
        if text is not None:
            text_free = [_if(_bin(_var(names["text"]), "!=", _var(names["text_storage"])), _stmt(_call("free", _var(names["text"]))))]

        def fail(message):
            return [*scratch, *text_free, _stmt(self._boundary.throw_call(_lit(json.dumps(message))))]

        if text is not None and text.grow:
            if native_return is not None:
                statements.append(IRVarDecl(CType(native_return), value.name, init=self._zero(contract)))
            need = _var(names["text_need"])
            capacity = _var(names["text_capacity"])
            attempt = _var(names["text_attempt"])
            grown = _var(names["text_grown"])
            unit = "wchar_t" if text.wide else "char"
            statements.append(IRVarDecl(CType("int"), attempt.name, init=_lit("0")))
            # A reported length that fills the buffer is truncated text; one
            # that equals it after a failed call is the failure's own report.
            retry = _bin(need, ">", _cast("long long", capacity))
            if status is not None:
                retry = _bin(
                    retry, "||", _bin(_bin(need, "==", _cast("long long", capacity)), "&&", self._success(status, value))
                )
            else:
                retry = _bin(retry, "||", _bin(need, "==", _cast("long long", capacity)))
            loop = [
                *call_statements(False),
                IRVarDecl(CType("long long"), need.name, init=_cast("long long", self._reported(text, value, names))),
                _if(IRUnaryOp("!", retry), IRBreak()),
                IRAssign(attempt, _bin(attempt, "+", _lit("1"))),
                _if(
                    _bin(
                        _bin(attempt, "==", _lit(TEXT_GROW_ATTEMPTS)), "||", _bin(need, ">=", _lit("2147483647"))
                    ),
                    *fail(f"Native call {function}: text output kept growing"),
                ),
                IRVarDecl(CType("size_t"), grown.name, init=_bin(capacity, "*", _lit("2"))),
                _if(
                    _bin(_cast("long long", grown), "<=", need),
                    IRAssign(grown, _bin(_cast("size_t", need), "+", _lit("1"))),
                ),
                *text_free,
                IRAssign(_var(names["text"]), _cast(unit + "*", _call("malloc", _bin(grown, "*", IRSizeof(CType(unit)))))),
                _if(
                    _bin(_var(names["text"]), "==", _lit("NULL")),
                    *fail(f"Native call {function}: out of memory growing {parameter_names[text.buffer_index]}"),
                ),
                IRAssign(capacity, grown),
            ]
            statements.append(IRWhile(_lit("1"), IRBlock(loop)))
        else:
            statements.extend(call_statements(True))
        statements.extend(scratch)
        if status is not None:
            statements.append(IRVarDecl(CType("bool"), ok.name, init=self._success(status, value)))
            if status.failure == "throw":
                statements.append(_if(IRUnaryOp("!", ok), *text_free, *self._raise(function, status, value, code, names)))
        if text is not None:
            convert = self._text_result(text, value, names, text_result)
            if status is not None and status.failure == "optional":
                statements.append(_if(ok, *convert))
            else:
                statements.extend(convert)
            statements.extend(text_free)
        self._result(declaration, contract, value, ok, names, text_result, statements, releases, cleanup)

    def _result(self, declaration, contract, value, ok, names, text_result, statements, releases, cleanup):
        projection = contract.safe_projection
        status = projection.status
        optional = status is not None and status.failure == "optional"
        return_type = CType(self._types.render(declaration.return_type))
        values = []
        if projection.keeps_return:
            values.append((value, contract.resource_result, ""))
        outputs = {output.parameter_index: output for output in projection.outputs}
        for index in projection.result_positions:
            if index in outputs:
                output = outputs[index]
                values.append((_var(names[f"output_{index}"]), output.resource, self._parameter_names(declaration, contract)[index]))
            else:
                values.append((text_result, "", ""))
        if not values:
            statements.extend([*releases, *cleanup])
            if optional:
                statements.append(IRReturn(ok))
            return
        if len(values) == 1:
            single, resource, output_name = values[0]
            if resource:
                raw = IRTernary(ok, single, _lit("NULL")) if optional else single
                if output_name and not optional:
                    statements.append(
                        self._boundary.native_null_guard(
                            single, f"Native call {contract.native_callee or declaration.name}: null output {output_name}"
                        )
                    )
                if self._boundary.unique_resource(resource):
                    self._unique(declaration, resource, raw, statements, releases, cleanup)
                    return
                statements.extend([*releases, *cleanup])
                statements.append(
                    IRReturn(
                        IRCast(
                            return_type, self._exceptions.native_value(raw, self._boundary.native_spellings[resource])
                        )
                    )
                )
                return
            result = IRTernary(ok, single, _lit("NULL")) if optional and single is not text_result else single
            statements.extend([*releases, *cleanup, IRReturn(result)])
            return
        tuple_value = _var(names["native_values"])
        statements.append(IRVarDecl(return_type, tuple_value.name, init=IRInitializerList([])))
        for position, (item, _, _) in enumerate(values):
            statements.append(IRAssign(IRFieldAccess(tuple_value, f"_{position}"), item))
        statements.extend([*releases, *cleanup, IRReturn(tuple_value)])

    def _unique(self, declaration, resource, raw, statements, releases, cleanup):
        """Adopt a unique resource into its ARC owner, as an owned factory result does."""
        prefix = f"__btrc_unique_{resource}"
        name = "__btrc_unique_result"
        while any(parameter.name == name for parameter in declaration.params):
            name += "_"
        result_type = CType(self._types.render(declaration.return_type))
        slot = IRVarDecl(result_type, name, init=IRCall(prefix + "_new", []))
        result = _var(name)
        owned = IRFieldAccess(result, "value", arrow=True)
        statements.extend(
            [
                slot,
                self._boundary.protect_slot(slot, declaration.return_type),
                IRAssign(owned, self._exceptions.native_value(raw, self._boundary.native_spellings[resource])),
                _if(
                    _bin(owned, "==", _lit("NULL")),
                    _stmt(IRCall(f"__btrc_native_{resource}_release", [result])),
                    IRAssign(result, _lit("NULL")),
                ),
                *releases,
                *cleanup,
                IRReturn(result),
            ]
        )

    def _text_result(self, text, value, names, text_result):
        buffer = _var(names["text"])
        capacity = _var(names["text_capacity"])
        length = _var(names["text_length"])
        convert = [IRVarDecl(CType("size_t"), length.name, init=_lit("0"))]
        if text.length == "nul":
            limit = capacity
        else:
            reported = self._reported(text, value, names)
            limit = IRTernary(
                _bin(_cast("long long", reported), "<", _lit("0")),
                _lit("0"),
                IRTernary(
                    _bin(_cast("long long", reported), ">", _cast("long long", capacity)),
                    capacity,
                    _cast("size_t", reported),
                ),
            )
        convert.append(
            IRWhile(
                _bin(_bin(length, "<", limit), "&&", _bin(IRIndex(buffer, length), "!=", _lit("0"))),
                IRBlock([IRAssign(length, _bin(length, "+", _lit("1")))]),
            )
        )
        if text.wide:
            count = _var(names["text_bytes"])
            convert.extend(
                [
                    IRVarDecl(
                        CType("int"),
                        count.name,
                        init=IRTernary(
                            _bin(length, "==", _lit("0")),
                            _lit("0"),
                            _call(
                                "WideCharToMultiByte",
                                _lit(UTF8_CODE_PAGE),
                                _lit("0"),
                                buffer,
                                _cast("int", length),
                                _lit("NULL"),
                                _lit("0"),
                                _lit("NULL"),
                                _lit("NULL"),
                            ),
                        ),
                    ),
                    IRAssign(text_result, _call("__btrc_string_alloc", count)),
                    _if(
                        _bin(count, "!=", _lit("0")),
                        _stmt(
                            _call(
                                "WideCharToMultiByte",
                                _lit(UTF8_CODE_PAGE),
                                _lit("0"),
                                buffer,
                                _cast("int", length),
                                text_result,
                                count,
                                _lit("NULL"),
                                _lit("NULL"),
                            )
                        ),
                    ),
                ]
            )
        else:
            convert.extend(
                [
                    IRAssign(text_result, _call("__btrc_string_alloc", _cast("int", length))),
                    _stmt(_call("memcpy", text_result, buffer, length)),
                ]
            )
        return convert

    def _reported(self, text, value, names):
        if text.length == "return":
            return value
        if text.capacity_in_out:
            return _var(names["text_size"])
        return _var(names["text_reported"])

    @staticmethod
    def _success(status, value):
        if status.success == "zero":
            return _bin(value, "==", _lit("0"))
        if status.success in ("nonzero", "true"):
            return _bin(value, "!=", _lit("0"))
        if status.success in ("nonnegative", "hresult-ok"):
            return _bin(value, ">=", _lit("0"))
        if status.success == "nonnull":
            return _bin(value, "!=", _lit("NULL"))
        return _bin(
            _bin(value, "!=", _lit("NULL")), "&&", _bin(_cast("intptr_t", value), "!=", _cast("intptr_t", _lit("-1")))
        )

    def _raise(self, function, status, value, code, names):
        """Format ``PlatformError: <function> (<code>): <message>`` and raise it."""
        message = _var(names["native_message"])
        prefix = f"PlatformError: {function} (%lld): "
        statements = [IRVarDecl(CType("char"), message.name, array_size=_lit("512"))]
        if status.error == "none":
            statements.append(
                _stmt(_call("snprintf", message, IRSizeof(message), _lit(json.dumps(prefix + "failed")), _lit("0LL")))
            )
        else:
            number = code if status.error in ("errno", "last-error") else _cast("long long", value)
            if status.messages == "strerror":
                text = _call("strerror", _cast("int", number))
            else:
                wide = _var(names["native_wide_message"])
                system = _var(names["native_system_message"])
                units = _var(names["native_message_units"])
                count = _var(names["native_message_bytes"])
                statements.extend(
                    [
                        IRVarDecl(CType("wchar_t"), wide.name, array_size=_lit("256")),
                        IRVarDecl(CType("char"), system.name, array_size=_lit("384")),
                        IRVarDecl(
                            CType("unsigned long"),
                            units.name,
                            init=_call(
                                "FormatMessageW",
                                _lit("0x00001200"),
                                _lit("NULL"),
                                _cast("unsigned long", number),
                                _lit("0"),
                                wide,
                                _lit("256"),
                                _lit("NULL"),
                            ),
                        ),
                        IRVarDecl(CType("int"), count.name, init=_lit("0")),
                        _if(
                            _bin(units, "!=", _lit("0")),
                            IRAssign(
                                count,
                                _call(
                                    "WideCharToMultiByte",
                                    _lit(UTF8_CODE_PAGE),
                                    _lit("0"),
                                    wide,
                                    _cast("int", units),
                                    system,
                                    _lit("383"),
                                    _lit("NULL"),
                                    _lit("NULL"),
                                ),
                            ),
                        ),
                        IRWhile(
                            _bin(
                                _bin(count, ">", _lit("0")),
                                "&&",
                                _bin(
                                    _cast("unsigned char", IRIndex(system, _bin(count, "-", _lit("1")))),
                                    "<=",
                                    _lit("32"),
                                ),
                            ),
                            IRBlock([IRAssign(count, _bin(count, "-", _lit("1")))]),
                        ),
                        IRAssign(IRIndex(system, count), _lit("0")),
                    ]
                )
                text = IRTernary(_bin(count, ">", _lit("0")), system, _lit(json.dumps("unknown error")))
            statements.append(
                _stmt(_call("snprintf", message, IRSizeof(message), _lit(json.dumps(prefix + "%s")), number, text))
            )
        statements.append(_stmt(self._boundary.throw_call(message)))
        return statements

    def _native_return(self, contract):
        """The C spelling of the call's return, or None for void."""
        projection = contract.safe_projection
        if contract.resource_result:
            return self._boundary.native_spellings[contract.resource_result]
        if projection.return_type is None:
            return None
        return self._types.render(projection.return_type)

    def _zero(self, contract):
        return IRInitializerList([]) if contract.safe_projection.return_is_record else _lit("0")

    @staticmethod
    def _parameter_names(declaration, contract):
        """Native position to parameter name, for messages."""
        return contract.safe_projection.parameter_names
