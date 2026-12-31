"""Which paths a host's CODEOWNERS leaves without an owner: hold paths, or any.

GitHub asks a code owner's review of a file by the last line of the base's
CODEOWNERS that matches it, and asks nobody's where that line names no owner.
So a hold path is covered only where every file it could hold has an owner: a
line for the files there today leaves the next one out. All of them are tried,
as patterns are: the names a hold path and the lines can tell apart are
finitely many, and are walked a character at a time. A line GitHub skips as
invalid covers nothing; whether an owner exists, and may write, only GitHub
knows (`codeowners/errors`).

The step that checks a host repo (`ready`) runs this same file, and it is public with
that step: so it imports nothing but the standard library.
"""

import enum
import itertools
import re
from collections.abc import Iterable, Iterator, Mapping, Sequence
from dataclasses import dataclass
from typing import Protocol

# What leads a hold or steer path matched at any depth of the tree.
ANY_DEPTH = "**/"

# Where GitHub looks, in its order: it reads the first there is.
PLACES = (".github/CODEOWNERS", "CODEOWNERS", "docs/CODEOWNERS")

_COMMENT = re.compile(r"(?<!\S)#.*")
_BLANK = re.compile(r"(?<!\\)\s+")
_OWNER = re.compile(r"@[\w.-]+(?:/[\w.-]+)?|[^@\s]+@[^@\s]+")
# A lone `/` names no file; GitHub is not known to read it as every one.
_INVALID = re.compile(r"^!|^/$|[\[\]]|\*{3}")


class Files(Protocol):
    """The files on the base, off a clone or as GitHub shows them."""

    def read(self, path: str) -> str:
        """Return the text of the repo-relative *path*, empty when it is absent."""
        ...

    def has(self, path: str) -> bool:
        """Say whether there is anything at the repo-relative *path*."""
        ...

    def names(self, directory: str) -> list[str]:
        """Name each entry directly under the repo-relative *directory*."""
        ...


class Kind(enum.Enum):
    """What the base holds at a path, which says what an edit of it may name."""

    FILE = enum.auto()
    DIRECTORY = enum.auto()
    # Nothing yet, or any depth's: it may come as either.
    ABSENT = enum.auto()


class _Wild(enum.Enum):
    """What a pattern asks at a place where it does not spell one character."""

    ONE = enum.auto()  # any character of a name
    NAME = enum.auto()  # any run of them, none included
    DEPTH = enum.auto()  # any directories, none included
    REST = enum.auto()  # whatever follows
    UNDER = enum.auto()  # the end, or a `/` and whatever follows


type _Pattern = tuple[str | _Wild, ...]

# A character no line spells.
_OTHER = "\0"


@dataclass(frozen=True)
class _Line:
    pattern: _Pattern
    owned: bool


# The places the lines' patterns have reached, each with its line's run: the
# lines in a row that all name an owner, or all name none, decide alike. Keyed by
# line instead, a handful of `*.ext` lines make the walk exponential.
type _Reached = frozenset[tuple[int, _Pattern]]


@dataclass(frozen=True)
class _Walk:
    """A path spelled so far, by all that tells it from another.

    *settled* is the last run that matches however the path goes on, -1 where
    none does; the runs up to it no longer count.
    """

    hold: frozenset[_Pattern]
    lines: _Reached
    settled: int = -1
    named: bool = False


def uncovered(host: Files, paths: Iterable[str]) -> tuple[str, ...]:
    """Name each of *paths*, as `ci.hold_paths` spells them, *host* leaves unowned."""
    return tuple(unowned(_text(host), {path: _kind(host, path) for path in paths}))


def covers_all(host: Files) -> bool:
    """Say whether *host* names an owner for every file it could ever hold."""
    return not _leaves((_Wild.REST,), _runs(_text(host)))


def unowned(text: str, paths: Mapping[str, Kind]) -> list[str]:
    """Name each of *paths* that may hold a file the CODEOWNERS *text* owns to none."""
    runs = _runs(text)
    return [path for path, kind in paths.items() if _leaves(_held(path, kind), runs)]


def _text(host: Files) -> str:
    return next((host.read(place) for place in PLACES if host.has(place)), "")


def _kind(host: Files, path: str) -> Kind:
    if path.startswith(ANY_DEPTH):
        return Kind.ABSENT
    bare = path.rstrip("/")
    if host.names(bare):
        return Kind.DIRECTORY
    return Kind.FILE if host.has(bare) else Kind.ABSENT


def _runs(text: str) -> list[tuple[bool, list[_Pattern]]]:
    """Group the lines in a row that all name an owner, or all name none."""
    return [
        (owned, [line.pattern for line in lines])
        for owned, lines in itertools.groupby(_lines(text), lambda line: line.owned)
    ]


def _lines(text: str) -> Iterator[_Line]:
    for raw in text.splitlines():
        pattern, *owners = _BLANK.split(_COMMENT.sub("", raw).strip())
        if (
            pattern
            and not _INVALID.search(pattern)
            and all(map(_OWNER.fullmatch, owners))
        ):
            yield _Line(_parsed(pattern.replace("\\ ", " ")), owned=bool(owners))


