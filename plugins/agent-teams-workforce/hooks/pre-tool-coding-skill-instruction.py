"""PreToolUse hook: tell an agent about to edit code to load the coding skill for it.

Each file kind the table below names has a coding skill in the plugin: Python files
``python-coding``, web files ``web-coding``, shell scripts ``shell-coding``. A Python or web
file that is part of a CDK app also has ``cdk-coding``. A file is part of a CDK app when a
``cdk.json`` sits in its directory or a directory above it inside its repository, and the file
is under a ``cdk/`` or ``stacks/`` directory below that ``cdk.json`` or imports ``aws_cdk``,
``aws-cdk-lib`` or ``constructs``. An extensionless file is a shell script when its first line
is an sh, bash or zsh shebang.

Every coding skill goes with ``software-engineering``, which holds the language-neutral rules.
Whenever the hook tells an agent to load a coding skill, it also names ``software-engineering``
when the agent has not loaded it, so general-purpose and workflow agents get it too.

A skill counts as loaded when the acting agent is a plugin agent whose definition preloads it in
its ``skills:`` front matter, or when the acting agent's own transcript holds a successful Skill
tool call for it, or (in the main session) the slash command that loads it. Inside a subagent
the hook input's ``transcript_path`` is the parent session's transcript, so the subagent's own
transcript is found from ``agent_id`` in the session's ``subagents/`` folder (Workflow agents
sit in ``subagents/workflows/<run id>/``).

For each skill the edit's file needs and the agent has not loaded, the hook adds one
instruction to the agent's context through ``hookSpecificOutput.additionalContext``: load the
skill with the Skill tool now, re-check the edit this tool call made against it, and follow it for
every further edit of that kind. Claude Code places PreToolUse context next to the tool result,
so the agent reads the instruction after the edit has run.
It gives that instruction once per agent per skill: a skill whose instruction already appears
in a hook additional-context entry of the agent's transcript is not named again.

The hook never allows, denies or blocks anything: it emits no permission decision and always
exits 0, so the edit goes through the normal permission flow. When the hook input or a file it
reads cannot be read, it gives the instruction anyway, for every kind it can still tell, and
writes the problem to stderr.
"""

from __future__ import annotations

import json
import os
import re
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Final

PLUGIN_PREFIX: Final = "agent-teams-workforce:"
PLUGIN_ROOT_ENV: Final = "CLAUDE_PLUGIN_ROOT"
EDIT_TOOLS: Final = frozenset({"Edit", "Write", "MultiEdit", "NotebookEdit"})
PATH_KEYS: Final = ("file_path", "notebook_path")
NEW_TEXT_KEYS: Final = ("content", "new_string", "new_source")
CONTEXT_ATTACHMENT_TYPE: Final = "hook_additional_context"
TRANSCRIPT_MARKERS: Final = ('"Skill"', "tool_result", "command-name", CONTEXT_ATTACHMENT_TYPE)
HOOK_EVENT_NAME: Final = "PreToolUse"
MAX_ASCENT: Final = 40
CDK_MARKER: Final = "cdk.json"
CDK_DIRECTORIES: Final = frozenset({"cdk", "stacks"})
REPOSITORY_MARKER: Final = ".git"
SHEBANG_PATTERN: Final = re.compile(r"^#!\s*\S*/(?:env\s+(?:-\S+\s+)*)?(?:sh|bash|zsh)(?:\s|$)")
CDK_IMPORT_PATTERN: Final = re.compile(
    r"^\s*(?:from|import)\s+(?:aws_cdk|constructs)\b"
    r"|(?:\bfrom|\bimport|\brequire\()\s*['\"](?:aws-cdk-lib|constructs)(?:/[^'\"]*)?['\"]",
    re.MULTILINE,
)
COMMAND_NAME_PATTERN: Final = re.compile(r"<command-name>/?([\w:.-]+)</command-name>")
FRONT_MATTER_FENCE: Final = "---"
SKILLS_KEY: Final = "skills:"
BLOCK_ITEM_PREFIX: Final = "- "


@dataclass(frozen=True)
class CodeKind:
    """A kind of code file and the coding skill an agent loads before editing one."""

    label: str
    skill: str


