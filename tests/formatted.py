"""The formatted text of a program, from the tool that `btrc.cli fmt` starts. It throws `Refused` for a text that is none."""

from btrc import formatter
from btrc.tools import Refused, ask  # noqa: F401


def format_source(source: str, loaded, store: str = formatter.STORE) -> str:
    return ask(store, "formatter", formatter.grammar_of(loaded, store).encode(), source.encode())[0].decode()
