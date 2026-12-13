"""Configurable btrc-aware presentation of LLDB values.

The generated C represents btrc values as tagged C structs. A
``BtrcValuePresenter`` turns an ``lldb.SBValue`` into a btrc-level display: a
``string`` shows its text, a ``Vector<int>`` shows ``[10, 20, 30]``, a ``Map``
shows ``{a: 1}``, and a class instance shows its fields by btrc name while
hiding its ARC header.

Layouts are discovered from debug types and fields rather than a separate
registry, so presentation follows the generated stdlib collection layouts.
"""

from __future__ import annotations


class BtrcValuePresenter:
    """Own recursive LLDB value classification, summaries, and children."""

    DEFAULT_MAX_ELEMENTS = 100
    DEFAULT_MAX_OBJECT_FIELDS = 12

    def __init__(
        self,
        *,
        max_elements: int = DEFAULT_MAX_ELEMENTS,
        max_object_fields: int = DEFAULT_MAX_OBJECT_FIELDS,
    ) -> None:
        if max_elements < 0:
            raise ValueError("max_elements must be non-negative")
        if max_object_fields < 0:
            raise ValueError("max_object_fields must be non-negative")
        self.max_elements = max_elements
        self.max_object_fields = max_object_fields

    def classify(self, value) -> str:
        """Classify the debug type before reading its data."""
        type_name = self._type_name(value)
        c_type_name = value.GetType().GetName() or ""
        if self._is_string_type_name(c_type_name):
            return "string"
        if type_name.startswith(("btrc_Vector_", "btrc_List_")):
            return "vector"
        if type_name.startswith("btrc_Map_"):
            return "map"
        if type_name.startswith("btrc_Set_"):
            return "set"
        struct_type = self._struct_type(value)
        if struct_type.IsValid():
            fields = [struct_type.GetFieldAtIndex(i).GetName() for i in range(struct_type.GetNumberOfFields())]
            if self._value_type(value).IsPointerType() and any(self._is_arc_header(name) for name in fields):
                if type_name == "Bytes" and {"data", "len", "cap"}.issubset(fields):
                    return "bytes"
                return "object"
            if fields in (["tag"], ["tag", "data"]) and self._enum_variant(value):
                return "enum"
        return "plain"

    def summarize(self, value) -> str:
        """Return a btrc-level one-line summary for an ``SBValue``."""
        try:
            kind = self.classify(value)
            if kind == "string":
                return self._string_summary(value)
            if kind == "bytes":
                return self._bytes_summary(value)
            if kind == "enum":
                return self._enum_summary(value)
            if kind == "vector":
                return self._vector_summary(value)
            if kind == "map":
                return self._map_summary(value)
            if kind == "set":
                return self._set_summary(value)
            if kind == "object":
                return self._object_summary(value)
            raw_value = value.GetValue()
            if raw_value is not None and self._is_null(value):
                return "null"
            return raw_value if raw_value is not None else (value.GetSummary() or "")
        except Exception as error:  # never let formatting crash a debug session
            return f"<error: {error}>"

    def children(self, value):
        """Return expandable ``(name, SBValue)`` pairs for a structured value."""
        try:
            kind = self.classify(value)
            if kind in ("string", "plain") or self._is_null(value):
                return []
            struct_value = self._deref(value)
            if kind == "bytes":
                return self._byte_children(struct_value)
            if kind == "enum":
                return self._enum_children(value)
            if kind == "vector":
                length = struct_value.GetChildMemberWithName("len").GetValueAsSigned()
                data = struct_value.GetChildMemberWithName("data")
                return [
                    (f"[{index}]", data.GetChildAtIndex(index, 0, True))
                    for index in range(min(length, self.max_elements))
                ]
            if kind in ("map", "set"):
                return self._collection_children(struct_value, kind)
            if kind == "object":
                return [
                    (name, struct_value.GetChildMemberWithName(name))
                    for name in self._field_names(struct_value)
                    if not self._is_arc_header(name)
                ]
            return []
        except Exception:
            return []

    def _value_type(self, value):
        """Return a value's type without top-level C qualifiers."""
        value_type = value.GetType()
        get_unqualified = getattr(value_type, "GetUnqualifiedType", None)
        if get_unqualified is None:
            return value_type
        unqualified = get_unqualified()
        return unqualified if unqualified.IsValid() else value_type

    def _struct_type(self, value):
        """Return the pointee struct type for ``T*``, otherwise the value type."""
        value_type = self._value_type(value)
        if value_type.IsPointerType():
            return value_type.GetPointeeType()
        return value_type

    def _type_name(self, value) -> str:
        return (self._struct_type(value).GetName() or "").removeprefix("struct ")

    def _deref(self, value):
        if self._value_type(value).IsPointerType():
            return value.Dereference()
        return value

    def _is_null(self, value) -> bool:
        return self._value_type(value).IsPointerType() and value.GetValueAsUnsigned() == 0

    def _field_names(self, struct_value):
        return [struct_value.GetChildAtIndex(index).GetName() for index in range(struct_value.GetNumChildren())]

    def _is_arc_header(self, name: str | None) -> bool:
        """Accept both the current aggregate header and legacy scalar slot."""
        return name in {"__arc", "__rc"}

    def _is_string_type_name(self, c_type_name: str) -> bool:
        """Recognize btrc strings despite C debug-info qualifiers and spacing."""
        words = c_type_name.replace("*", " * ").split()
        unqualified = [word for word in words if word not in {"const", "volatile", "restrict", "_Atomic"}]
        return unqualified == ["char", "*"]

    def _element_summary(self, element) -> str:
        """Render a collection element through this presenter's policy."""
        kind = self.classify(element)
        if kind == "string":
            return self._string_summary(element)
        if kind != "plain":
            return self.summarize(element)
        raw_value = element.GetValue()
        if raw_value is not None and self._is_null(element):
            return "null"
        return raw_value if raw_value is not None else "?"

    def _string_summary(self, value) -> str:
        if self._is_null(value):
            return "null"
        summary = value.GetSummary()
        if summary:
            return summary
        data = value.GetPointeeData(0, 1)
        return '""' if data.GetByteSize() == 0 else value.GetValue() or '""'

    def _byte_children(self, struct_value):
        length = struct_value.GetChildMemberWithName("len").GetValueAsSigned()
        capacity = struct_value.GetChildMemberWithName("cap").GetValueAsSigned()
        data = struct_value.GetChildMemberWithName("data")
        if length < 0 or length > capacity or (length and self._is_null(data)):
            raise ValueError("invalid Bytes storage")
        return [(f"[{i}]", data.GetChildAtIndex(i, 0, True)) for i in range(min(length, self.max_elements))]

    def _bytes_summary(self, value) -> str:
        if self._is_null(value):
            return "null"
        buffer = self._deref(value)
        length = buffer.GetChildMemberWithName("len").GetValueAsSigned()
        parts = []
        for _, byte in self._byte_children(buffer):
            if not byte.IsValid():
                raise ValueError("unreadable Bytes storage")
            parts.append(f"{byte.GetValueAsUnsigned() & 0xFF:02x}")
        if length > len(parts):
            parts.append(f"... +{length - len(parts)}")
        return f"Bytes[{' '.join(parts)}]  (len={length})"

    def _enum_variant(self, value) -> str:
        if self._is_null(value):
            return ""
        name = self._type_name(value)
        tag = self._deref(value).GetChildMemberWithName("tag")
        if self._type_name(tag).removeprefix("enum ") != f"{name}_Tag":
            return ""
        label = tag.GetValue() or ""
        if not label.startswith(f"{name}_") or not label.endswith("_TAG"):
            return ""
        return label.removeprefix(f"{name}_").removesuffix("_TAG")

    def _enum_children(self, value):
        # Only read the active union member. Empty variants have none.
        variant = self._enum_variant(value)
        if not variant:
            return []
        data = self._deref(value).GetChildMemberWithName("data")
        if not data.IsValid():
            return []
        payload = data.GetChildMemberWithName(variant)
        if not payload.IsValid():
            return []
        return [
            (name.removeprefix("__btrc_source_"), payload.GetChildMemberWithName(name))
            for name in self._field_names(payload)[: self.max_object_fields]
        ]

    def _enum_summary(self, value) -> str:
        name = self._type_name(value)
        variant = self._enum_variant(value)
        parts = [f"{key}={self._element_summary(child)}" for key, child in self._enum_children(value)]
        suffix = f"({', '.join(parts)})" if parts else ""
        return f"{name}.{variant}{suffix}"

    def _vector_summary(self, value) -> str:
        if self._is_null(value):
            return "null"
        struct_value = self._deref(value)
        length = struct_value.GetChildMemberWithName("len").GetValueAsSigned()
        data = struct_value.GetChildMemberWithName("data")
        shown = min(length, self.max_elements)
        parts = [self._element_summary(data.GetChildAtIndex(index, 0, True)) for index in range(shown)]
        if length > shown:
            parts.append(f"... +{length - shown}")
        return f"[{', '.join(parts)}]  (len={length})"

    def _map_summary(self, value) -> str:
        if self._is_null(value):
            return "null"
        struct_value = self._deref(value)
        capacity = struct_value.GetChildMemberWithName("cap").GetValueAsSigned()
        length = struct_value.GetChildMemberWithName("len").GetValueAsSigned()
        keys = struct_value.GetChildMemberWithName("keys")
        values = struct_value.GetChildMemberWithName("values")
        occupied = struct_value.GetChildMemberWithName("occupied")
        parts = []
        for index in range(capacity):
            if len(parts) >= self.max_elements:
                break
            if occupied.GetChildAtIndex(index, 0, True).GetValueAsUnsigned():
                key = self._element_summary(keys.GetChildAtIndex(index, 0, True))
                item = self._element_summary(values.GetChildAtIndex(index, 0, True))
                parts.append(f"{key}: {item}")
        return f"{{{', '.join(parts)}}}  (len={length})"

    def _set_summary(self, value) -> str:
        if self._is_null(value):
            return "null"
        struct_value = self._deref(value)
        capacity = struct_value.GetChildMemberWithName("cap").GetValueAsSigned()
        length = struct_value.GetChildMemberWithName("len").GetValueAsSigned()
        items = struct_value.GetChildMemberWithName("keys") or struct_value.GetChildMemberWithName("items")
        occupied = struct_value.GetChildMemberWithName("occupied")
        parts = []
        for index in range(capacity):
            if len(parts) >= self.max_elements:
                break
            if occupied.GetChildAtIndex(index, 0, True).GetValueAsUnsigned():
                parts.append(self._element_summary(items.GetChildAtIndex(index, 0, True)))
        return f"{{{', '.join(parts)}}}  (len={length})"

    def _object_summary(self, value) -> str:
        if self._is_null(value):
            return "null"
        struct_value = self._deref(value)
        fields = []
        for name in self._field_names(struct_value):
            if self._is_arc_header(name):
                continue
            if len(fields) >= self.max_object_fields:
                break
            fields.append(f"{name}={self._element_summary(struct_value.GetChildMemberWithName(name))}")
        return f"{self._type_name(value)} {{{', '.join(fields)}}}"

    def _collection_children(self, struct_value, kind: str):
        capacity = struct_value.GetChildMemberWithName("cap").GetValueAsSigned()
        occupied = struct_value.GetChildMemberWithName("occupied")
        keys = struct_value.GetChildMemberWithName("keys") or struct_value.GetChildMemberWithName("items")
        values = struct_value.GetChildMemberWithName("values")
        children = []
        for index in range(capacity):
            if len(children) >= self.max_elements:
                break
            if not occupied.GetChildAtIndex(index, 0, True).GetValueAsUnsigned():
                continue
            key = keys.GetChildAtIndex(index, 0, True)
            if kind == "map" and values.IsValid():
                children.append((str(self._element_summary(key)), values.GetChildAtIndex(index, 0, True)))
            else:
                children.append((f"[{len(children)}]", key))
        return children


class LldbLocals:
    """Print source locals using the same summaries as the debug adapter."""

    def __init__(self, debugger, internal_dict):
        self.presenter = BtrcValuePresenter()

    def __call__(self, debugger, command, exe_ctx, result):
        if command.strip():
            result.SetError("usage: btrc-locals")
            return
        frame = exe_ctx.GetFrame()
        if not frame.IsValid():
            result.SetError("select a stopped frame first")
            return
        variables = frame.GetVariables(True, True, False, True)
        for index in range(variables.GetSize()):
            value = variables.GetValueAtIndex(index)
            name = value.GetName()
            if name and not name.startswith("__"):
                result.AppendMessage(f"{name} = {self.presenter.summarize(value)}")