PYTHON: Final = CodeKind("Python", "python-coding")
WEB: Final = CodeKind("web", "web-coding")
SHELL: Final = CodeKind("shell", "shell-coding")
CDK: Final = CodeKind("CDK", "cdk-coding")
ENGINEERING: Final = CodeKind("any", "software-engineering")
KIND_BY_SUFFIX: Final[dict[str, CodeKind]] = {
    ".py": PYTHON,
    **dict.fromkeys(
        (".ts", ".tsx", ".mts", ".cts", ".js", ".jsx", ".mjs", ".cjs", ".html", ".htm", ".css", ".scss"),
        WEB,
    ),
    **dict.fromkeys((".sh", ".bash", ".zsh"), SHELL),
}
CDK_LANGUAGES: Final = frozenset({PYTHON, WEB})
ALL_KINDS: Final = (PYTHON, WEB, SHELL, CDK, ENGINEERING)
UNREADABLE_INPUT_INSTRUCTION: Final = (
    "The coding-skill hook could not read this edit's hook input. Before editing code, load its coding skill "
    f"with the Skill tool and follow it: {PLUGIN_PREFIX}python-coding for Python, {PLUGIN_PREFIX}web-coding for "
    f"web files, {PLUGIN_PREFIX}shell-coding for shell scripts, and {PLUGIN_PREFIX}cdk-coding as well for a file "
    f"of a CDK app; with any of them, load {PLUGIN_PREFIX}software-engineering too."
)


class HookInputError(Exception):
    """The hook cannot read its input or a file it needs, so it instructs on what it still knows."""


@dataclass(frozen=True)
class HookEvent:
    """The fields of a PreToolUse hook input this hook reads."""

    tool_name: str
    tool_input: dict[str, object]
    transcript_path: str
    agent_id: str
    agent_type: str


def text_field(payload: dict[str, object], key: str) -> str:
    """Read a string field of the hook input.

    Args:
        payload: The parsed hook input.
        key: The field name.

    Returns:
        The field's value, or '' when the field is absent.

    Raises:
        HookInputError: If the field is present and not a string.

    """
    value: object = payload.get(key, "")
    if not isinstance(value, str):
        message: str = f"hook input field {key!r} is not a string"
        raise HookInputError(message)
    return value


def parse_event(raw_input: str) -> HookEvent:
    """Parse the hook input.

    Args:
        raw_input: The hook input as read from stdin.

    Returns:
        The fields of the input this hook reads.

    Raises:
        HookInputError: If the input is not a JSON object with the expected field types.

    """
    try:
        payload: object = json.loads(raw_input)
    except json.JSONDecodeError as error:
        message: str = f"hook input is not JSON ({error})"
        raise HookInputError(message) from error
    if not isinstance(payload, dict):
        message = "hook input is not a JSON object"
        raise HookInputError(message)
    tool_input: object = payload.get("tool_input", {})
    if not isinstance(tool_input, dict):
        message = "hook input field 'tool_input' is not an object"
        raise HookInputError(message)
    return HookEvent(
        tool_name=text_field(payload, "tool_name"),
        tool_input=tool_input,
        transcript_path=text_field(payload, "transcript_path"),
        agent_id=text_field(payload, "agent_id"),
        agent_type=text_field(payload, "agent_type"),
    )


def target_path(tool_input: dict[str, object]) -> Path | None:
    """Find the file an edit targets.

    Args:
        tool_input: The edit tool's input.

    Returns:
        The target file, or None when the input names none.

    """
    named_paths: list[str] = [value for key in PATH_KEYS if isinstance(value := tool_input.get(key), str) and value]
    if not named_paths:
        return None
    return Path(named_paths[0]).expanduser()


def new_text(tool_input: dict[str, object]) -> str:
    """Collect the text an edit writes.

    Args:
        tool_input: The edit tool's input.

    Returns:
        Write content, Edit and MultiEdit new strings and a notebook cell's source, joined.

    """
    direct_texts: list[str] = [value for key in NEW_TEXT_KEYS if isinstance(value := tool_input.get(key), str)]
    edits: object = tool_input.get("edits", [])
    edit_texts: list[str] = [
        value
        for edit in (edits if isinstance(edits, list) else [])
        if isinstance(edit, dict) and isinstance(value := edit.get("new_string"), str)
    ]
    return "\n".join(direct_texts + edit_texts)


def existing_text(file_path: Path) -> str:
    """Read the current text of a file.

    Args:
        file_path: The file.

    Returns:
        The file's text, or '' when the file does not exist yet.

    Raises:
        HookInputError: If the file exists and cannot be read.

    """
    if not file_path.is_file():
        return ""
    try:
        return file_path.read_text(encoding="utf-8", errors="replace")
    except OSError as error:
        message: str = f"cannot read {file_path} to classify it ({error})"
        raise HookInputError(message) from error


