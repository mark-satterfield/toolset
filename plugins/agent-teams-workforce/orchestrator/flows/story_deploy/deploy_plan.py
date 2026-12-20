"""Read what the plan of a deploy command would run: packages it publishes, SSM parameters it reads.

A plan is the output of ``task --dry``. This is no shell parser: text is left out only while the quoting is
certain and nothing could run that text, and everything else counts as commands. A command that cannot be
read with certainty is therefore reported as publishing rather than missed. Every pattern consumes its text
without backtracking over it, so reading takes time linear in the plan's length.
"""

from __future__ import annotations

import re
from typing import Final

_PLANNED: Final = re.compile(r"(?m)^task: \[[^\]\n]*\] ")
"""What ``task --dry`` prints before each planned command, which a shell of its own runs."""

_PARAMETER: Final = r"""\$\{[^{}'"`\\$]*+\}"""
_SINGLE: Final = r"'[^']*+'"
_PLAIN: Final = rf"""\$(?![({{])|{_PARAMETER}"""
_LITERAL_DOUBLE: Final = rf"""\"(?:[^"\\`$]|\\.|{_PLAIN})*+\""""
"""Double quotes that hold no command."""
_SUBSTITUTION: Final = (
    rf"""\$\((?:[^()"'`\\#$<]|<(?!<)|\\.|{_SINGLE}|{_LITERAL_DOUBLE}|\$(?![({{'"])|{_PARAMETER})*+\)"""
)
"""A command substitution that holds no other one."""
_DOUBLE: Final = rf"""\"(?:[^"\\`$]|\\.|{_SUBSTITUTION}|{_PLAIN})*+\""""

_STARTS: Final = r"(?:\A|(?<=[^\\][\n;])|(?<=&&)|(?<=\|\|))[ \t]*+(?:(?:then|do|else|\{)[ \t]++)?"
_COMMENT: Final = r"(?<![^\s;&|])\#[^\n]*+"
_PRINTED: Final = (
    rf"""{_STARTS}(?:echo|printf)(?=[ \t])"""
    rf"""(?:[ \t]++|{_SINGLE}|{_LITERAL_DOUBLE}|\\.|[^\s'"`\\$#;&|<>()]|\$(?![({{'"])|{_PARAMETER}|(?<=\S)\#)*+"""
    r"""(?:>&2[ \t]*+)?(?=[\n;\#]|&&|\|\||\Z)"""
)
"""An ``echo`` or ``printf`` that runs nothing and writes to no file, pipe or command."""
_HEREDOC: Final = (
    rf"""{_STARTS}cat[ \t]*+<<(?P<tabs>-)?[ \t]*+(?P<quote>['"]?)(?P<end>\w++)(?P=quote)[ \t]*+(?:>&2[ \t]*+)?"""
    r"""(?:\n(?!(?(tabs)\t*+)(?P=end)(?:\n|\Z))(?:[^\n`$]|\$(?!\())*+)*+"""
    r"""\n(?(tabs)\t*+)(?P=end)(?=\n|\Z)"""
)
"""A heredoc that ``cat`` only prints, and that runs nothing."""
_TEXT: Final = re.compile(
    rf"""(?P<comment>{_COMMENT})|(?P<printed>{_PRINTED}|{_HEREDOC})"""
    rf"""|{_SINGLE}|{_DOUBLE}|{_SUBSTITUTION}|{_PARAMETER}|(?<=\s)\\\n|\\.\#*+|<<<(?!<)"""
    r"""|(?:['"`]|\$[('"{]|[<>]\(|<<|[()<>]\#).*+""",
    re.DOTALL,
)
"""A comment, printed text, or text to keep. The last part is quoting that is not certain, to the command's end."""
_RUNS_TEXT: Final = re.compile(
    r"(?<![\w.-])(?:(?:ba|da|z|k|a|fi|s)?sh|SHELL|eval|source|xargs|parallel)(?![\w-])"
    r"|(?:[})]|\b(?:done|fi|esac|exec))[ \t]*+(?:\|(?!\|)|>(?!&2))",
)
"""What can run text another command prints: a shell, or a group whose output goes to a pipe or a file."""
_CONTINUATION: Final = re.compile(r"(\\\\)|\\\n")

