"""Finish the creation of a repository, in the elaboration lane only, once for each set of inputs.

The repository has one correction record (kind ``repository``). Its attempt is made here, whether
the span step, the first step of the repository's container or the record's own correction starts
it. A failed creation fails no step: the record says why, and allows another attempt after its
inputs change or the supervisor starts. The build lane reads whether a creation is unfinished
(:func:`unfinished`) and never creates.
"""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import TYPE_CHECKING, Final, NamedTuple

import yaml
from driver_surface_types import CONTROL_REPO_ENV
from matrix_contract import KIND_STACK, LOCK_DIRECTORY, LOCK_SUFFIX, SIDE_REPOSITORY, Entry, EntryId
from matrixstore import Matrix, matrix_path, read_matrix, update_matrix
from matrixtraverse import ATTR_APP, ATTR_REPOSITORY
from matrixwrite import put
from naming_command import NamingCommandError, check_repository
from typeguard import CollectionCheckStrategy, check_type, typechecked

from orchestrator.core import correction_owner, corrections
from orchestrator.core.agent_context import SessionSetupError
from orchestrator.core.handback import failure_for
from orchestrator.core.handback_contract import OTHER_CAUSE
from orchestrator.core.io import JsonValue, json_object
from orchestrator.core.models import StepError
from orchestrator.core.step_findings import record_for_run
from orchestrator.core.tool_locks import file_lock, seconds
from orchestrator.core.tools import Tools, env_path
from orchestrator.flows.correction_state import read_facts
from orchestrator.flows.elaboration_support import REPO_SCOPING_PHASE

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence

    from orchestrator.core.corrections import Attempt, Correction, Facts
    from orchestrator.core.journal_steps import StepRun

CREATION_STAGE: Final = "repo-creation"
CREATE_TIMEOUT_ENV: Final = "ATW_REPO_CREATE_TIMEOUT"
CREATE_TIMEOUT: Final = 3600.0
"""Seconds ``polyrepo create`` may take: its own environment setup alone may take 1800."""
CREATE_LOCK_PREFIX: Final = "repo-create-"
"""The lock file of a repository's creation, beside the matrix's lock, is this prefix and the name."""
PRESENT_WHERE: Final[tuple[str, ...]] = ("disk", "github", "manifest")
"""Where a repository that exists is present: its clone, GitHub and the manifest."""
CREATE_PROBLEMS: Final[tuple[str, ...]] = (
    "format_error",
    "environment_error",
    "checks_error",
    "beads_error",
    "gitnexus_error",
)
"""The steps of ``polyrepo create`` whose failure leaves the repository made (or adopted) for its first Task to fix."""
POLYREPO_CONFIG_ENV: Final = "POLYREPO_CONFIG"
POLYREPO_CONFIG: Final = Path(".polyrepo") / "config.yaml"
GITHUB_OWNER: Final = "github_owner"
"""The ``polyrepo`` tool's configuration file, the variable that names it, and its key of the GitHub organisation."""
EXCLUDE: Final = "exclude"
EXCLUDE_NAMES: Final = "names"
"""The configuration's keys of the repositories out of scope."""


class Made(NamedTuple):
    """A repository that exists in full."""

    path: str
    existed: bool
    problems: tuple[str, ...]
    """What failed after the repository was made."""


class Creation(NamedTuple):
    """What a repository's record says after :func:`create`."""

    record: Correction
    made: Made | None
    """The repository when this call found or made it; None when the attempt failed or none was allowed."""


def objects(value: object) -> list[dict[str, JsonValue]]:
    """Require a list of JSON objects.

    Args:
        value: The value.

    Returns:
        The same list.

    """
    return check_type(value, list[dict[str, JsonValue]], collection_check_strategy=CollectionCheckStrategy.ALL_ITEMS)


@typechecked(collection_check_strategy=CollectionCheckStrategy.ALL_ITEMS)
def inventory(tools: Tools, name: str | None = None) -> dict[str, JsonValue]:
    """Read the repository inventory and validate its row collection, without fetching any repository.

    Args:
        tools: The step's tools.
        name: The one repository to read (``polyrepo inventory --all --name``), wherever it is
            present; None reads every one on disk.

    Returns:
        The inventory object the ``polyrepo`` tool printed.

    """
    named: list[str] = ["--all", "--name", name] if name else []
    result = tools.polyrepo(["inventory", "--no-fetch", *named], stage=REPO_SCOPING_PHASE)
    value = json_object(json.loads(result.stdout))
    objects(value["repos"])
    return value