def is_shell_script(file_path: Path, tool_name: str, tool_input: dict[str, object]) -> bool:
    """Decide whether an extensionless file is a shell script.

    Args:
        file_path: The file.
        tool_name: The edit tool.
        tool_input: The edit tool's input.

    Returns:
        True when the written content, or else the file's current text, starts with an sh, bash
        or zsh shebang.

    """
    written: object = tool_input.get("content")
    if tool_name == "Write" and isinstance(written, str):
        return bool(SHEBANG_PATTERN.match(written))
    return bool(SHEBANG_PATTERN.match(existing_text(file_path)))


def language_kind(file_path: Path, tool_name: str, tool_input: dict[str, object]) -> CodeKind | None:
    """Classify a file by the language it holds.

    Args:
        file_path: The file.
        tool_name: The edit tool.
        tool_input: The edit tool's input.

    Returns:
        The file's kind, or None when the table names no kind for it.

    """
    kind: CodeKind | None = KIND_BY_SUFFIX.get(file_path.suffix.lower())
    if kind is not None or file_path.suffix:
        return kind
    if is_shell_script(file_path, tool_name, tool_input):
        return SHELL
    return None


def cdk_app_root(file_path: Path) -> Path | None:
    """Find the CDK app a file belongs to.

    Args:
        file_path: The file, as an absolute path.

    Returns:
        The nearest directory at or above the file that holds cdk.json, searching no higher than
        the repository root; None when there is none.

    """
    for directory in list(file_path.parents)[:MAX_ASCENT]:
        if (directory / CDK_MARKER).is_file():
            return directory
        if (directory / REPOSITORY_MARKER).exists():
            return None
    return None


def is_cdk_code(file_path: Path, tool_input: dict[str, object]) -> bool:
    """Decide whether a file is part of a CDK app.

    Args:
        file_path: The file, as an absolute path.
        tool_input: The edit tool's input.

    Returns:
        True when a cdk.json sits at or above the file and the file is under a cdk/ or stacks/
        directory below it, or its current or written text imports CDK.

    """
    app_root: Path | None = cdk_app_root(file_path)
    if app_root is None:
        return False
    if CDK_DIRECTORIES.intersection(file_path.relative_to(app_root).parts[:-1]):
        return True
    file_text: str = f"{existing_text(file_path)}\n{new_text(tool_input)}"
    return bool(CDK_IMPORT_PATTERN.search(file_text))


def required_kinds(event: HookEvent, file_path: Path) -> list[CodeKind]:
    """List the kinds of code an edit writes.

    Args:
        event: The hook input.
        file_path: The file the edit targets.

    Returns:
        Each kind whose coding skill the edit needs, software-engineering last; empty for a file
        of no kind.

    """
    kind: CodeKind | None = language_kind(file_path, event.tool_name, event.tool_input)
    if kind is None:
        return []
    if kind in CDK_LANGUAGES and is_cdk_code(file_path.absolute(), event.tool_input):
        return [kind, CDK, ENGINEERING]
    return [kind, ENGINEERING]


def bare_skill_name(skill_name: str) -> str:
    """Normalise a skill name.

    Args:
        skill_name: A skill name, with or without the plugin prefix or quotes.

    Returns:
        The name without quotes, surrounding space or the plugin prefix.

    """
    return skill_name.strip().strip("'\"").removeprefix(PLUGIN_PREFIX)


def plugin_root() -> Path:
    """Locate the plugin.

    Returns:
        CLAUDE_PLUGIN_ROOT when it is set, else the parent of this hook's folder.

    """
    configured_root: str = os.environ.get(PLUGIN_ROOT_ENV, "")
    if configured_root:
        return Path(configured_root)
    return Path(__file__).resolve().parents[1]


def front_matter_lines(definition_text: str) -> list[str]:
    """Extract the front matter of an agent definition.

    Args:
        definition_text: The definition's text.

    Returns:
        The lines between the opening and closing fences; empty when there is no front matter.

    """
    lines: list[str] = definition_text.splitlines()
    if not lines or lines[0].strip() != FRONT_MATTER_FENCE:
        return []
    closing_index: int = next(
        (index for index, line in enumerate(lines[1:], start=1) if line.strip() == FRONT_MATTER_FENCE),
        len(lines),
    )
    return lines[1:closing_index]


