"""Generate both compilers' binary AST codecs from one ASDL schema.

The stream format is described in docs/design/modular-compilation.md
("Interface file format"). Each constructor is a tag (its NK_ ordinal), a
bitmask of its bool fields, then its other fields in ASDL order. Positions
go to a separate stream so they can stay out of interface hashes. Python
reads a generated schema table; the self-hosted compiler gets one generated
encode and decode branch per constructor.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path, PurePosixPath

from src.compiler.python.syntax.grammar import GrammarRepository

from . import GeneratedArtifact, GeneratedSourceError, GeneratedSourceStyle
from .asdl import AsdlModule, AsdlSchemaParser
from .ast import BtrcAstRenderer, BtrcFieldLayout

# Position fields go to the positions stream; provenance is not encoded.
POSITION_FIELDS = frozenset(
    {"line", "col", "name_line", "name_col", "target_line", "target_col"}
)
PROVENANCE_FIELDS = frozenset({"source_file"})
# Callable bodies an interface may elide outside templates.
ELIDABLE_BODIES = frozenset(
    {
        ("FunctionDecl", "body"),
        ("MethodDecl", "body"),
        ("PropertyDecl", "getter_body"),
        ("PropertyDecl", "setter_body"),
    }
)
# A value both parsers derive from another field: IntLiteral.value comes from
# its spelling, which btrcc keeps only as a small-value cache.
DERIVED_FROM_RAW = frozenset({("IntLiteral", "value")})


@dataclass(frozen=True, slots=True)
class _Field:
    name: str
    kind: str
    layout: BtrcFieldLayout


class AstBinaryCodecGenerator:
    """Render the Python schema table and the btrcc codec for one ASDL schema."""

    @classmethod
    def for_repository(cls, repository_root: Path) -> AstBinaryCodecGenerator:
        schema_path = "src/language/ast.asdl"
        schema = AsdlSchemaParser(
            (repository_root / schema_path).read_text(encoding="utf-8")
        ).parse()
        grammar = GrammarRepository(
            str(repository_root / "src/language/grammar.ebnf")
        ).load()
        return cls(schema, BtrcAstRenderer(schema, grammar.keywords), schema_path)

    PYTHON_OUTPUT = PurePosixPath("src/compiler/python/syntax/ast/binary_schema.py")
    SELFHOST_OUTPUT = PurePosixPath("src/compiler/btrc/generated/ast/Codec.btrc")

    def __init__(
        self,
        schema: AsdlModule,
        renderer: BtrcAstRenderer,
        schema_path: str = "src/language/ast.asdl",
    ):
        self._schema = schema
        self._schema_path = schema_path
        self._constructors = tuple(
            (
                name,
                tag,
                tuple(
                    _Field(layout.field.name, self._kind(name, layout), layout)
                    for layout in fields
                ),
            )
            for name, tag, fields in renderer.field_layout()
        )
        self._elided_tag = len(self._constructors) + 1

    def artifacts(self) -> tuple[GeneratedArtifact, ...]:
        btrc = self._render_btrc()
        return (
            GeneratedArtifact(
                self.PYTHON_OUTPUT, self._render_python().encode("utf-8")
            ),
            GeneratedArtifact(
                self.SELFHOST_OUTPUT,
                GeneratedSourceStyle.format_btrc(btrc, self.SELFHOST_OUTPUT),
            ),
        )

    def _kind(self, constructor: str, layout: BtrcFieldLayout) -> str:
        field = layout.field
        if field.name in PROVENANCE_FIELDS:
            return "provenance"
        if field.name in POSITION_FIELDS:
            if field.type_name != "int" or field.is_sequence or field.is_optional:
                raise GeneratedSourceError(
                    f"position field {constructor}.{field.name} must be a plain int"
                )
            return "line" if field.name.endswith("line") else "column"
        if (constructor, field.name) in DERIVED_FROM_RAW:
            return "derived-int"
        if layout.simple_enum:
            raise GeneratedSourceError(
                f"simple enum field {constructor}.{field.name} has no binary encoding yet"
            )
        if layout.category == "strlist":
            return "strlist"
        if layout.category == "nodelist":
            return "nodelist"
        if layout.category == "node":
            return "node"
        if layout.declared_type == "string":
            return "optstr" if field.is_optional else "str"
        if layout.declared_type == "bool":
            return "bool"
        if layout.declared_type == "int":
            return "int"
        if layout.declared_type == "double":
            return "float"
        raise GeneratedSourceError(
            f"no binary encoding for {constructor}.{field.name}: {layout.declared_type}"
        )

    def _ordered(self, name: str, fields: tuple[_Field, ...]) -> tuple[_Field, ...]:
        """Encoding order: a derived value follows the field it derives from."""

        if not any((name, field.name) in DERIVED_FROM_RAW for field in fields):
            return fields
        derived = tuple(
            field for field in fields if (name, field.name) in DERIVED_FROM_RAW
        )
        rest = tuple(
            field for field in fields if (name, field.name) not in DERIVED_FROM_RAW
        )
        return rest + derived

    # -- Python ------------------------------------------------------------

    def _render_python(self) -> str:
        lines = [
            '"""Binary AST schema: per constructor, its tag and its fields in encoding order.',
            "",
            f"Auto-generated from {self._schema_path} by src/compiler/codegen/ast_binary.py.",
            "DO NOT EDIT BY HAND.",
            '"""',
            "",
            "from __future__ import annotations",
            "",
            f"ELIDED_TAG = {self._elided_tag}",
            "",
            "# (constructor, tag, ((field, kind), ...)); kinds: str, optstr, strlist, int, float,",
            "# bool, node, nodelist, line, column, provenance, derived-int.",
            "CONSTRUCTORS: tuple[tuple[str, int, tuple[tuple[str, str], ...]], ...] = (",
        ]
        for name, tag, fields in self._constructors:
            rows = ", ".join(
                f'("{field.name}", "{field.kind}")'
                for field in self._ordered(name, fields)
            )
            lines.append(
                f'    ("{name}", {tag}, ({rows}{"," if len(fields) == 1 else ""})),'
            )
        lines.append(")")
        lines.append("")
        lines.append("ELIDABLE_BODIES: frozenset[tuple[str, str]] = frozenset(")
        lines.append("    {")
        for constructor, field in sorted(ELIDABLE_BODIES):
            lines.append(f'        ("{constructor}", "{field}"),')
        lines.append("    }")
        lines.append(")")
        return "\n".join(lines) + "\n"

    # -- btrcc -------------------------------------------------------------

    def _render_btrc(self) -> str:
        out = [
            "/* Binary AST codec for the self-hosted compiler.",
            " *",
            f" * Auto-generated from {self._schema_path} by src/compiler/codegen/ast_binary.py.",
            " * DO NOT EDIT BY HAND. The stream primitives, template tracking and body",
            " * elision belong to the handwritten AstBinaryWriter and AstBinaryReader",
            " * (syntax/AstBinary.btrc). */",
            "",
            "import ../../syntax/AstBinary.btrc;",
            "",
            "class AstBinaryCodec {",
            f"    class int elidedTag() {{ return {self._elided_tag}; }}",
            "",
            "    /// Encodes `node` (or a null marker) into `w`.",
            "    class void encode(AstBinaryWriter w, Node? value) {",
            "        if (value == null) { w.varint(0ULL); return; }",
            "        Node node = (Node)value;",
            "        w.varint((unsigned long long)node.kind);",
            "        switch (node.kind) {",
        ]
        for name, tag, fields in self._constructors:
            out.append(f"            case {tag}: {{")
            out.extend(
                "                " + line for line in self._btrc_encode(name, fields)
            )
            out.append("                break;")
            out.append("            }")
        out.extend(
            (
                '            default: { throw "binary AST: unknown node kind"; }',
                "        }",
                "    }",
                "",
                "    /// Decodes one node (or null) from `r`.",
                "    class Node? decode(AstBinaryReader r) {",
                "        int tag = r.tag();",
                "        if (tag == 0) { return null; }",
                f"        if (tag == {self._elided_tag}) {{ return r.elidedBody(); }}",
                "        Node node = Node();",
                "        node.kind = tag;",
                "        switch (tag) {",
            )
        )
        for name, tag, fields in self._constructors:
            out.append(f"            case {tag}: {{")
            out.extend(
                "                " + line for line in self._btrc_decode(name, fields)
            )
            out.append("                break;")
            out.append("            }")
        out.extend(
            (
                '            default: { throw "binary AST: unknown node kind"; }',
                "        }",
                "        return node;",
                "    }",
                "",
                '    /// The name an interface index files `node` under: its `name` field, or "".',
                "    class string declarationName(Node node) {",
                "        switch (node.kind) {",
            )
        )
        for _name, tag, fields in self._constructors:
            named = next(
                (
                    field
                    for field in fields
                    if field.name == "name" and field.kind == "str"
                ),
                None,
            )
            if named is not None:
                out.append(f"            case {tag}: {{ return {self._read(named)}; }}")
        out.extend(
            (
                '            default: { return ""; }',
                "        }",
                "    }",
                "}",
            )
        )
        return "\n".join(out) + "\n"

    @staticmethod
    def _read(field: _Field) -> str:
        layout = field.layout
        return f"node.{layout.storage}()" if layout.lazy else f"node.{layout.storage}"

    def _template_field(self, fields: tuple[_Field, ...]) -> _Field | None:
        return next((field for field in fields if field.name == "generic_params"), None)

    def _btrc_encode(self, name: str, fields: tuple[_Field, ...]) -> list[str]:
        lines: list[str] = []
        bools = [field for field in self._ordered(name, fields) if field.kind == "bool"]
        if bools:
            terms = " | ".join(
                f"({self._read(field)} ? {1 << index}ULL : 0ULL)"
                for index, field in enumerate(bools)
            )
            lines.append(f"w.varint({terms});")
        template = self._template_field(fields)
        if template is not None:
            lines.append(f"bool template = {self._read(template)}.length > 0;")
            lines.append("if (template) { w.enterTemplate(); }")
        for field in self._ordered(name, fields):
            read = self._read(field)
            kind = field.kind
            if kind in {"bool", "provenance"}:
                continue
            if kind == "line":
                lines.append(f"w.line({read});")
            elif kind == "column":
                lines.append(f"w.column({read});")
            elif kind == "derived-int":
                lines.append(
                    f"if (node.raw.isEmpty()) {{ w.zigzag((long long){read}); }}"
                )
            elif kind == "str":
                lines.append(f"w.str({read});")
            elif kind == "optstr":
                if field.layout.nullable_string:
                    lines.append(f"w.optStr({read});")
                else:
                    lines.append(f"w.optStrEmpty({read});")
            elif kind == "strlist":
                lines.append(f"w.strList({read});")
            elif kind == "int":
                lines.append(f"w.zigzag((long long){read});")
            elif kind == "float":
                lines.append(f"w.float64({read});")
            elif kind == "node":
                if (name, field.name) in ELIDABLE_BODIES:
                    lines.append(
                        f"if ({read} != null && w.elides(node)) {{ w.elided(node, {self._elided_tag}); }}"
                    )
                    lines.append(f"else {{ AstBinaryCodec.encode(w, {read}); }}")
                else:
                    lines.append(f"AstBinaryCodec.encode(w, {read});")
            elif kind == "nodelist":
                lines.append(f"w.varint((unsigned long long){read}.length);")
                lines.append(
                    f"for item in {read} {{ AstBinaryCodec.encode(w, item); }}"
                )
            else:
                raise GeneratedSourceError(f"unhandled kind {kind}")
        if template is not None:
            lines.append("if (template) { w.leaveTemplate(); }")
        return lines

    def _btrc_decode(self, name: str, fields: tuple[_Field, ...]) -> list[str]:
        lines: list[str] = []
        bools = [field for field in self._ordered(name, fields) if field.kind == "bool"]
        if bools:
            lines.append("unsigned long long flags = r.varint();")
            for index, field in enumerate(bools):
                lines.append(
                    f"node.{field.layout.storage} = (flags & {1 << index}ULL) != 0ULL;"
                )
        for field in self._ordered(name, fields):
            layout = field.layout
            kind = field.kind
            target = f"node.{layout.storage}"
            if kind in {"bool", "provenance"}:
                continue
            if kind == "line":
                lines.append(f"{target} = r.line();")
            elif kind == "column":
                lines.append(f"{target} = r.column();")
            elif kind == "derived-int":
                lines.append(
                    f"{target} = node.raw.isEmpty() ? (int)r.zigzag() : r.integerFromRaw(node.raw);"
                )
            elif kind == "str":
                lines.append(f"{target} = r.str();")
            elif kind == "optstr":
                lines.append(
                    f"{target} = {'r.optStr()' if layout.nullable_string else 'r.optStrEmpty()'};"
                )
            elif kind == "int":
                lines.append(f"{target} = (int)r.zigzag();")
            elif kind == "float":
                lines.append(f"{target} = r.float64();")
            elif kind == "node":
                lines.append(
                    f"{{ Node? child = AstBinaryCodec.decode(r); if (child != null) {{ {target} = (Node)child; }} }}"
                )
            elif kind in {"strlist", "nodelist"}:
                element = "string" if kind == "strlist" else "Node"
                read = (
                    "r.str()" if kind == "strlist" else "(Node)AstBinaryCodec.decode(r)"
                )
                lines.append("{")
                lines.append("    int count = r.count();")
                lines.append("    if (count > 0) {")
                if layout.lazy and not layout.read_only:
                    lines.append(
                        f"        Vector<{element}> items = node.{layout.storage}Mut();"
                    )
                elif layout.lazy:
                    lines.append(f"        Vector<{element}> items = [];")
                    lines.append(f"        node.{layout.storage}Storage = items;")
                else:
                    lines.append(
                        f"        Vector<{element}> items = node.{layout.storage};"
                    )
                lines.append(
                    f"        for (int index = 0; index < count; index++) {{ items.push({read}); }}"
                )
                lines.append("    }")
                lines.append("}")
            else:
                raise GeneratedSourceError(f"unhandled kind {kind}")
        return lines
