"""The rule that a Story has no dependencies, checked before any write that could add one.

Only Epics and Tasks have dependencies. A Story is the parent of its Tasks (`parent-child`) and
may carry links that order nothing (ASSOCIATIONS); it is never either end of any other edge.
`beadgraph.Writer` checks the edges and every `bd` command it writes, the `tracks` edges between
Epics included, and `beads-contract.py bd` (`atw-bd`) checks every command. Both check each form
that can add an edge: `dep add` (operands, flags and `--file`),
`dep <blocker> --blocks <blocked>`, `link`, `create`/`new` (`--deps`, `--waits-for`, `--graph`
and `--file`), `gate create --blocks`, `batch`, and `update --type story`. The forms whose edges
cannot be read from the command are refused (UNREADABLE). `bd` takes a bead by its full id or any
short form it can resolve, so the caller resolves each bead named with `bd`'s own lookup
(`full_ids`), and one it cannot resolve refuses the command.
"""

from __future__ import annotations

import json
import re
import shlex
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from pathlib import Path
from typing import Final

from typeguard import CollectionCheckStrategy, typechecked

#: The dependency types that order nothing, or name a bead's parent.
ASSOCIATIONS: Final[frozenset[str]] = frozenset({
    "parent-child",
    "discovered-from",
    "related",
    "relates-to",
    "supersedes",
    "duplicates",
    "caused-by",
    "validates",
})
BLOCKS: Final = "blocks"
STORY: Final = "story"
#: Every Story the tracker holds.
STORIES_QUERY: Final = "SELECT id FROM issues WHERE issue_type = 'story'"
#: The global `bd` options that take a value; the subcommand can follow one.
GLOBAL_VALUES: Final[frozenset[str]] = frozenset({"--actor", "--dolt-auto-commit", "--mem-profile"})
#: `bd` commands that write edges the command line does not state; a None verb is every verb.
UNREADABLE: Final[frozenset[tuple[str, str | None]]] = frozenset({
    ("import", None),
    ("cook", None),
    ("swarm", "create"),
    *(("mol", verb) for verb in ("bond", "fart", "pour", "wisp")),
    *(("protomolecule", verb) for verb in ("bond", "fart", "pour", "wisp")),
    *(
        (tracker, verb)
        for tracker in ("linear", "jira", "ado", "github", "gitlab", "notion")
        for verb in ("sync", "pull")
    ),
})
#: A SQL statement that only reads.
SQL_READ: Final = re.compile(r"^\s*(select|show|explain|describe)\b[^;]*;?\s*$", re.IGNORECASE)
#: The keys of a `bd create --graph` plan that hold edges.
PLAN_EDGES: Final[frozenset[str]] = frozenset({
    "edges",
    "deps",
    "dependencies",
    "depends_on",
    "blocks",
    "blocked_by",
    "waits_for",
})
#: A dependency section of a `bd create --file` document.
MARKDOWN_EDGES: Final = re.compile(r"^#+\s*(dep|block)", re.IGNORECASE | re.MULTILINE)
#: Every bead id the tracker holds.
IDS_QUERY: Final = "SELECT id FROM issues"
#: What starts a reference to another project, which is no bead.
EXTERNAL: Final = "external:"
#: The options of each command whose value is not a bead.
OTHER_VALUES: Final[dict[str, frozenset[str]]] = {
    "dep": frozenset({"-t", "--type", "--file"}),
    "link": frozenset({"-t", "--type"}),
    "close": frozenset({"-r", "--reason", "--reason-file", "--session"}),
    "done": frozenset({"-r", "--reason", "--reason-file", "--session"}),
    "todo": frozenset({"--reason"}),
    "update": frozenset({
        *("-a", "-d", "-e", "-p", "-s", "-t", "--acceptance", "--add-label", "--append-notes", "--assignee"),
        *("--await-id", "--body-file", "--defer", "--description", "--design", "--design-file", "--due"),
        *("--estimate", "--external-ref", "--if-assignee", "--if-status", "--metadata", "--notes", "--parent"),
        *("--priority", "--remove-label", "--session", "--set-labels", "--set-metadata", "--spec-id"),
        *("--status", "--title", "--type", "--unset-metadata"),
    }),
}
#: The options whose value is a bead, in the commands that add an edge or close a bead.
BEAD_OPTIONS: Final = ("-b", "--blocks", "--blocked-by", "--depends-on", "--of", "--with")
RULE: Final = "a Story has no dependencies: only Epics and Tasks do"
SEPARATELY: Final = "write its beads without their edges, then add each edge with `dep add`"