def block_list_items(lines: list[str]) -> list[str]:
    """Read the items of a YAML block list.

    Args:
        lines: The lines after the list's key.

    Returns:
        The item values up to the first line that is not a list item.

    """
    item_lines: list[str] = []
    for line in lines:
        if not line.lstrip().startswith(BLOCK_ITEM_PREFIX):
            break
        item_lines.append(line.lstrip().removeprefix(BLOCK_ITEM_PREFIX))
    return item_lines


def front_matter_skills(definition_text: str) -> set[str]:
    """Read the skills an agent definition preloads.

    Args:
        definition_text: The definition's text.

    Returns:
        The bare names in the front matter's skills list, in flow or block form.

    """
    lines: list[str] = front_matter_lines(definition_text)
    start: int | None = next((index for index, line in enumerate(lines) if line.startswith(SKILLS_KEY)), None)
    if start is None:
        return set()
    inline_value: str = lines[start].removeprefix(SKILLS_KEY).strip()
    if not inline_value:
        return {bare_skill_name(name) for name in block_list_items(lines[start + 1 :])}
    listed_names: list[str] = inline_value.strip("[]").split(",")
    return {bare_skill_name(name) for name in listed_names if name.strip()}


def preloaded_skills(agent_type: str) -> set[str]:
    """Read the skills the acting plugin agent preloads.

    Args:
        agent_type: The hook input's agent_type, with or without the plugin prefix.

    Returns:
        The bare skill names its plugin definition preloads; empty for any other agent.

    Raises:
        HookInputError: If the plugin agent's definition exists and cannot be read.

    """
    if not agent_type:
        return set()
    definition_path: Path = plugin_root() / "agents" / f"{bare_skill_name(agent_type)}.md"
    if not definition_path.is_file():
        return set()
    try:
        return front_matter_skills(definition_path.read_text(encoding="utf-8"))
    except OSError as error:
        message: str = f"cannot read the agent definition {definition_path} ({error})"
        raise HookInputError(message) from error


def subagent_transcript(session_transcript: Path, agent_id: str) -> Path:
    """Locate a subagent's own transcript from its agent_id.

    Args:
        session_transcript: The transcript_path of the hook input.
        agent_id: The subagent's id.

    Returns:
        The subagent's transcript: session_transcript itself when it already is that file,
        else agent-<id>.jsonl in the session's subagents/ folder or a Workflow run folder in it.

    Raises:
        HookInputError: If no transcript of that subagent exists.

    """
    file_name: str = f"agent-{agent_id}.jsonl"
    if session_transcript.name == file_name:
        return session_transcript
    subagents_dir: Path = session_transcript.with_suffix("") / "subagents"
    direct_path: Path = subagents_dir / file_name
    if direct_path.is_file():
        return direct_path
    found_paths: list[Path] = sorted(subagents_dir.glob(f"workflows/*/{file_name}")) or sorted(
        subagents_dir.rglob(file_name),
    )
    if not found_paths:
        message: str = f"cannot find the transcript of subagent {agent_id} under {subagents_dir}"
        raise HookInputError(message)
    return found_paths[0]


def acting_transcript(event: HookEvent) -> Path:
    """Locate the transcript of the agent making the edit.

    Args:
        event: The hook input.

    Returns:
        The subagent's own transcript inside a subagent, else the session transcript.

    Raises:
        HookInputError: If the hook input names no transcript or the agent's transcript is missing.

    """
    if not event.transcript_path:
        message: str = "hook input has no transcript_path"
        raise HookInputError(message)
    session_transcript: Path = Path(event.transcript_path).expanduser()
    if event.agent_id:
        return subagent_transcript(session_transcript, event.agent_id)
    if not session_transcript.is_file():
        message = f"the session transcript {session_transcript} does not exist"
        raise HookInputError(message)
    return session_transcript


def parsed_entry(line: str) -> dict[str, object]:
    """Parse one transcript line.

    Args:
        line: A line of a JSONL transcript.

    Returns:
        The line's JSON object, or an empty object when the line is not one.

    """
    try:
        entry: object = json.loads(line)
    except json.JSONDecodeError:
        return {}
    return entry if isinstance(entry, dict) else {}


def message_content(entry: dict[str, object]) -> object:
    """Read the content of a transcript entry's message.

    Args:
        entry: A transcript entry.

    Returns:
        The message content, or None when the entry has no message.

    """
    message: object = entry.get("message")
    return message.get("content") if isinstance(message, dict) else None


