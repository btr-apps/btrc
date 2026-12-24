"""The parts of a type, for the body of a feature that goes through them: the fields of a struct or the cases of an
enum, each as one node of a feature that the language names."""

from .inference import Core
from .parser import LEAF, MANY, NODE, PARAMETER
from .reader import Feature, Parameter
from .symbol_table import CheckError, Expansion, UserType, Word


def filled(checker, core: Core, parameter: Parameter) -> Word | tuple:
    """What a @typeName or a @parts parameter has, for the type of the expression that it names."""
    own, language, token = core.feature.by_name, checker.language, core.word.token
    said = parameter.annotation("parts") or parameter.annotation("typeName")
    value = core.values[own[str(said.values[0])]]
    if value.type is None:
        raise CheckError(value.word, "E0104", "can't infer which type this is", False)
    type = checker.types[value.type]
    if parameter.takes == "String":
        return Word(language.spell(type.name), token, core.word.expansion)
    each, reads = (language.by_name[str(name)] for name in said.values[1:])
    others = language.by_name[str(said.named["others"])] if "others" in said.named else None

    def node(feature: Feature, name: str) -> list:
        """A node of a feature: it gets what the feature around it has under the same names, the name and the part."""
        def child(one: Parameter) -> list:
            if one.takes == "TypeName":  # an expression can stand there too, so it is read as one
                return node(language.reads, type.name)
            if one.takes in ("String", "Field", "Variable"):
                return [LEAF, token, f'"{name}"' if one.takes == "String" else name]
            return node(reads, name) if one.has("part") else [
                PARAMETER, own[one.name if one.name in own else str(said.values[0])], token]
        pattern = next(n for n, found in enumerate(language.grammar.patterns) if feature in found)
        return [NODE, pattern, token, token, [child(feature.parameters[index]) for index in feature.order]]

    fields = type.fields.items() if isinstance(type, UserType) else ()
    seen = [name for name, (_, access, *_) in fields if others is None or access == "public"]
    nodes = [node(each, name) for name in seen] + [node(others, "") for _ in range(len(seen) < len(fields))]
    return [MANY, nodes], Expansion(core.word.expansion.number, core.feature, core.values, core.word, core.types)