@dataclass(frozen=True)
class BdCommand:
    """One `bd` command: its words, and the text on its standard input."""

    args: tuple[str, ...]
    operands: tuple[str, ...]
    stdin: str

    def values(self, *names: str) -> list[str]:
        """List the values given to an option, as `--name value`, `--name=value` or `-nvalue`.

        Returns:
            The values, in order.

        """
        found: list[str] = [value for word, value in zip(self.args, (*self.args[1:], ""), strict=True) if word in names]
        found.extend(word.split("=", 1)[1] for word in self.args if word.split("=", 1)[0] in names and "=" in word)
        short: tuple[str, ...] = tuple(name for name in names if not name.startswith("--"))
        found.extend(
            word[2:]
            for word in self.args
            if word[:2] in short and not word.startswith("--") and len(word) > len("-t") and word[2] != "="
        )
        return found

    def beads(self) -> set[str]:
        """List the beads a command names, as it names them: its operands and BEAD_OPTIONS values.

        Returns:
            The names, a reference to another project left out.

        """
        others: frozenset[str] = OTHER_VALUES.get(self.operands[0], frozenset()) | GLOBAL_VALUES
        before: tuple[str, ...] = ("", *self.args[:-1])
        words: list[str] = [
            word
            for word, previous in zip(self.args, before, strict=True)
            if not word.startswith("-") and previous not in others
        ]
        verbs: int = 2 if self.operands[:2] in {("dep", "add"), ("todo", "done")} else 1
        return {word for word in (*words[verbs:], *self.values(*BEAD_OPTIONS)) if not word.startswith(EXTERNAL)}

    def text_of(self, named: str) -> str:
        """Read the file an option names, or the standard input for `-` or no file.

        Returns:
            Its text.

        """
        return self.stdin if named in {"", "-"} else Path(named).read_text(encoding="utf-8")


def parse_command(args: list[str], stdin: str) -> BdCommand:
    """Split a `bd` command's operands from its options.

    Returns:
        The command; its first operand is the subcommand.

    """
    before: tuple[str, ...] = ("", *args[:-1])
    operands: tuple[str, ...] = tuple(
        word
        for word, previous in zip(args, before, strict=True)
        if not word.startswith("-") and previous not in GLOBAL_VALUES
    )
    return BdCommand(tuple(args), operands, stdin)


@typechecked(collection_check_strategy=CollectionCheckStrategy.ALL_ITEMS)
def reads_stdin(args: list[str]) -> bool:
    """Whether a `bd` command reads its standard input.

    Args:
        args: Arguments after `bd`.

    Returns:
        True for `-`, `--stdin`, and a `batch` that names no file.

    """
    command: BdCommand = parse_command(args, "")
    batch: bool = command.operands[:1] == ("batch",) and not command.values("-f", "--file")
    return "-" in args or "--stdin" in args or any(word.endswith("=-") for word in args) or batch


def _ordering(kinds: Iterable[str]) -> bool:
    """Whether one of the given dependency types orders work; no type is `blocks`.

    Returns:
        True when one does.

    """
    named: list[str] = [kind.strip().lower() for kind in kinds]
    return any(kind not in ASSOCIATIONS for kind in named or [BLOCKS])


def _row_ids(line: str, kinds: list[str]) -> set[str]:
    """Read the ends of one `bd dep add --file` row when its edge orders work.

    Returns:
        The bead ids; empty for an association.

    Raises:
        TypeError: The row is not a JSON object.

    """
    row: object = json.loads(line)
    if not isinstance(row, dict):
        message: str = f"not an edge row: {line[:200]}"
        raise TypeError(message)
    own: object = row.get("type")
    if not _ordering([str(own)] if own else kinds):
        return set()
    return {str(row[key]) for key in ("from", "to", "issue_id", "depends_on_id") if row.get(key)}


def _dep_ids(command: BdCommand) -> set[str]:
    """Read the ends of the ordering edges a `dep` or `link` command adds.

    Returns:
        The bead ids; empty when it adds none.

    """
    verb: str = command.operands[1] if len(command.operands) > 1 else ""
    adds: bool = command.operands[0] == "link" or verb == "add" or bool(command.values("-b", "--blocks"))
    if not adds:
        return set()
    kinds: list[str] = command.values("-t", "--type")
    files: list[str] = command.values("--file")
    if files:
        lines: list[str] = [line for name in files for line in command.text_of(name).splitlines() if line.strip()]
        return {bead for line in lines for bead in _row_ids(line, kinds)}
    return command.beads() if _ordering(kinds) else set()


def _holds_edges(plan: object) -> bool:
    """Whether a `bd create --graph` plan states an edge anywhere.

    Returns:
        True when it does.

    """
    if isinstance(plan, list):
        return any(_holds_edges(item) for item in plan)
    if not isinstance(plan, dict):
        return False
    return any((key in PLAN_EDGES and bool(value)) or _holds_edges(value) for key, value in plan.items())


def _bulk_create(command: BdCommand) -> str:
    """Refuse a bulk `create` that states edges.

    Returns:
        Why it is refused, or "".

    """
    if any(_holds_edges(json.loads(command.text_of(name))) for name in command.values("--graph")):
        return f"a `create --graph` plan may not state edges; {SEPARATELY}"
    if any(MARKDOWN_EDGES.search(command.text_of(name)) for name in command.values("-f", "--file")):
        return f"a `create --file` document may not state dependencies; {SEPARATELY}"
    return ""