def content_blocks(entry: dict[str, object]) -> list[dict[str, object]]:
    """Read the content blocks of a transcript entry's message.

    Args:
        entry: A transcript entry.

    Returns:
        The blocks that are JSON objects; empty when the content is not a list.

    """
    content: object = message_content(entry)
    return [block for block in (content if isinstance(content, list) else []) if isinstance(block, dict)]


def skill_calls(entry: dict[str, object]) -> dict[str, str]:
    """Read the Skill tool calls of an assistant entry.

    Args:
        entry: A transcript entry.

    Returns:
        The bare skill name of each Skill call, by tool use id.

    """
    if entry.get("type") != "assistant":
        return {}
    return {
        str(block.get("id")): bare_skill_name(skill)
        for block in content_blocks(entry)
        if block.get("type") == "tool_use"
        and block.get("name") == "Skill"
        and isinstance(tool_input := block.get("input"), dict)
        and isinstance(skill := tool_input.get("skill"), str)
    }


def succeeded_ids(entry: dict[str, object]) -> set[str]:
    """Read the tool results of an entry that are not errors.

    Args:
        entry: A transcript entry.

    Returns:
        The tool use ids whose results the entry holds without an error flag.

    """
    return {
        str(block.get("tool_use_id"))
        for block in content_blocks(entry)
        if block.get("type") == "tool_result" and block.get("is_error") is not True
    }


def slash_command_skills(entry: dict[str, object]) -> set[str]:
    """Read the skill a slash command typed into the session loads.

    Args:
        entry: A transcript entry.

    Returns:
        The bare command names of a typed user prompt; empty for any other entry.

    """
    content: object = message_content(entry)
    if entry.get("type") != "user" or not isinstance(content, str):
        return set()
    return {bare_skill_name(name) for name in COMMAND_NAME_PATTERN.findall(content)}


@dataclass(frozen=True)
class TranscriptHistory:
    """What an agent's transcript shows about its coding skills."""

    loaded: frozenset[str]
    instructed: frozenset[str]


def hook_contexts(entry: dict[str, object]) -> list[str]:
    """Read the hook context an entry added to the agent's conversation.

    Args:
        entry: A transcript entry.

    Returns:
        The texts of a hook additional-context attachment; empty for any other entry.

    """
    attachment: object = entry.get("attachment")
    if not isinstance(attachment, dict) or attachment.get("type") != CONTEXT_ATTACHMENT_TYPE:
        return []
    content: object = attachment.get("content")
    return [text for text in (content if isinstance(content, list) else []) if isinstance(text, str)]


def instruction_lead(skill: str) -> str:
    """Write the sentence that opens the instruction for one skill.

    The same sentence marks, in a transcript, that the instruction was already given.

    Args:
        skill: The bare skill name.

    Returns:
        The instruction's opening sentence.

    """
    return f"Load {PLUGIN_PREFIX}{skill} with the Skill tool now"


def transcript_history(transcript: Path) -> TranscriptHistory:
    """Read the skills a transcript shows loaded and the skills this hook already instructed.

    Args:
        transcript: The acting agent's transcript.

    Returns:
        The bare names loaded by a Skill call that succeeded or by a typed slash command, and the
        bare names whose instruction the transcript already holds.

    Raises:
        HookInputError: If the transcript cannot be read.

    """
    try:
        transcript_lines: list[str] = transcript.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError as error:
        message: str = f"cannot read the transcript {transcript} ({error})"
        raise HookInputError(message) from error
    entries: list[dict[str, object]] = [
        parsed_entry(line) for line in transcript_lines if any(marker in line for marker in TRANSCRIPT_MARKERS)
    ]
    given_context: str = "\n".join(text for entry in entries for text in hook_contexts(entry))
    calls: dict[str, str] = {call_id: skill for entry in entries for call_id, skill in skill_calls(entry).items()}
    finished_ids: set[str] = {call_id for entry in entries for call_id in succeeded_ids(entry)}
    called_skills: set[str] = {skill for call_id, skill in calls.items() if call_id in finished_ids}
    instructed: frozenset[str] = frozenset(
        kind.skill for kind in ALL_KINDS if instruction_lead(kind.skill) in given_context
    )
    return TranscriptHistory(
        loaded=frozenset(called_skills.union(*(slash_command_skills(entry) for entry in entries))),
        instructed=instructed,
    )


