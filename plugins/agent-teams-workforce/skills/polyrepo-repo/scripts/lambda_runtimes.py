"""The AWS Lambda managed runtimes, read from the AWS documentation, sorted into the six runtime families.

AWS has no API that lists the managed runtimes (Lambda `ListRuntimes` lists only an account's
customer-managed ones), so the two documentation pages are the source: "Lambda Event Function
runtimes" (the supported and OS-only tables, and the "New runtime releases" list) and "Runtime
deprecation" (the deprecated table). A runtime is a preview when the page names it so; otherwise a
runtime in the supported tables is generally available. A table whose columns changed, a supported
identifier that matches no family, or a page that cannot be read stops the run: nothing is guessed.

`select_runtime` then picks each family's `selected` runtime from the names the selected
`aws-cdk-lib` has constants for. This module only reads and computes; `versions_resolve.py` writes.
"""

from __future__ import annotations

import dataclasses
import datetime as dt
import html
import json
import re
import subprocess  # ruff: ignore[suspicious-subprocess-import] - runs a fixed python argv, no shell
import urllib.request
from html.parser import HTMLParser
from typing import TYPE_CHECKING, Final, override

from versions_spec import LambdaRuntimeFamily

if TYPE_CHECKING:
    from collections.abc import Iterable, Mapping, Sequence
    from pathlib import Path

RUNTIMES_URL: Final = "https://docs.aws.amazon.com/lambda/latest/dg/lambda-runtimes.html"
DEPRECATION_URL: Final = "https://docs.aws.amazon.com/lambda/latest/dg/runtime-support-policy.html"
FETCH_TIMEOUT: Final = 60
USER_AGENT: Final = "polyrepo-versions-resolve"
TABLE_COLUMNS: Final = (
    "Name",
    "Identifier",
    "Operating system",
    "Deprecation date",
    "Block function create",
    "Block function update",
)
DATE_FORMAT: Final = "%b %d, %Y"
NOT_APPLICABLE: Final = "N/A"
CONTAINER_ONLY: Final = "container only"
PREVIEW_PATTERN: Final = re.compile(r"\bpreview\b", re.IGNORECASE)
PREVIEW_WINDOW: Final = 200
UPCOMING_SECTION: Final = re.compile(r'id="runtimes-future".*?(?=<h2)', re.DOTALL)
UPCOMING_ITEM: Final = re.compile(r"<li[^>]*>(.*?)</li>", re.DOTALL)
UPCOMING_TEXT: Final = re.compile(r"^(?P<name>.+?)\s+-\s+(?P<month>[A-Z][a-z]+ \d{4})$")
TAG: Final = re.compile(r"<[^>]+>")
SPACES: Final = re.compile(r"\s+")
NUMBERS: Final = re.compile(r"\d+")
FAMILY_PREFIXES: Final[tuple[tuple[str, LambdaRuntimeFamily], ...]] = (
    ("python", LambdaRuntimeFamily.PYTHON),
    ("nodejs", LambdaRuntimeFamily.NODEJS),
    ("java", LambdaRuntimeFamily.JAVA),
    ("dotnet", LambdaRuntimeFamily.DOTNET),
    ("ruby", LambdaRuntimeFamily.RUBY),
    ("provided", LambdaRuntimeFamily.OS_ONLY),
)
UPCOMING_NAMES: Final[tuple[tuple[str, LambdaRuntimeFamily], ...]] = (
    ("Python", LambdaRuntimeFamily.PYTHON),
    ("Node.js", LambdaRuntimeFamily.NODEJS),
    ("Java", LambdaRuntimeFamily.JAVA),
    (".NET", LambdaRuntimeFamily.DOTNET),
    ("Ruby", LambdaRuntimeFamily.RUBY),
    ("OS-only", LambdaRuntimeFamily.OS_ONLY),
)
OS_RANK: Final[Mapping[str, int]] = {"al2023": 2, "al2": 1}