def _created_edges(command: BdCommand) -> list[str]:
    """List the ordering edges a `create` gives its new bead.

    Returns:
        Each `--deps` entry and `--waits-for` bead that orders work.

    """
    entries: list[str] = [entry.strip() for value in command.values("--deps") for entry in value.split(",")]
    ordering: list[str] = [
        entry for entry in entries if entry and _ordering([entry.split(":")[0]] if ":" in entry else [])
    ]
    return [*ordering, *command.values("--waits-for")]


def _batch_ids(command: BdCommand) -> set[str]:
    """Read the ends of the ordering edges a `batch` adds.

    Returns:
        The bead ids.

    """
    names: list[str] = command.values("-f", "--file") or [""]
    rows: list[list[str]] = [
        shlex.split(line, comments=True) for name in names for line in command.text_of(name).splitlines()
    ]
    return {bead for row in rows if row[:2] == ["dep", "add"] and _ordering(row[4:5]) for bead in row[2:4]}


def _makes_story(command: BdCommand) -> bool:
    return STORY in {kind.strip().lower() for kind in command.values("-t", "--type")}


def _refused_form(command: BdCommand) -> str:
    """Refuse a command whose edges cannot be read, or that gives a Story edges without naming one.

    Returns:
        Why it is refused, or "".

    """
    name: str = command.operands[0]
    verb: str | None = command.operands[1] if len(command.operands) > 1 else None
    if (name, None) in UNREADABLE or (name, verb) in UNREADABLE:
        return f"`bd {name}` can add edges the command does not state; {SEPARATELY}"
    if name == "sql" and not all(SQL_READ.match(query) for query in command.operands[1:]):
        return "`bd sql` may only read; change a bead with the command for it"
    if name == "update" and _makes_story(command):
        return "a bead is created as a Story, never changed into one, because it may have dependencies"
    if name not in {"create", "new"}:
        return ""
    if _makes_story(command) and _created_edges(command):
        return RULE
    return _bulk_create(command)


def _created_end(entry: str) -> str:
    """Read the bead, or the reference to another project, of one `--deps` entry or `--waits-for` value.

    Returns:
        The entry without its dependency type.

    """
    reference: int = entry.find(EXTERNAL)
    return entry[reference:] if reference >= 0 else entry.rsplit(":", 1)[-1]


def _named_ids(command: BdCommand) -> set[str]:
    """Read every bead a command would make an end of an ordering edge.

    Returns:
        The bead ids.

    """
    name: str = command.operands[0]
    if name in {"dep", "link"}:
        return _dep_ids(command)
    if name in {"create", "new"}:
        return {_created_end(entry) for entry in _created_edges(command)}
    if name == "gate":
        return set(command.values("--blocks"))
    return _batch_ids(command) if name == "batch" else set()


@typechecked(collection_check_strategy=CollectionCheckStrategy.ALL_ITEMS)
def full_ids(named: set[str], known: set[str], lookup: Callable[[str], str]) -> set[str]:
    """Give the full id of each bead a command names.

    Args:
        named: The beads as the command names them.
        known: Every full id of the tracker (IDS_QUERY).
        lookup: Returns the full id `bd` resolves a name to; it raises when `bd` resolves none.

    Returns:
        The full ids.

    """
    return {name if name in known else lookup(name) for name in named}


@typechecked(collection_check_strategy=CollectionCheckStrategy.ALL_ITEMS)
def refusal(args: list[str], stdin: str, stories: Callable[[set[str]], set[str]]) -> str:
    """Decide whether a `bd` command would give a Story a dependency.

    Args:
        args: Arguments after `bd`.
        stdin: The text on its standard input.
        stories: Returns which of the named beads are Stories, by their full ids; it raises when
            a name cannot be resolved.

    Returns:
        Why the command is refused, or "" when it may run.

    """
    command: BdCommand = parse_command(args, stdin)
    if not command.operands or "--help" in args or "-h" in args:
        return ""
    try:
        refused: str = _refused_form(command)
        named: set[str] = set() if refused else {bead for bead in _named_ids(command) if not bead.startswith(EXTERNAL)}
    except (OSError, ValueError, TypeError) as exc:
        return f"its edges cannot be read: {exc}"
    return refused or story_refusal(stories(named) if named else set())


@typechecked(collection_check_strategy=CollectionCheckStrategy.ALL_ITEMS)
def story_refusal(named: set[str]) -> str:
    """Say why edges that name Stories are refused.

    Args:
        named: The Stories the edges name.

    Returns:
        The reason, or "" when they name none.

    """
    return f"{RULE}; named here: {', '.join(sorted(named))}" if named else ""