def _parsed(pattern: str) -> _Pattern:
    if pattern == "*":
        return (_Wild.REST,)
    segments = pattern.removeprefix("/").split("/")
    if "/" not in pattern.rstrip("/"):
        segments.insert(0, "**")
    if segments[-2:] == ["**", ""]:
        # Any directory, but some directory: a file beside them is in none.
        segments.insert(-1, "*")
    *leading, last = segments
    parsed: list[str | _Wild] = []
    for segment in leading:
        parsed += [_Wild.DEPTH] if segment == "**" else [*_name(segment), "/"]
    if last in {"", "**"}:
        return (*parsed, _Wild.REST)
    # A bare `*` stops at the files right there; any other name is all under it.
    return (*parsed, *_name(last), *(() if last == "*" else (_Wild.UNDER,)))


def _name(segment: str) -> Iterator[str | _Wild]:
    wild = {"*": _Wild.NAME, "?": _Wild.ONE}
    return (wild.get(char, char) for char in segment)


def _held(path: str, kind: Kind) -> _Pattern:
    """Spell the files *path* may hold as a pattern; only a leading `**/` is a glob."""
    depth = (_Wild.DEPTH,) if path.startswith(ANY_DEPTH) else ()
    name = path.removeprefix(ANY_DEPTH).rstrip("/")
    ends: dict[Kind, _Pattern] = {
        Kind.FILE: (),
        Kind.DIRECTORY: ("/", _Wild.REST),
        Kind.ABSENT: (_Wild.UNDER,),
    }
    return (*depth, *name, *ends[kind])


def _leaves(held: _Pattern, runs: Sequence[tuple[bool, list[_Pattern]]]) -> bool:
    """Say whether the last of *runs* to match some file of *held* names no owner."""
    lines = (
        (run, place)
        for run, (_, patterns) in enumerate(runs)
        for pattern in patterns
        for place in _from(pattern)
    )
    left = [_Walk(hold=frozenset(_from(held)), lines=_last(lines))]
    walked: list[_Walk] = []
    while left:
        walk = left.pop()
        if any(_outdoes(other, walk, runs) for other in walked):
            continue
        walked = [other for other in walked if not _outdoes(walk, other, runs)]
        walked.append(walk)
        if walk.named and any(map(_ends, walk.hold)):
            last = max(
                (run for run, place in walk.lines if _ends(place)),
                default=walk.settled,
            )
            if last < 0 or not runs[last][0]:
                return True
        left += _onward(walk)
    return False


def _outdoes(
    walk: _Walk, other: _Walk, runs: Sequence[tuple[bool, list[_Pattern]]]
) -> bool:
    """Say whether *walk* finds an unowned file wherever *other* would.

    It does where it may go on as *other* may, with no more owned lines in reach
    and no fewer ownerless ones. Walked apart, a handful of `**/a/**/b` lines
    make the walk exponential.
    """
    return (
        (walk.settled, walk.named) == (other.settled, other.named)
        and walk.hold >= other.hold
        and not any(runs[run][0] for run, _ in walk.lines - other.lines)
        and all(runs[run][0] for run, _ in other.lines - walk.lines)
    )


def _last(reached: Iterable[tuple[int, _Pattern]]) -> _Reached:
    """Keep the last run at each place: an earlier one there never decides."""
    last: dict[_Pattern, int] = {}
    for run, place in reached:
        last[place] = max(run, last.get(place, run))
    return frozenset((run, place) for place, run in last.items())


def _onward(walk: _Walk) -> Iterator[_Walk]:
    """Spell *walk* one character on, by each that some pattern tells apart."""
    places = itertools.chain(walk.hold, (place for _, place in walk.lines))
    spelled = {place[0] for place in places if place and isinstance(place[0], str)}
    for char in spelled | {"/", _OTHER}:
        # No path has an empty name in it.
        if char == "/" and not walk.named:
            continue
        hold = frozenset(after for place in walk.hold for after in _past(place, char))
        if not hold:
            continue
        lines = {
            (run, after) for run, place in walk.lines for after in _past(place, char)
        }
        settled = max(
            (run for run, place in lines if place in _SETTLED), default=walk.settled
        )
        yield _Walk(
            hold=hold,
            lines=_last(each for each in lines if each[0] > settled),
            settled=settled,
            named=char != "/",
        )


# What is left of a pattern that matches however the path goes on.
_SETTLED = {(_Wild.REST,), (_Wild.NAME, _Wild.UNDER)}


def _ends(place: _Pattern) -> bool:
    return place in {(), (_Wild.REST,), (_Wild.UNDER,)}


def _from(pattern: _Pattern) -> Iterator[_Pattern]:
    """Name where a path may stand in *pattern*: its start, or past what may be none."""
    yield pattern
    if pattern and pattern[0] in {_Wild.NAME, _Wild.DEPTH}:
        yield from _from(pattern[1:])


def _past(place: _Pattern, char: str) -> Iterator[_Pattern]:
    """Name where *char* takes a path that stands at *place*, nowhere if refused."""
    if not place:
        return
    match place[0]:
        case _Wild.REST:
            yield place
        case _Wild.UNDER if char == "/":
            yield (_Wild.REST,)
        case _Wild.DEPTH:
            yield place
            if char == "/":
                yield from _from(place[1:])
        case _Wild.NAME if char != "/":
            yield from _from(place)
        case _Wild.ONE if char != "/":
            yield from _from(place[1:])
        case spelled if spelled == char:
            yield from _from(place[1:])
        case _:
            return