_WORD_PART: Final = re.compile(
    rf"""\\.|{_SINGLE}|{_DOUBLE}|{_SUBSTITUTION}|"(?:[^"\\]|\\.)*+"?""",
    re.DOTALL,
)
_SEPARATES: Final = re.compile(r"[\s;&|()`]")
_COMMAND_END: Final = re.compile(r"[;&|()`]")
_QUOTING: Final = re.compile(r"""["'\\]""")
_VERB: Final = r"(?:publish|upload)(?![\w-])"
_PUBLISH: Final = re.compile(
    r"(?<![\w.@-])(?:uv|poetry|hatch|flit|npm|pnpm|yarn|twine)(?=[ \t])"
    rf"(?:[ \t]++(?:-[^\s=]*+|workspace(?=[ \t]))(?:=\S*+|[ \t]++(?!-|(?:run|exec)(?!\S)|{_VERB})\S++)?+)*+"
    rf"(?P<verb>[ \t]++{_VERB})?+"
    r"|(?<![\w-])(?P<upload>publish-package-version)(?![\w-])",
)
"""A program that can publish, with its options, and the verb with which it publishes."""

_LITERAL: Final = r"""(?:[\w./-]++|\\?"[\w./-]*+\\?"|\\?'[\w./-]*+\\?')++(?:\\?["'])*+(?=[\s<>]|\Z)"""
_BACKTICKS: Final = r"`(?=[\w$])[^`\n]*+`"
_VALUE: Final = rf"""(?:{_LITERAL}|(?:{_SINGLE}|{_DOUBLE}|{_SUBSTITUTION}|{_BACKTICKS}|\\.|[^\s<>])++)"""
_GET_PARAMETERS: Final = re.compile(
    r"(?<![\w-])ssm(?=[ \t])(?:[ \t]++-[^\s=]*+(?:=\S*+|[ \t]++(?!-|ssm(?!\S)|get-parameter)\S++)?+)*+"
    r"[ \t]++get-parameters?\b"
    rf"""(?P<arguments>(?:(?<=[\s=])(?:{_SINGLE}|{_DOUBLE})|{_SUBSTITUTION}|{_BACKTICKS}"""
    r"""|[^\n;|&()`]|(?<=>)&)*+)""",
)
_NAMES: Final = re.compile(rf"--name(?P<several>s)?(?:=|[ \t]++)(?!-){_VALUE}(?(several)(?:[ \t]++(?!-){_VALUE})*+)")
_NAME: Final = re.compile(rf"(?<=[\s=])(?:(?P<literal>{_LITERAL})|{_VALUE})")
_PARAMETER_NAME: Final = re.compile(r"/[\w./-]+")


def _commands(plan: str) -> list[str]:
    """Split a plan into its planned commands, without comments and printed text, each on joined lines.

    Returns:
        The planned commands.

    """
    return [_CONTINUATION.sub(r"\1", _without_text(command)) for command in _PLANNED.split(plan)]


def _without_text(command: str) -> str:
    """Remove a planned command's comments, and what it only prints when it names nothing that runs text.

    Returns:
        The rest of the command.

    """
    removed: tuple[str, ...] = ("comment",) if _RUNS_TEXT.search(command) else ("comment", "printed")

    def kept(part: re.Match[str]) -> str:
        return "" if any(part[name] for name in removed) else part[0]

    return _TEXT.sub(kept, command)


def published_by(plan: str) -> str:
    """Find the first planned command that publishes a package.

    Each command is read twice: with its quotes removed, which shows a command inside them, and with each
    quoted phrase as one word, which shows an option's value as one.

    Returns:
        The command; empty when none does.

    """
    readings: list[str] = [
        _QUOTING.sub("", _COMMAND_END.sub("\n", reading))
        for command in _commands(plan)
        for reading in (command, _WORD_PART.sub(_as_word, command))
    ]
    found: list[str] = [
        publication[0]
        for reading in readings
        for publication in _PUBLISH.finditer(reading)
        if publication["verb"] or publication["upload"]
    ]
    return found[0] if found else ""


def _as_word(part: re.Match[str]) -> str:
    return "_" if _SEPARATES.search(part[0]) else part[0]


def parameters_read(plan: str) -> set[str]:
    """Find the SSM parameters planned commands read by their whole, literal names.

    Returns:
        The names. A name any part of which the shell fills in is not among them.

    """
    values: list[str] = [
        _QUOTING.sub("", value["literal"])
        for command in _commands(plan)
        for read in _GET_PARAMETERS.finditer(command)
        for names in _NAMES.finditer(read["arguments"])
        for value in _NAME.finditer(names[0])
        if value["literal"]
    ]
    return {name for name in values if _PARAMETER_NAME.fullmatch(name)}