def inventory_row(tools: Tools, name: str) -> dict[str, JsonValue]:
    """Read one repository's inventory row now, wherever the repository is present.

    Args:
        tools: The step's tools.
        name: The repository.

    Returns:
        Its row; empty when it is nowhere.

    """
    rows: list[dict[str, JsonValue]] = objects(inventory(tools, name)["repos"])
    return next((row for row in rows if check_type(row["name"], str).casefold() == name.casefold()), {})


def unfinished(row: Mapping[str, JsonValue]) -> bool:
    """Tell from its inventory row whether only a creation can make a repository usable.

    Args:
        row: Its row (:func:`inventory_row`).

    Returns:
        True when its creation stopped part way, or it is neither cloned nor on GitHub. A missing
        manifest entry alone leaves it usable.

    """
    present: dict[str, JsonValue] = json_object(row.get("present") or {})
    return bool(row.get("create_unfinished")) or not (present.get("disk") or present.get("github"))


def existing_path(row: Mapping[str, JsonValue]) -> str | None:
    """Read the path of a repository that exists in full, from its inventory row.

    Args:
        row: Its row.

    Returns:
        Its path when it is cloned, on GitHub and in the manifest (:data:`PRESENT_WHERE`), its
        creation is finished and it has a commit; None otherwise.

    """
    present: dict[str, JsonValue] = json_object(row.get("present") or {})
    path: JsonValue = row.get("path")
    if not isinstance(path, str) or not path or row.get("create_unfinished") or not row.get("last_commit"):
        return None
    return path if all(present.get(place) for place in PRESENT_WHERE) else None


def _polyrepo_config() -> Path:
    """Find the ``polyrepo`` tool's configuration file the way the tool finds it.

    ``$POLYREPO_CONFIG`` first, then ``.polyrepo/config.yaml`` in the working directory or a
    folder above it, then in the control repository.

    Returns:
        The configuration file.

    Raises:
        SessionSetupError: No configuration file is found.

    """
    named: str = os.environ.get(POLYREPO_CONFIG_ENV, "").strip()
    here: Path = Path.cwd().resolve()
    candidates: list[Path] = [Path(named)] if named else []
    candidates.extend(folder / POLYREPO_CONFIG for folder in (here, *here.parents))
    candidates.append(env_path(CONTROL_REPO_ENV) / POLYREPO_CONFIG)
    found: Path | None = next((candidate for candidate in candidates if candidate.is_file()), None)
    if found is None:
        message: str = (
            f"no {POLYREPO_CONFIG} found (${POLYREPO_CONFIG_ENV}, the working directory or the control repository)"
        )
        raise SessionSetupError(message)
    return found


def _settings() -> dict[str, object]:
    """Read the ``polyrepo`` tool's configuration.

    Returns:
        Its top-level mapping; empty when it holds none.

    Raises:
        SessionSetupError: The configuration is not YAML.

    """
    config: Path = _polyrepo_config()
    try:
        settings: object = yaml.safe_load(config.read_text(encoding="utf-8"))
    except yaml.YAMLError as exc:
        message: str = f"{config} is not YAML: {exc}"
        raise SessionSetupError(message) from exc
    return check_type(settings, dict[str, object]) if isinstance(settings, dict) else {}


def github_organisation() -> str:
    """Read the GitHub organisation repositories are created in, as the ``polyrepo`` tool's configuration states it.

    Returns:
        The configuration's ``github_owner``.

    Raises:
        SessionSetupError: The configuration is not YAML, or states no ``github_owner``.

    """
    owner: object = _settings().get(GITHUB_OWNER)
    if not isinstance(owner, str) or not owner.strip():
        message: str = (
            f"{_polyrepo_config()} states no {GITHUB_OWNER}: the GitHub organisation repositories are created in"
        )
        raise SessionSetupError(message)
    return owner.strip()


def out_of_scope() -> frozenset[str]:
    """Name the repositories the ``polyrepo`` tool's configuration puts out of scope (``exclude.names``).

    Returns:
        Their names; no pipeline work is done in them. :class:`SessionSetupError` propagates when
        the configuration is not YAML.

    """
    exclude: object = _settings().get(EXCLUDE)
    names: object = exclude.get(EXCLUDE_NAMES) if isinstance(exclude, dict) else None
    return frozenset(name for name in names if isinstance(name, str)) if isinstance(names, list) else frozenset()


def _preflight(tools: Tools, owner: str) -> None:
    """Check that the GitHub CLI is signed in as an active member of the organisation.

    Raises:
        SessionSetupError: It is not: this machine is not set up to create a repository.

    """
    signed_in = tools.command(["gh", "auth", "status"], stage=CREATION_STAGE, check=False)
    if signed_in.exit:
        message: str = f"the GitHub CLI is not signed in on this machine: {signed_in.stderr.strip()}"
        raise SessionSetupError(message)
    membership = tools.command(
        ["gh", "api", f"user/memberships/orgs/{owner}", "--jq", ".state"],
        stage=CREATION_STAGE,
        check=False,
    )
    if membership.exit or membership.stdout.strip() != "active":
        state: str = membership.stdout.strip() or membership.stderr.strip()
        message = f"the signed-in GitHub account is not an active member of {owner}: {state}"
        raise SessionSetupError(message)


