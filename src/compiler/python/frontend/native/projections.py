"""Safe C projections: text, output, text-output and status mappings of one C function.

A binding names exact ``function.parameter`` positions (package-manifest.md,
"Safe C projections"). This owner checks each against the selected header
signature and returns the projection the call adapter lowers, together with
the BTRC result type. The self-hosted compiler's ``FeNativeSafeProjections``
(src/compiler/btrc/frontend/native/Projections.btrc) makes the same checks in
the same order with the same messages.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from ...abi.native_generated import NativeBuiltin, NativeEnumType, NativePointer, NativeRecordType
from ...syntax.ast import generated as ast
from .models import (
    NativeImportError,
    NativeOutputParameter,
    NativeSafeProjection,
    NativeStatusProjection,
    NativeTextOutput,
    NativeTextParameter,
)

if TYPE_CHECKING:
    from .state import NativeBindingState
    from .types import NativeTypeImporter

# Success tests whose C return is only a status, so the result omits it.
_CONSUMING_SUCCESS = frozenset({"zero", "nonzero", "true", "hresult-ok"})


class SafeProjectionImporter:
    """Consume one function's safe C projections from the binding state."""

    def __init__(self, state: NativeBindingState, types: NativeTypeImporter) -> None:
        self._state = state
        self._types = types

    def project(self, declaration, parameter_names, signature, resource_result):
        """The function's projection and BTRC result type, or (None, None) when it declares none."""
        name = declaration.name
        prefix = name + "."
        text_keys = sorted(key for key in self._state.text_parameters if key.startswith(prefix))
        wide_keys = sorted(key for key in self._state.wide_text_parameters if key.startswith(prefix))
        output_keys = sorted(key for key in self._state.output_parameters if key.startswith(prefix))
        text_binding = self._state.text_outputs.pop(name, None)
        status_binding = self._state.statuses.pop(name, None)
        if not (text_keys or wide_keys or output_keys or text_binding or status_binding):
            return None, None
        positions = {parameter: index for index, parameter in enumerate(parameter_names)}

        def position(key, what):
            parameter = key.split(".", 1)[1]
            if parameter not in positions:
                raise NativeImportError(f"{what} names unknown parameter '{parameter}' on '{name}'")
            return positions[parameter]

        texts = []
        for key, wide in [*((key, False) for key in text_keys), *((key, True) for key in wide_keys)]:
            what = "wide-text-parameters" if wide else "text-parameters"
            (self._state.wide_text_parameters if wide else self._state.text_parameters).discard(key)
            index = position(key, what)
            if key in self._state.borrows:
                raise NativeImportError(f"{what} {key} cannot also declare read-only-borrows")
            native = signature.parameters[index]
            pointer = self._types.unqualified_native(native)
            if not isinstance(pointer, NativePointer):
                raise NativeImportError(f"{what} {key} requires a NUL-terminated C string pointer")
            if not self._types.native_is_const(pointer.pointee):
                raise NativeImportError(f"{what} {key} requires a const string pointer; a mutable buffer is a text output")
            self._require_unit(pointer.pointee, wide, what, key)
            texts.append(
                NativeTextParameter(index, wide=wide, nullable=self._types.call_nullability(native) == "nullable")
            )
        texts.sort(key=lambda text: text.parameter_index)

        outputs = []
        for key in output_keys:
            self._state.output_parameters.discard(key)
            index = position(key, "output-parameters")
            pointer = self._types.unqualified_native(signature.parameters[index])
            if not isinstance(pointer, NativePointer):
                raise NativeImportError(f"output-parameters {key} requires a T* out-parameter")
            if self._types.native_is_const(pointer.pointee):
                raise NativeImportError(f"output-parameters {key} requires a writable out-parameter")
            resource = self._types.resource_name(pointer.pointee)
            plain_record = False
            if resource:
                binding = self._state.resources[resource]
                if binding.ownership not in ("unique", "reference-counted") or binding.storage:
                    raise NativeImportError(
                        f"output-parameters {key} requires a unique or reference-counted pointer resource"
                    )
                value_type = ast.TypeExpr(base=resource)
            else:
                value = self._types.unqualified_native(pointer.pointee)
                plain_record = (
                    isinstance(value, NativeRecordType)
                    and value.record_kind == "struct"
                    and value.complete
                    and self._types._realtime_pod(pointer.pointee)
                )
                if not (
                    isinstance(value, NativeEnumType)
                    or (isinstance(value, NativeBuiltin) and value.name != "void")
                    or plain_record
                ):
                    raise NativeImportError(
                        f"output-parameters {key} requires a scalar, enum, plain record or declared resource"
                    )
                value_type = self._types.call_type(pointer.pointee)
            outputs.append(
                NativeOutputParameter(index, value_type, resource, is_record=not resource and plain_record)
            )
        outputs.sort(key=lambda output: output.parameter_index)

        text_output = None
        if text_binding is not None:
            text_output = self._text_output(text_binding, signature, position)

        return_native = signature.return_type
        returned = self._types.unqualified_native(return_native)
        returns_void = isinstance(returned, NativeBuiltin) and returned.name == "void"
        status = None
        if status_binding is not None:
            status = self._status(status_binding, returned, returns_void)
        if text_output is not None and text_output.length == "return" and not self._integral(returned):
            raise NativeImportError(f'text output of {name} with length = "return" requires an integer return')

        keeps_return = not (
            returns_void
            or (text_output is not None and text_output.length == "return")
            or (status is not None and status.success in _CONSUMING_SUCCESS)
        )
        throws = status is not None and status.failure == "throw"
        values = []
        if keeps_return:
            if resource_result:
                values.append(
                    ast.TypeExpr(base=resource_result)
                    if throws and status.success in ("nonnull", "valid-handle")
                    else self._types.resource_call_type(return_native, resource_result)
                )
            else:
                values.append(self._types.call_type(return_native))
        by_position = {output.parameter_index: output.value_type for output in outputs}
        if text_output is not None:
            by_position[text_output.buffer_index] = ast.TypeExpr(base="string")
        values.extend(by_position[index] for index in sorted(by_position))
        managed = [value for value in values if value.base == "string" or value.base in self._state.resources]
        if managed and len(values) > 1:
            raise NativeImportError(
                f"{name}: a string or resource result must be the only result; a tuple holds plain values"
            )
        if status is not None and status.failure == "optional":
            if not values:
                result = ast.TypeExpr(base="bool")
            elif managed:
                value = values[0]
                result = (
                    ast.TypeExpr(base="string", is_nullable=True)
                    if value.base == "string"
                    else ast.TypeExpr(base=value.base, is_nullable=True, pointer_depth=1)
                )
            else:
                raise NativeImportError(
                    f'status.{name}: failure = "optional" needs no result or a string or resource result; '
                    'use failure = "throw"'
                )
        elif not values:
            result = ast.TypeExpr(base="void")
        elif len(values) == 1:
            result = values[0]
        else:
            result = ast.TypeExpr(base="Tuple", generic_args=values)
        projection = NativeSafeProjection(
            text_parameters=tuple(texts),
            outputs=tuple(outputs),
            text_output=text_output,
            status=status,
            keeps_return=keeps_return,
            returns_owned=bool(managed),
            return_type=None if returns_void or resource_result else self._types.call_type(return_native),
            return_is_record=isinstance(returned, NativeRecordType),
            parameter_names=tuple(parameter_names),
        )
        if name in self._state.realtime and (
            projection.returns_owned or text_output is not None or (status is not None and status.failure == "throw")
        ):
            raise NativeImportError(f"realtime-safe {name} cannot allocate or throw through its safe projections")
        return projection, result

    def _text_output(self, binding, signature, position):
        what = "wide-text-outputs" if binding.wide else "text-outputs"
        function, rest = binding.key.split(".", 1)
        buffer_name, capacity_name = rest.split(":", 1)
        buffer_index = position(f"{function}.{buffer_name}", what)
        capacity_index = position(f"{function}.{capacity_name}", what)
        buffer = self._types.unqualified_native(signature.parameters[buffer_index])
        if not isinstance(buffer, NativePointer) or self._types.native_is_const(buffer.pointee):
            raise NativeImportError(f"{what} {binding.key} requires a writable character buffer")
        self._require_unit(buffer.pointee, binding.wide, what, binding.key)
        capacity_native = signature.parameters[capacity_index]
        capacity = self._types.unqualified_native(capacity_native)
        in_out = isinstance(capacity, NativePointer)
        scalar = self._types.unqualified_native(capacity.pointee) if in_out else capacity
        if not self._integral(scalar) or (in_out and self._types.native_is_const(capacity.pointee)):
            raise NativeImportError(f"{what} {binding.key} capacity must be an integer or a writable integer pointer")
        capacity_type = (
            self._types.call_type(capacity.pointee) if in_out else self._types.call_type(capacity_native, parameter=True)
        )
        length = binding.length
        length_index = -1
        length_type = None
        if length not in ("return", "nul"):
            length_index = position(length, what)
            if length_index == capacity_index:
                if not in_out:
                    raise NativeImportError(f"{what} {binding.key} length parameter must be a writable integer pointer")
                length_type = capacity_type
            else:
                if in_out:
                    raise NativeImportError(f"{what} {binding.key}: an in/out capacity already reports the length")
                reported = self._types.unqualified_native(signature.parameters[length_index])
                if (
                    not isinstance(reported, NativePointer)
                    or self._types.native_is_const(reported.pointee)
                    or not self._integral(self._types.unqualified_native(reported.pointee))
                ):
                    raise NativeImportError(f"{what} {binding.key} length parameter must be a writable integer pointer")
                length_type = self._types.call_type(reported.pointee)
            length = "parameter"
        return NativeTextOutput(
            buffer_index=buffer_index,
            capacity_index=capacity_index,
            wide=binding.wide,
            capacity_type=capacity_type,
            length=length,
            length_index=length_index,
            length_type=length_type,
            capacity_in_out=in_out,
            grow=binding.grow,
        )

    def _status(self, binding, returned, returns_void):
        name = binding.function
        if returns_void:
            raise NativeImportError(f"status.{name} requires a status return, not void")
        if binding.success in ("nonnull", "valid-handle"):
            if not isinstance(returned, NativePointer):
                raise NativeImportError(f'status.{name}.success = "{binding.success}" requires a pointer or handle return')
        elif not (self._integral(returned) or self._boolean(returned) or isinstance(returned, NativeEnumType)):
            raise NativeImportError(f'status.{name}.success = "{binding.success}" requires an integer return')
        if (
            binding.success in ("nonnegative", "hresult-ok")
            and isinstance(returned, NativeBuiltin)
            and returned.signedness == "unsigned"
        ):
            raise NativeImportError(f'status.{name}.success = "{binding.success}" requires a signed return')
        if binding.error == "return" and not self._integral(returned):
            raise NativeImportError(f'status.{name}.error = "return" requires an integer return')
        windows_only = binding.error == "last-error" or binding.success == "hresult-ok"
        if windows_only and not self._state.windows_target:
            raise NativeImportError(f"status.{name}: last-error and hresult-ok require a Windows target")
        messages = (
            "format-message" if self._state.windows_target and binding.error in ("last-error", "return") else "strerror"
        )
        return NativeStatusProjection(binding.success, binding.error, binding.failure, messages)

    def _require_unit(self, pointee, wide, what, key):
        unit = self._types.unqualified_native(pointee)
        if wide:
            if not isinstance(unit, NativeBuiltin) or unit.bits != 16 or self._boolean(unit):
                raise NativeImportError(f"{what} {key} requires 16-bit UTF-16 code units")
            if not self._state.windows_target:
                raise NativeImportError(f"{what} {key} currently requires a Windows target")
        elif not isinstance(unit, NativeBuiltin) or unit.name != "char":
            raise NativeImportError(f"{what} {key} requires char code units")

    @staticmethod
    def _boolean(native):
        return isinstance(native, NativeBuiltin) and native.name in ("bool", "_Bool")

    @staticmethod
    def _integral(native):
        return (
            isinstance(native, NativeBuiltin)
            and native.signedness in ("signed", "unsigned")
            and native.name not in ("bool", "_Bool")
        )