class LambdaRuntimesError(RuntimeError):
    """A runtime page could not be read, or its contents are not what the resolver knows how to read."""


@dataclasses.dataclass(frozen=True)
class Runtime:
    """One row of a runtime table."""

    identifier: str
    name: str
    deprecation: str
    block_create: str
    block_update: str
    preview: bool
    container_only: bool


@dataclasses.dataclass(frozen=True)
class FamilyRuntimes:
    """What the AWS pages say about one runtime family."""

    family: LambdaRuntimeFamily
    supported: tuple[Runtime, ...]
    ga: str
    preview: tuple[str, ...]
    deprecated: tuple[str, ...]
    upcoming: tuple[tuple[str, str], ...]


class _TableParser(HTMLParser):
    """Collect every table on a page as rows of cell texts."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.tables: list[list[list[str]]] = []
        self._cell: list[str] | None = None
        self._row: list[str] | None = None

    @override
    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag == "table":
            self.tables.append([])
        elif tag == "tr":
            self._row = []
        elif tag in {"td", "th"}:
            self._cell = []

    @override
    def handle_endtag(self, tag: str) -> None:
        if tag in {"td", "th"} and self._cell is not None and self._row is not None:
            self._row.append(SPACES.sub(" ", "".join(self._cell)).strip())
            self._cell = None
        elif tag == "tr" and self._row is not None and self.tables:
            self.tables[-1].append(self._row)
            self._row = None

    @override
    def handle_data(self, data: str) -> None:
        if self._cell is not None:
            self._cell.append(data)


def fetch(url: str) -> str:
    """Read one documentation page.

    Returns:
        The page's HTML.

    Raises:
        LambdaRuntimesError: when the page cannot be read.

    """
    request = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})  # ruff: ignore[suspicious-url-open-usage] - fixed https URL
    try:
        with urllib.request.urlopen(request, timeout=FETCH_TIMEOUT) as response:  # ruff: ignore[suspicious-url-open-usage] - fixed https URL
            body: bytes = response.read()
    except OSError as exc:
        msg = f"cannot read {url}: {exc}"
        raise LambdaRuntimesError(msg) from exc
    return body.decode("utf-8")


def family_of(identifier: str) -> LambdaRuntimeFamily | None:
    """Name the family a runtime identifier belongs to, by its prefix.

    Returns:
        The family, or None for an identifier no family's prefix matches (for example `go1.x`).

    """
    return next((family for prefix, family in FAMILY_PREFIXES if identifier.startswith(prefix)), None)


def order_key(identifier: str) -> tuple[tuple[int, ...], int]:
    """Order identifiers inside one family: the language version, then the newer Amazon Linux.

    For `os-only` the Amazon Linux year is the version.

    Returns:
        A key that sorts older first.

    """
    base, _, suffix = identifier.partition(".al") if identifier.startswith("java") else (identifier, "", "")
    version = tuple(int(n) for n in NUMBERS.findall(base))
    return version, OS_RANK.get(f"al{suffix}", 0) if suffix else 0


def _runtime_tables(page: str, url: str) -> list[list[str]]:
    parser = _TableParser()
    parser.feed(page)
    rows: list[list[str]] = []
    runtime_tables = [t for t in parser.tables if t and t[0][:2] == list(TABLE_COLUMNS[:2])]
    if not runtime_tables:
        msg = f"{url}: no runtime table (columns {', '.join(TABLE_COLUMNS)}) found"
        raise LambdaRuntimesError(msg)
    for table in runtime_tables:
        if tuple(table[0]) != TABLE_COLUMNS:
            msg = f"{url}: a runtime table's columns changed to {table[0]}"
            raise LambdaRuntimesError(msg)
        rows.extend(r for r in table[1:] if len(r) == len(TABLE_COLUMNS))
    return rows


def _page_text(page: str) -> str:
    return SPACES.sub(" ", html.unescape(TAG.sub(" ", page)))


def _named_preview(identifier: str, text: str) -> bool:
    """Say whether the page names a runtime as a public preview near its identifier.

    Returns:
        True when "preview" appears within PREVIEW_WINDOW characters of the identifier.

    """
    return any(
        PREVIEW_PATTERN.search(text, max(0, m.start() - PREVIEW_WINDOW), m.end() + PREVIEW_WINDOW)
        for m in re.finditer(re.escape(identifier), text)
    )


def _row(cells: Sequence[str], text: str) -> Runtime:
    name, identifier, _os, deprecation, block_create, block_update = cells
    return Runtime(
        identifier=identifier,
        name=name,
        deprecation=deprecation,
        block_create=block_create,
        block_update=block_update,
        preview=bool(PREVIEW_PATTERN.search(name)) or _named_preview(identifier, text),
        container_only=CONTAINER_ONLY in name.lower(),
    )


def _passed(date_text: str, today: dt.date) -> bool:
    if date_text == NOT_APPLICABLE:
        return False
    try:
        return dt.datetime.strptime(date_text, DATE_FORMAT).replace(tzinfo=dt.UTC).date() <= today
    except ValueError as exc:
        msg = f"unreadable runtime date {date_text!r}"
        raise LambdaRuntimesError(msg) from exc


def _plain(fragment: str) -> str:
    return SPACES.sub(" ", html.unescape(TAG.sub("", fragment))).strip()


def _upcoming(page: str) -> list[tuple[LambdaRuntimeFamily, str, str]]:
    section = UPCOMING_SECTION.search(page)
    if section is None:
        msg = f"{RUNTIMES_URL}: no 'New runtime releases' section"
        raise LambdaRuntimesError(msg)
    items = [_plain(m.group(1)) for m in UPCOMING_ITEM.finditer(section.group(0))]
    parsed = [UPCOMING_TEXT.match(item) for item in items]
    return [
        (family, m.group("name"), m.group("month"))
        for m in parsed
        if m is not None
        for prefix, family in UPCOMING_NAMES
        if m.group("name").startswith(prefix)
    ]


def _supported(rows: Iterable[Runtime]) -> dict[LambdaRuntimeFamily, list[Runtime]]:
    by_family: dict[LambdaRuntimeFamily, list[Runtime]] = {f: [] for f in LambdaRuntimeFamily}
    seen: set[str] = set()
    for runtime in rows:
        family = family_of(runtime.identifier)
        if family is None:
            msg = f"supported runtime {runtime.identifier} matches no family"
            raise LambdaRuntimesError(msg)
        if runtime.identifier not in seen:
            by_family[family].append(runtime)
            seen.add(runtime.identifier)
    return by_family


def _family(
    family: LambdaRuntimeFamily,
    runtimes: list[Runtime],
    retired: Sequence[str],
    upcoming: Sequence[tuple[LambdaRuntimeFamily, str, str]],
    today: dt.date,
) -> FamilyRuntimes:
    ordered = sorted(runtimes, key=lambda r: order_key(r.identifier), reverse=True)
    past = {r.identifier for r in ordered if _passed(r.deprecation, today)}
    deprecated = sorted(
        past | {i for i in retired if family_of(i) is family},
        key=order_key,
        reverse=True,
    )
    candidates = [r.identifier for r in ordered if not (r.preview or r.container_only or r.identifier in deprecated)]
    if not candidates:
        msg = f"no generally available {family.value} runtime in the supported tables"
        raise LambdaRuntimesError(msg)
    return FamilyRuntimes(
        family=family,
        supported=tuple(r for r in ordered if r.identifier not in deprecated and not r.preview),
        ga=candidates[0],
        preview=tuple(r.identifier for r in ordered if r.preview),
        deprecated=tuple(deprecated),
        upcoming=tuple((name, month) for f, name, month in upcoming if f is family),
    )


def read_runtimes(today: dt.date | None = None) -> dict[LambdaRuntimeFamily, FamilyRuntimes]:
    """Read both AWS pages and sort their runtimes into the six families.

    Returns:
        One entry per family.

    """
    when = today or dt.datetime.now(dt.UTC).date()
    runtimes_page = fetch(RUNTIMES_URL)
    deprecation_page = fetch(DEPRECATION_URL)
    text = _page_text(runtimes_page)
    rows = [_row(cells, text) for cells in _runtime_tables(runtimes_page, RUNTIMES_URL)]
    retired = [cells[1] for cells in _runtime_tables(deprecation_page, DEPRECATION_URL)]
    by_family = _supported(rows)
    upcoming = _upcoming(runtimes_page)
    return {f: _family(f, by_family[f], retired, upcoming, when) for f in LambdaRuntimeFamily}


def select_runtime(
    info: FamilyRuntimes,
    cdk_names: frozenset[str],
    nodejs_latest: str,
) -> str:
    """Pick the runtime SkillSpoke uses for a family.

    It is the newest generally available runtime the selected `aws-cdk-lib` has a constant for; for
    `nodejs` it is also no newer than `Runtime.NODEJS_LATEST`, which CDK's own handlers use.

    Returns:
        The identifier.

    Raises:
        LambdaRuntimesError: when `aws-cdk-lib` has no constant for any generally available runtime.

    """
    ceiling = order_key(nodejs_latest) if info.family is LambdaRuntimeFamily.NODEJS else None
    candidates = [
        r.identifier
        for r in info.supported
        if r.identifier in cdk_names
        and not r.container_only
        and (ceiling is None or order_key(r.identifier) <= ceiling)
    ]
    if not candidates:
        msg = f"aws-cdk-lib has no constant for any generally available {info.family.value} runtime"
        raise LambdaRuntimesError(msg)
    return candidates[0]


CDK_RUNTIMES_SCRIPT: Final = """
import json
from aws_cdk import aws_lambda
names = sorted({r.name for r in aws_lambda.Runtime.ALL if not r.is_variable})
print(json.dumps({"names": names, "nodejs_latest": aws_lambda.Runtime.NODEJS_LATEST.name}))
"""
CDK_RUNTIMES_TIMEOUT: Final = 300


def cdk_runtimes(python: Path) -> tuple[frozenset[str], str]:
    """Read the runtime constants of the `aws-cdk-lib` installed in an environment.

    Variable runtimes (`NODEJS_LATEST`, `PYTHON_LATEST`) are left out of the names, so `selected` is
    always a fixed identifier.

    Returns:
        The identifiers `aws_lambda.Runtime.ALL` holds, and the identifier `Runtime.NODEJS_LATEST` names.

    Raises:
        LambdaRuntimesError: when the environment cannot import `aws-cdk-lib`.

    """
    try:
        done = subprocess.run(  # ruff: ignore[subprocess-without-shell-equals-true] - fixed argv: the environment's python and a fixed script
            [str(python), "-c", CDK_RUNTIMES_SCRIPT],
            capture_output=True,
            text=True,
            timeout=CDK_RUNTIMES_TIMEOUT,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        msg = f"cannot read aws-cdk-lib's runtimes with {python}: {exc}"
        raise LambdaRuntimesError(msg) from exc
    if done.returncode != 0:
        msg = f"cannot read aws-cdk-lib's runtimes with {python}: {done.stderr.strip()[-500:]}"
        raise LambdaRuntimesError(msg)
    parsed: object = json.loads(done.stdout)
    if not isinstance(parsed, dict):
        msg = f"unexpected aws-cdk-lib runtime listing: {done.stdout[:200]}"
        raise LambdaRuntimesError(msg)
    names: object = parsed.get("names")
    latest: object = parsed.get("nodejs_latest")
    if not isinstance(names, list) or not isinstance(latest, str):
        msg = f"unexpected aws-cdk-lib runtime listing: {done.stdout[:200]}"
        raise LambdaRuntimesError(msg)
    return frozenset(str(n) for n in names), latest