def _record_repository(stacks: Sequence[EntryId], created: str) -> None:
    """Record the repository that was created on each stack that named another.

    The fact is read from the repository that now exists, so it is stated from the repository
    side, which leaves each stack's own side, name and purpose as they are.
    """

    def change(matrix: Matrix) -> None:
        stack: EntryId
        for stack in stacks:
            put(matrix, KIND_STACK, SIDE_REPOSITORY, entry_id=stack, attributes={ATTR_REPOSITORY: created})

    update_matrix(matrix_path(None, os.environ), change)


def _create(name: str, tools: Tools, stacks: Sequence[EntryId], app: str) -> Made:
    """Create one repository with the ``polyrepo`` tool, in the app space its stacks name.

    The tool runs once, with no retry: a second attempt finds the repository it half made. Its
    success is judged from the JSON object it prints, not its exit status: the repository is made
    when the object names its absolute path, no ``error`` (the error of a step that stops before
    or at the push to GitHub) and no unfinished creation (``create_unfinished``). Another later
    step's failure (:data:`CREATE_PROBLEMS`) leaves the repository made and is kept in the outcome.

    Any other output is a failed creation, and the next attempt runs ``create`` again, which
    finishes what is left.

    Returns:
        The repository, with the problems of the steps after the push.

    Raises:
        StepError: The creation is not finished; its first evidence says why.

    """
    result = tools.polyrepo(
        ["create", name, "--space", app],
        stage=CREATION_STAGE,
        timeout=seconds(CREATE_TIMEOUT_ENV, CREATE_TIMEOUT),
        retry=False,
        check=False,
    )
    try:
        value = json_object(json.loads(result.stdout))
    except ValueError as error:
        printed: StepError = tools.failure(CREATION_STAGE, OTHER_CAUSE, result.to_json())
        raise StepError(CREATION_STAGE, OTHER_CAUSE, (result.stderr.strip(), *printed.evidence)) from error
    path = check_type(value.get("path"), str | None)
    if value.get("error") or value.get("create_unfinished") or not path or not Path(path).is_absolute():
        kept: StepError = tools.failure(CREATION_STAGE, OTHER_CAUSE, {**result.to_json(), "result": value})
        why: str = str(value.get("error") or f"polyrepo create did not finish {name}")
        raise StepError(CREATION_STAGE, OTHER_CAUSE, (why, *kept.evidence))
    created = check_type(value.get("repo"), str | None)
    if created and created != name:
        tools.portfolio(CREATION_STAGE, _record_repository, stacks, created)
    problems: tuple[str, ...] = tuple(f"{key}: {value[key]}" for key in CREATE_PROBLEMS if value.get(key))
    return Made(path, existed=False, problems=problems)


def _creation_lock(name: str) -> Path:
    """Name the lock file that one repository's creation holds, beside the matrix's lock.

    Returns:
        The lock file, named for the repository without case.

    """
    return matrix_path(None, os.environ).parent / LOCK_DIRECTORY / f"{CREATE_LOCK_PREFIX}{name.casefold()}{LOCK_SUFFIX}"


def _ensure(name: str, tools: Tools, entries: Sequence[Entry | None]) -> Made:
    """Use the repository when it exists in full, or create it.

    Any other repository is created, since ``polyrepo create`` completes one an earlier run made
    in part. It is created in the first app its stacks name.

    Returns:
        The repository.

    Raises:
        SessionSetupError: The naming command did not answer.
        StepError: The naming command refuses its name, its stacks name no app, or a step of its
            creation fails.

    """
    existing: str | None = existing_path(inventory_row(tools, name))
    if existing is not None:
        return Made(existing, existed=True, problems=())
    try:
        check = check_repository(name)
    except NamingCommandError as exc:
        raise SessionSetupError(str(exc)) from exc
    if not check.valid:
        refused: str = (
            f"The naming command refuses {name} ({check.problem}). Correct each stack's repository attribute "
            "to a name the naming command gives."
        )
        raise StepError(CREATION_STAGE, OTHER_CAUSE, (refused,))
    stacks: list[Entry] = [entry for entry in entries if entry is not None]
    apps: list[str] = [app for stack in stacks if isinstance(app := stack.attributes.get(ATTR_APP), str) and app]
    if not apps:
        raise StepError(CREATION_STAGE, OTHER_CAUSE, (f"no stack that names {name} has an app to create it in",))
    _preflight(tools, github_organisation())
    return _create(name, tools, [stack.id for stack in stacks], min(apps))