def kind_instruction(kind: CodeKind) -> str:
    """Write the instruction for one skill the agent has not loaded.

    Args:
        kind: The kind whose skill the agent is told to load.

    Returns:
        The instruction.

    """
    if kind is ENGINEERING:
        return (
            f"The {PLUGIN_PREFIX}{kind.skill} skill, which holds the rules every coding skill goes with, is not "
            f"loaded in this agent. {instruction_lead(kind.skill)}, re-check the edit this tool call made against "
            "it, and follow it for every further edit of code."
        )
    return (
        f"This edit writes {kind.label} code and the {PLUGIN_PREFIX}{kind.skill} skill is not loaded in this agent. "
        f"{instruction_lead(kind.skill)}, re-check the edit this tool call made against it, and follow it for this "
        f"file and every further edit of {kind.label} code."
    )


def instruction_message(kinds: list[CodeKind]) -> str:
    """Write the instruction for the skills an edit needs and the agent has not loaded.

    Args:
        kinds: The kinds whose skills the agent is told to load.

    Returns:
        One instruction per skill.

    """
    return " ".join(kind_instruction(kind) for kind in kinds)


def edited_file(event: HookEvent) -> Path | None:
    """Find the file an edit tool call targets.

    Args:
        event: The hook input.

    Returns:
        The target file, or None when the call is not an edit or names no file.

    """
    if event.tool_name not in EDIT_TOOLS:
        return None
    return target_path(event.tool_input)


def suffix_kinds(event: HookEvent) -> list[CodeKind]:
    """Classify an edit's file by its suffix alone, reading no file.

    Args:
        event: The hook input.

    Returns:
        The kind the suffix table names for the file, then software-engineering; empty for any
        other file or call.

    """
    file_path: Path | None = edited_file(event)
    kind: CodeKind | None = None if file_path is None else KIND_BY_SUFFIX.get(file_path.suffix.lower())
    return [] if kind is None else [kind, ENGINEERING]


def unpreloaded_kinds(event: HookEvent) -> list[CodeKind]:
    """List the kinds of code an edit writes whose skill the agent's definition does not preload.

    Args:
        event: The hook input.

    Returns:
        Each such kind; empty for a call that is not an edit or a file of no kind.

    """
    file_path: Path | None = edited_file(event)
    if file_path is None:
        return []
    preloaded: set[str] = preloaded_skills(event.agent_type)
    return [kind for kind in required_kinds(event, file_path) if kind.skill not in preloaded]


def uninstructed_kinds(event: HookEvent, kinds: list[CodeKind]) -> list[CodeKind]:
    """Drop the kinds whose skill the agent loaded or whose instruction it already received.

    Args:
        event: The hook input.
        kinds: The kinds the edit needs and the agent's definition does not preload.

    Returns:
        The kinds still to instruct.

    """
    history: TranscriptHistory = transcript_history(acting_transcript(event))
    return [kind for kind in kinds if kind.skill not in history.loaded and kind.skill not in history.instructed]


def report_problem(error: HookInputError) -> None:
    """Write a problem the hook met to stderr.

    Args:
        error: The problem.

    """
    sys.stderr.write(f"coding-skill instruction hook: {error}; the instruction is given without this check.\n")


def kinds_to_instruct(event: HookEvent) -> list[CodeKind]:
    """Decide which coding skills to tell the acting agent to load.

    Args:
        event: The hook input.

    Returns:
        The kinds to instruct, software-engineering only alongside a coding skill; on a read
        problem, every kind the hook can still tell.

    """
    try:
        kinds: list[CodeKind] = unpreloaded_kinds(event)
    except HookInputError as error:
        report_problem(error)
        return suffix_kinds(event)
    try:
        kinds = uninstructed_kinds(event, kinds) if kinds else []
    except HookInputError as error:
        report_problem(error)
    return kinds if any(kind is not ENGINEERING for kind in kinds) else []


def write_context(context: str) -> None:
    """Print the hook output that adds context to the acting agent's conversation.

    Args:
        context: The text to add.

    """
    output: dict[str, dict[str, str]] = {
        "hookSpecificOutput": {"hookEventName": HOOK_EVENT_NAME, "additionalContext": context},
    }
    sys.stdout.write(json.dumps(output))


def main() -> int:
    """Run the hook on the hook input from stdin.

    Returns:
        Always 0: the hook only adds context and never decides on the edit.

    """
    try:
        event: HookEvent = parse_event(sys.stdin.read())
    except HookInputError as error:
        report_problem(error)
        write_context(UNREADABLE_INPUT_INSTRUCTION)
        return 0
    kinds: list[CodeKind] = kinds_to_instruct(event)
    if kinds:
        write_context(instruction_message(kinds))
    return 0


if __name__ == "__main__":
    sys.exit(main())