def record_unfinished(
    matrix: Matrix,
    journal: Path,
    epic: str,
    name: str,
    row: corrections.Waiting | None = None,
) -> Path | None:
    """Record that a repository's creation is unfinished, in its one record.

    Args:
        matrix: The matrix, whose stacks name the repository.
        journal: The step journal of the Epic or Task that needs it, which is the evidence.
        epic: The Epic that needs it.
        name: The repository.
        row: The Task that waits for it; None when the elaboration needs it.

    Returns:
        The record's file; None when no stack names the repository, so nothing can create it.

    """
    stacks: list[Entry] = [
        entry
        for entry in matrix.entries((KIND_STACK,))
        if str(entry.attributes.get(ATTR_REPOSITORY, "")).casefold() == name.casefold()
    ]
    if not stacks:
        return None
    need: corrections.RepositoryNeed = {
        "epic": epic,
        "repository": min(str(stack.attributes[ATTR_REPOSITORY]) for stack in stacks),
        "matrixIds": sorted(str(stack.id) for stack in stacks),
        "statement": f"The creation of {name} is unfinished, so nothing can be built in it",
        "evidence": [str(journal)],
    }
    return corrections.record_problem(journal.parents[1], corrections.unfinished_repository(need), row)


def create(tools: Tools, path: Path, epic: str) -> Creation:
    """Make the attempt a repository's record allows, under the lock of its creation.

    Every caller makes the whole attempt inside the lock, so no two run ``polyrepo create`` on
    the same inputs. The inventory is read again there, so a repository another Epic created
    meanwhile is used. A failure that clears with time, a stop and a setup failure finish no
    attempt: they propagate, and the next call goes on with it.

    Args:
        tools: The step's tools.
        path: The ``repository`` record's file.
        epic: The Epic that runs it, which names the correction's journal when it has none.

    Returns:
        The record, ``done`` or ``failed``, and the repository when this call found or made it.

    Raises:
        StepError: A failure that is not the creation's own.

    """
    key: str = str(json_object(corrections.read(path)["key"])["repository"])
    with file_lock(_creation_lock(key), seconds(CREATE_TIMEOUT_ENV, CREATE_TIMEOUT) * 2):
        facts: Facts = read_facts(tools, CREATION_STAGE)
        journal: Path = correction_owner.journal_file(path.parent.parent, path.stem, epic)
        attempt: Attempt | None = corrections.begin(path, facts, journal)
        record: Correction = corrections.read(path)
        if attempt is None:
            return Creation(record, None)
        try:
            made: Made = _ensure(
                key,
                tools,
                [facts.matrix.find(EntryId(name)) for name in record["need"]["matrixIds"]],
            )
        except StepError as exc:
            if failure_for(CREATION_STAGE, exc, agent_started=False)["classification"] != "item":
                raise
            return Creation(corrections.finish(path, "failed", str(exc)), None)
        detail: str = "; ".join([f"{key} is at {made.path}", *made.problems])
        result: corrections.Result = {
            "tasks": [],
            "stories": [],
            "edges": [],
            "moved": [],
            "files": [],
            "documents": [],
            "served": [],
        }
        return Creation(corrections.finish(path, "done", detail, result), made)


def attempt_for(run: StepRun, matrix: Matrix, name: str) -> Creation | None:
    """Make the attempt an Epic's elaboration step needs, and record a failed creation as a finding.

    Args:
        run: The Epic's step, which goes on whatever the creation came to.
        matrix: The matrix.
        name: The repository.

    Returns:
        What the record says now; None when no stack names the repository.

    """
    epic: str = str(run.bead)
    path: Path | None = record_unfinished(matrix, run.journal_path, epic, name)
    if path is None:
        return None
    creation: Creation = create(run.tools, path, epic)
    if creation.record["status"] == "failed":
        detail: str = " ".join(f"{path.stem}: {creation.record['attempts'][-1]['detail']}".split())
        record_for_run(run, epic, kind="correction-failed", detail=detail, evidence=(str(path),))
    return creation


def finish_if_unfinished(run: StepRun, name: str) -> None:
    """Make the creation attempt of a repository whose creation is unfinished, before it is specified.

    Args:
        run: The first step of the repository's container.
        name: The repository.

    """
    if unfinished(inventory_row(run.tools, name)):
        attempt_for(run, run.tools.portfolio_read(CREATION_STAGE, read_matrix, matrix_path(None, os.environ)), name)
